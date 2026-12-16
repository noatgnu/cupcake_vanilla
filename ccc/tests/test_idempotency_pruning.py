from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from ccc.idempotency.model import IdempotentRequest
from ccc.idempotency.pruning import prune_idempotent_requests, schedule_idempotency_pruning


@override_settings(IDEMPOTENCY_RETENTION_DAYS=30)
class IdempotentRequestPruningTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("jane.doe", "jane.doe@example.com", "password")
        self.now = timezone.now()

    def _record(self, key, created_days_ago, completed_days_ago=None):
        created = self.now - timedelta(days=created_days_ago)
        completed = None if completed_days_ago is None else self.now - timedelta(days=completed_days_ago)
        return IdempotentRequest.objects.create(
            user=self.user,
            key=key,
            path="/api/v1/projects/",
            created_at=created,
            completed_at=completed,
            status_code=201 if completed else None,
        )

    def _keys(self):
        return set(IdempotentRequest.objects.values_list("key", flat=True))

    def test_deletes_old_completed_and_abandoned_records_only(self):
        self._record("old-completed", 40, 40)
        self._record("recent-completed", 10, 10)
        self._record("abandoned", 2)
        self._record("in-progress", 0)

        self.assertEqual(prune_idempotent_requests(now=self.now), 2)
        self.assertEqual(self._keys(), {"recent-completed", "in-progress"})

    def test_retention_follows_the_completion_time(self):
        self._record("created-long-ago-finished-recently", 40, 5)

        self.assertEqual(prune_idempotent_requests(now=self.now), 0)

    def test_command_honours_days_and_dry_run(self):
        self._record("old-completed", 40, 40)
        self._record("recent-completed", 10, 10)

        out = StringIO()
        call_command("prune_idempotent_requests", "--days", "5", "--dry-run", stdout=out)
        self.assertIn("Would delete 2", out.getvalue())
        self.assertEqual(len(self._keys()), 2)

        out = StringIO()
        call_command("prune_idempotent_requests", stdout=out)
        self.assertIn("Deleted 1", out.getvalue())
        self.assertEqual(self._keys(), {"recent-completed"})

    def test_command_rejects_non_positive_days(self):
        with self.assertRaises(CommandError):
            call_command("prune_idempotent_requests", "--days", "0", stdout=StringIO())


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "prune"}}
)
class IdempotencyPruningScheduleTest(TestCase):
    def setUp(self):
        cache.clear()

    @patch("ccc.idempotency.pruning.django_rq.get_queue")
    def test_schedules_one_prune_per_interval(self, get_queue):
        self.assertTrue(schedule_idempotency_pruning())
        self.assertFalse(schedule_idempotency_pruning())
        get_queue.assert_called_once_with("default")
        get_queue.return_value.enqueue.assert_called_once_with(prune_idempotent_requests)

    @patch("ccc.idempotency.pruning.django_rq.get_queue", side_effect=ConnectionError("redis down"))
    def test_scheduling_failure_does_not_raise(self, get_queue):
        self.assertFalse(schedule_idempotency_pruning())
