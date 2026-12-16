from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.utils import timezone

from rest_framework.test import APIClient, APITestCase

from ccc.device_token.model import DeviceToken
from ccc.idempotency.model import IdempotentRequest
from ccrv.models import Project


class IdempotencyKeyMiddlewareTest(APITestCase):
    url = "/api/v1/projects/"

    def setUp(self):
        self.user = User.objects.create_user("idem", "idem@test.com", "password")
        token = DeviceToken.objects.create(label="t", user=self.user, permission=DeviceToken.PERMISSION_WRITE)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"DeviceToken {token.token}")

    def _post(self, key, name="Restored project", client=None):
        headers = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
        return (client or self.client).post(self.url, {"project_name": name}, format="json", **headers)

    def test_stored_response_schedules_pruning_and_refused_one_does_not(self):
        with patch("ccc.idempotency.middleware.schedule_idempotency_pruning") as schedule:
            self.assertEqual(self._post("eeeeeeee-0000-0000-0000-000000000001").status_code, 201)
            self.assertEqual(schedule.call_count, 1)
            refused = self.client.post(
                self.url, {}, format="json", HTTP_IDEMPOTENCY_KEY="eeeeeeee-0000-0000-0000-000000000002"
            )
            self.assertEqual(refused.status_code, 400)
            self.assertEqual(schedule.call_count, 1)

    def test_repeated_key_creates_once_and_replays_first_response(self):
        key = "6f1c2a7e-3b4d-4e5f-8a9b-0c1d2e3f4a5b"
        first = self._post(key)
        second = self._post(key.upper(), name="Changed on replay")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second["Idempotent-Replayed"], "true")
        self.assertEqual(second.json()["id"], first.json()["id"])
        self.assertEqual(Project.objects.filter(owner=self.user).count(), 1)

    def test_different_keys_and_no_key_create_separately(self):
        self._post("aaaaaaaa-0000-0000-0000-000000000001")
        self._post("aaaaaaaa-0000-0000-0000-000000000002")
        self._post(None)
        self._post(None)
        self.assertEqual(Project.objects.filter(owner=self.user).count(), 4)

    def test_failed_request_is_not_stored_so_it_can_be_retried(self):
        key = "bbbbbbbb-0000-0000-0000-000000000001"
        failed = self.client.post(self.url, {}, format="json", HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(failed.status_code, 400)
        self.assertFalse(IdempotentRequest.objects.filter(key=key).exists())
        self.assertEqual(self._post(key).status_code, 201)

    def test_keys_are_scoped_per_user(self):
        other = User.objects.create_user("idem2", "idem2@test.com", "password")
        token = DeviceToken.objects.create(label="t2", user=other, permission=DeviceToken.PERMISSION_WRITE)
        other_client = APIClient()
        other_client.credentials(HTTP_AUTHORIZATION=f"DeviceToken {token.token}")
        key = "cccccccc-0000-0000-0000-000000000001"
        mine = self._post(key)
        theirs = self._post(key, client=other_client)
        self.assertNotEqual(mine.json()["id"], theirs.json()["id"])
        self.assertFalse(theirs.has_header("Idempotent-Replayed"))

    def test_in_flight_key_returns_conflict_until_stale(self):
        key = "dddddddd-0000-0000-0000-000000000001"
        pending = IdempotentRequest.objects.create(user=self.user, key=key, path=self.url, created_at=timezone.now())
        conflict = self._post(key)
        self.assertEqual(conflict.status_code, 409)
        self.assertIn("Idempotency-Key", conflict.json()["detail"])
        self.assertIn("still being processed", conflict.json()["detail"])
        IdempotentRequest.objects.filter(pk=pending.pk).update(created_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(self._post(key).status_code, 201)
        self.assertEqual(Project.objects.filter(owner=self.user).count(), 1)

    def test_malformed_key_is_rejected(self):
        self.assertEqual(self._post("bad key!").status_code, 400)
        self.assertEqual(Project.objects.count(), 0)

    def test_unauthenticated_request_is_not_recorded(self):
        anonymous = APIClient()
        response = self._post("eeeeeeee-0000-0000-0000-000000000001", client=anonymous)
        self.assertIn(response.status_code, (401, 403))
        self.assertEqual(IdempotentRequest.objects.count(), 0)
