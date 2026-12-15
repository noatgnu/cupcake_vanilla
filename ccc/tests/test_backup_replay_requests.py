import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from rest_framework import status
from rest_framework.test import APITestCase

from ccc.backup_replay.model import BackupReplayRequest
from ccc.device_token.model import DeviceToken
from ccc.models import LabGroup, SiteConfig

User = get_user_model()


class BackupReplayRequestTests(APITestCase):
    def setUp(self):
        self.requester = User.objects.create_user(username="jane.doe", password="testpass123")
        self.other = User.objects.create_user(username="other", password="testpass123")
        self.manager = User.objects.create_user(username="manager", password="testpass123")
        self.staff = User.objects.create_user(username="staff", password="testpass123", is_staff=True)
        group = LabGroup.objects.create(name="Lab", creator=self.manager)
        group.members.add(self.requester)
        self.config = SiteConfig.objects.create(backup_cross_account_replay=SiteConfig.BACKUP_REPLAY_ADMIN_APPROVAL)
        self.list_url = reverse("ccc:backupreplayrequest-list")
        self.payload = {
            "source_username": "john.doe",
            "source_user_id": self.other.pk,
            "backup_created_at": "2026-12-01T10:00:00Z",
            "operation_ids": [str(uuid.uuid4()), str(uuid.uuid4())],
            "operation_summary": {"createSession": 1, "createTextAnnotation": 1},
            "reason": "Restoring a colleague's offline notes",
        }

    def _create(self):
        self.client.force_authenticate(user=self.requester)
        response = self.client.post(self.list_url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        return response.data["id"]

    def _url(self, pk, action):
        return reverse(f"ccc:backupreplayrequest-{action}", args=[pk])

    def test_blocked_policy_refuses_new_requests(self):
        self.config.backup_cross_account_replay = SiteConfig.BACKUP_REPLAY_BLOCKED
        self.config.save()
        self.client.force_authenticate(user=self.requester)

        response = self.client.post(self.list_url, self.payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(BackupReplayRequest.objects.exists())

    def test_own_account_backup_needs_no_request(self):
        self.client.force_authenticate(user=self.requester)
        payload = dict(self.payload, source_user_id=self.requester.pk)

        response = self.client.post(self.list_url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_validates_operation_ids(self):
        self.client.force_authenticate(user=self.requester)
        same = str(uuid.uuid4())
        for ids in ([], ["not-a-uuid"], [same, same]):
            response = self.client.post(self.list_url, dict(self.payload, operation_ids=ids), format="json")
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, ids)

    def test_new_request_is_pending_and_visible_to_requester_and_staff_only(self):
        pk = self._create()

        self.client.force_authenticate(user=self.requester)
        self.assertEqual(self.client.get(self.list_url).data["results"][0]["status"], "pending")
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(self.list_url).data["results"], [])
        self.client.force_authenticate(user=self.staff)
        self.assertEqual([row["id"] for row in self.client.get(self.list_url).data["results"]], [pk])

    def test_only_staff_can_decide(self):
        pk = self._create()

        for user in (self.requester, self.manager):
            self.client.force_authenticate(user=user)
            self.assertIn(
                self.client.post(self._url(pk, "approve"), {}, format="json").status_code,
                (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
            )
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(self._url(pk, "approve"), {"note": "Checked with the lab"}, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], "approved")
        self.assertEqual(response.data["decided_by_username"], "staff")
        self.assertIsNotNone(response.data["expires_at"])

    def test_read_only_device_token_cannot_approve(self):
        pk = self._create()
        token = DeviceToken.objects.create(
            user=self.staff, label="Phone", token="t" * 64, permission=DeviceToken.PERMISSION_READ
        )
        self.client.force_authenticate(user=self.staff, token=token)

        response = self.client.post(self._url(pk, "approve"), {}, format="json")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_decided_request_cannot_be_decided_again(self):
        pk = self._create()
        self.client.force_authenticate(user=self.staff)
        self.client.post(self._url(pk, "deny"), {"note": "Unknown source"}, format="json")

        response = self.client.post(self._url(pk, "approve"), {}, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(BackupReplayRequest.objects.get(pk=pk).status, "denied")

    def test_requester_marks_an_approved_request_used_once(self):
        pk = self._create()
        self.client.force_authenticate(user=self.staff)
        self.client.post(self._url(pk, "approve"), {}, format="json")
        self.client.force_authenticate(user=self.requester)

        first = self.client.post(self._url(pk, "mark-used"), {}, format="json")
        second = self.client.post(self._url(pk, "mark-used"), {}, format="json")

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(first.data["status"], "used")
        self.assertEqual(second.status_code, status.HTTP_409_CONFLICT)

    def test_approval_expires_after_its_lifetime(self):
        pk = self._create()
        replay_request = BackupReplayRequest.objects.get(pk=pk)
        replay_request.approve(self.staff)
        BackupReplayRequest.objects.filter(pk=pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.client.force_authenticate(user=self.requester)

        self.assertEqual(self.client.get(self._url(pk, "detail")).data["status"], "expired")
        self.assertEqual(
            self.client.post(self._url(pk, "mark-used"), {}, format="json").status_code, status.HTTP_409_CONFLICT
        )

    def test_public_site_config_exposes_policy(self):
        response = self.client.get(reverse("ccc:siteconfig-public"))

        self.assertEqual(response.data["backup_cross_account_replay"], "admin_approval")
