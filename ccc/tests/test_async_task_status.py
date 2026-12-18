"""Tests for async task status WebSocket updates."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from ccc.models import AsyncTaskStatus


class AsyncTaskStatusCreationTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("task-status-user", password="x")

    def test_creating_a_task_sends_one_update(self):
        """Creating a task sends one update."""
        with patch.object(AsyncTaskStatus, "send_websocket_update") as send:
            task = AsyncTaskStatus.objects.create(task_type="EXPORT_SDRF", user=self.user)
        send.assert_called_once_with()
        self.assertTrue(AsyncTaskStatus.objects.filter(id=task.id).exists())

    def test_saving_an_existing_task_sends_no_update(self):
        """Saving an existing task sends no update."""
        task = AsyncTaskStatus.objects.create(task_type="EXPORT_SDRF", user=self.user)
        with patch.object(AsyncTaskStatus, "send_websocket_update") as send:
            task.progress_description = "Halfway"
            task.save()
            AsyncTaskStatus.objects.get(id=task.id).save()
        send.assert_not_called()

    def test_creating_through_save_sends_one_update(self):
        """Creating through save sends one update."""
        task = AsyncTaskStatus(task_type="EXPORT_SDRF", user=self.user)
        with patch.object(AsyncTaskStatus, "send_websocket_update") as send:
            task.save()
            task.save()
        send.assert_called_once_with()


class AsyncTaskStatusCancelTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("task-cancel-user", password="x")

    def running_task_cancelled_elsewhere(self):
        """Return a worker's copy of a running task that was cancelled through another copy."""
        task = AsyncTaskStatus.objects.create(task_type="EXPORT_SDRF", user=self.user)
        task.mark_started()
        AsyncTaskStatus.objects.get(id=task.id).cancel()
        return task

    def test_a_cancelled_task_stays_cancelled_when_the_job_finishes(self):
        """A cancelled task stays cancelled when the job finishes."""
        task = self.running_task_cancelled_elsewhere()
        task.mark_success({"filename": "late.sdrf.tsv"})
        stored = AsyncTaskStatus.objects.get(id=task.id)
        self.assertEqual(stored.status, "CANCELLED")
        self.assertEqual(stored.result, {})
        self.assertEqual(task.status, "CANCELLED")

    def test_a_cancelled_task_stays_cancelled_when_the_job_fails(self):
        """A cancelled task stays cancelled when the job fails."""
        task = self.running_task_cancelled_elsewhere()
        task.mark_failure("interrupted")
        self.assertEqual(AsyncTaskStatus.objects.get(id=task.id).status, "CANCELLED")

    def test_a_cancelled_task_is_not_started(self):
        """A task cancelled while queued is not started."""
        task = AsyncTaskStatus.objects.create(task_type="EXPORT_SDRF", user=self.user)
        AsyncTaskStatus.objects.get(id=task.id).cancel()
        task.mark_started()
        stored = AsyncTaskStatus.objects.get(id=task.id)
        self.assertEqual(stored.status, "CANCELLED")
        self.assertIsNone(stored.started_at)

    def test_a_running_task_still_succeeds(self):
        """A task that was not cancelled is marked successful."""
        task = AsyncTaskStatus.objects.create(task_type="EXPORT_SDRF", user=self.user)
        task.mark_started()
        task.mark_success({"filename": "done.sdrf.tsv"})
        self.assertEqual(AsyncTaskStatus.objects.get(id=task.id).status, "SUCCESS")
