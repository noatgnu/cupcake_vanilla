"""Security regression tests for Critical, High, and Medium backend fixes."""

import asyncio
import json
import stat
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import override_settings

from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from ccc.consumers import NotificationConsumer
from ccc.device_token.model import DeviceToken
from ccc.models import (
    Annotation,
    AnnotationFolder,
    LabGroup,
    LabGroupInvitation,
    ResourcePermission,
    SiteConfig,
    UserOrcidProfile,
)
from ccc.plugin.model import Plugin
from ccc.viewsets import ApplianceViewSet
from ccmc.consumers import WebRTCSignalConsumer
from ccmc.models import MessageThread, Notification, ThreadParticipant, WebRTCPeer, WebRTCSession
from ccv.excel_launch_utils import create_launch_code
from ccv.models import MetadataTable
from cupcake_protocols_io.importer import resolve_protocols_io_url


class OrcidSecurityTests(APITestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user("admin_victim", "victim@lab.org", "strongpass123", is_superuser=True)
        self.config = SiteConfig.objects.create(enable_orcid_login=False, allow_user_registration=False)

    def test_orcid_token_exchange_blocked_when_disabled(self):
        resp = self.client.post(
            "/api/v1/auth/orcid/token/",
            {"access_token": "tok", "orcid_id": "0000-0002-1825-0097"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_orcid_login_initiate_blocked_when_disabled(self):
        resp = self.client.get("/api/v1/auth/orcid/login/")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(ORCID_CLIENT_ID="cid", ORCID_CLIENT_SECRET="csec")
    def test_orcid_token_exchange_rejects_mismatched_userinfo_subject(self):
        self.config.enable_orcid_login = True
        self.config.save()
        mock_userinfo = MagicMock(status_code=200)
        mock_userinfo.json.return_value = {"sub": "0000-0001-1111-1111"}
        with patch("ccc.auth_backends.requests.get", return_value=mock_userinfo):
            resp = self.client.post(
                "/api/v1/auth/orcid/token/",
                {"access_token": "attacker-tok", "orcid_id": "0000-0002-1825-0097"},
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(ORCID_CLIENT_ID="cid", ORCID_CLIENT_SECRET="csec")
    def test_orcid_does_not_hijack_existing_local_user_by_email(self):
        self.config.enable_orcid_login = True
        self.config.save()
        mock_userinfo = MagicMock(status_code=200)
        mock_userinfo.json.return_value = {"sub": "0000-0002-1825-0097"}
        mock_person = MagicMock(status_code=200)
        mock_person.json.return_value = {
            "name": {"given-names": {"value": "A"}, "family-name": {"value": "B"}},
            "emails": {"email": [{"email": "victim@lab.org", "primary": True, "verified": True}]},
        }
        with patch("ccc.auth_backends.requests.get", side_effect=[mock_userinfo, mock_person]):
            resp = self.client.post(
                "/api/v1/auth/orcid/token/",
                {"access_token": "valid-tok", "orcid_id": "0000-0002-1825-0097"},
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.username, "admin_victim")
        self.assertNotEqual(resp.json()["user"]["id"], self.admin.id)

    @override_settings(ORCID_CLIENT_ID="cid", ORCID_CLIENT_SECRET="csec")
    def test_orcid_rejects_malformed_orcid_id(self):
        self.config.enable_orcid_login = True
        self.config.save()
        resp = self.client.post(
            "/api/v1/auth/orcid/token/",
            {"access_token": "tok", "orcid_id": "../../admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(ORCID_CLIENT_ID="cid", ORCID_CLIENT_SECRET="csec")
    def test_orcid_rejects_inactive_user(self):
        self.config.enable_orcid_login = True
        self.config.save()
        inactive = User.objects.create_user("0000-0002-1825-0097", "in@lab.org", "pw", is_active=False)
        mock_userinfo = MagicMock(status_code=200)
        mock_userinfo.json.return_value = {"sub": inactive.username}
        mock_person = MagicMock(status_code=404)
        with patch("ccc.auth_backends.requests.get", side_effect=[mock_userinfo, mock_person]):
            resp = self.client.post(
                "/api/v1/auth/orcid/token/",
                {"access_token": "tok", "orcid_id": inactive.username},
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)


class ResourcePermissionAndGroupSecurityTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", "owner@lab.org", "pw")
        self.attacker = User.objects.create_user("attacker", "attacker@lab.org", "pw")
        self.group = LabGroup.objects.create(name="Secret Lab", creator=self.owner)
        self.group.members.add(self.owner)
        self.folder = AnnotationFolder.objects.create(
            folder_name="Public Folder", owner=self.owner, visibility="public", resource_type="file"
        )
        self.annotation = Annotation.objects.create(
            annotation="Public note", annotation_type="text", owner=self.owner, visibility="public", resource_type="file"
        )
        self.client = APIClient()

    def test_non_owner_cannot_grant_self_resource_permission(self):
        self.client.force_authenticate(user=self.attacker)
        ct = ContentType.objects.get_for_model(Annotation)
        resp = self.client.post(
            "/api/v1/resource-permissions/",
            {
                "user": self.attacker.id,
                "resource_content_type": ct.id,
                "resource_object_id": self.annotation.id,
                "role": "admin",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_recipient_cannot_escalate_own_resource_permission(self):
        ct = ContentType.objects.get_for_model(Annotation)
        perm = ResourcePermission.objects.create(
            user=self.attacker,
            resource_content_type=ct,
            resource_object_id=self.annotation.id,
            role="viewer",
            granted_by=self.owner,
        )
        self.client.force_authenticate(user=self.attacker)
        resp = self.client.patch(f"/api/v1/resource-permissions/{perm.id}/", {"role": "admin"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_non_member_cannot_create_or_list_other_group_invitations(self):
        invite = LabGroupInvitation.objects.create(
            lab_group=self.group, inviter=self.owner, invited_email="colleague@lab.org"
        )
        self.client.force_authenticate(user=self.attacker)
        list_resp = self.client.get("/api/v1/lab-group-invitations/")
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        ids = [row["id"] for row in list_resp.data["results"]]
        self.assertNotIn(invite.id, ids)

        create_resp = self.client.post(
            "/api/v1/lab-group-invitations/",
            {"lab_group": self.group.id, "invited_email": self.attacker.email},
            format="json",
        )
        self.assertEqual(create_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_regular_member_cannot_modify_or_delete_lab_group(self):
        self.group.members.add(self.attacker)
        self.client.force_authenticate(user=self.attacker)
        patch_resp = self.client.patch(f"/api/v1/lab-groups/{self.group.id}/", {"name": "Hacked"}, format="json")
        self.assertEqual(patch_resp.status_code, status.HTTP_403_FORBIDDEN)
        del_resp = self.client.delete(f"/api/v1/lab-groups/{self.group.id}/")
        self.assertEqual(del_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_viewer_cannot_edit_or_delete_public_folder_or_annotation(self):
        self.client.force_authenticate(user=self.attacker)
        self.assertEqual(
            self.client.patch(f"/api/v1/annotation-folders/{self.folder.id}/", {"folder_name": "X"}).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.delete(f"/api/v1/annotation-folders/{self.folder.id}/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.patch(f"/api/v1/annotations/{self.annotation.id}/", {"annotation": "Hacked"}).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.delete(f"/api/v1/annotations/{self.annotation.id}/").status_code,
            status.HTTP_403_FORBIDDEN,
        )


class PluginAndProtocolsIOSecurityTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user("reguser", "reg@lab.org", "pw")
        self.staff = User.objects.create_user("staffuser", "staff@lab.org", "pw", is_staff=True)
        self.client = APIClient()

    def test_non_admin_cannot_create_plugin(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            "/api/v1/plugins/",
            {
                "name": "evil",
                "display_name": "Evil",
                "version": "1.0",
                "base_url": "http://127.0.0.1:20241",
                "lifecycle_status": "running",
                "manifest_cache": {"pages": [{"widgets": [{"type": "card", "endpoint": "/ready"}]}]},
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_plugin_register_rejects_metadata_url(self):
        self.client.force_authenticate(user=self.staff)
        resp = self.client.post(
            "/api/v1/plugins/register/",
            {"name": "meta", "version": "1.0", "base_url": "http://169.254.169.254"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_protocols_io_importer_blocks_ssrf_urls(self):
        for bad_url in (
            "http://127.0.0.1:8000/admin/",
            "http://169.254.169.254/latest/meta-data/",
            "https://srv-captain--captain:3000/api/",
            "https://evil.example.com/view/abc",
            "https://user:pass@www.protocols.io/view/abc",
        ):
            with self.assertRaises(ValueError):
                resolve_protocols_io_url(bad_url)


class StaffEscalationAndDeviceTokenSecurityTests(APITestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff", "staff@lab.org", "pw", is_staff=True)
        self.superuser = User.objects.create_user("root", "root@lab.org", "pw", is_staff=True, is_superuser=True)
        self.user = User.objects.create_user("user", "user@lab.org", "pw")
        self.client = APIClient()

    def test_staff_cannot_escalate_to_superuser_or_reset_superuser_password(self):
        self.client.force_authenticate(user=self.staff)
        self.assertEqual(
            self.client.patch(f"/api/v1/users/{self.staff.id}/", {"is_superuser": True}, format="json").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/users/{self.superuser.id}/reset_password/",
                {"new_password": "NewStrongPassword!99", "confirm_password": "NewStrongPassword!99"},
                format="json",
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.delete(f"/api/v1/users/{self.superuser.id}/").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_manual_orcid_link_is_not_verified(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post("/api/v1/users/link_orcid/", {"orcid_id": "0000-0002-1825-0097"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        profile = UserOrcidProfile.objects.get(user=self.user)
        self.assertFalse(profile.verified)

    def test_read_only_device_token_blocked_globally_on_writes(self):
        token = DeviceToken.objects.create(label="readonly", permission=DeviceToken.PERMISSION_READ, user=self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"DeviceToken {token.token}")
        resp = self.client.post(
            "/api/v1/annotation-folders/",
            {"folder_name": "ShouldFail", "visibility": "private"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_inactive_user_device_token_rejected(self):
        token = DeviceToken.objects.create(label="active", permission=DeviceToken.PERMISSION_WRITE, user=self.user)
        self.user.is_active = False
        self.user.save()
        self.client.credentials(HTTP_AUTHORIZATION=f"DeviceToken {token.token}")
        resp = self.client.get("/api/v1/annotation-folders/")
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)


class WebSocketApplianceAndExcelSecurityTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user("wsowner", "wsowner@lab.org", "pw")
        self.other = User.objects.create_user("wsother", "wsother@lab.org", "pw")
        self.table = MetadataTable.objects.create(name="Private Table", owner=self.owner)

    def test_ws_metadata_table_subscription_denies_non_viewer(self):
        consumer = NotificationConsumer.__new__(NotificationConsumer)
        consumer.channel_name = "ch1"
        consumer.user = self.other
        consumer.lab_groups = []
        consumer.channel_layer = MagicMock()
        consumer.channel_layer.group_add = AsyncMock()
        consumer.send = AsyncMock()

        asyncio.run(
            consumer.handle_subscription({"subscription_type": "metadata_table_updates", "table_id": self.table.id})
        )
        consumer.channel_layer.group_add.assert_not_called()
        sent = json.loads(consumer.send.call_args.kwargs["text_data"])
        self.assertEqual(sent["type"], "subscription.denied")

    def test_webrtc_rejects_cross_session_signal(self):
        s1 = WebRTCSession.objects.create(initiated_by=self.owner)
        s2 = WebRTCSession.objects.create(initiated_by=self.other)
        p1 = WebRTCPeer.objects.create(session=s1, user=self.owner, channel_id="webrtc_p1")
        p2 = WebRTCPeer.objects.create(session=s2, user=self.other, channel_id="webrtc_p2")

        consumer = WebRTCSignalConsumer.__new__(WebRTCSignalConsumer)
        consumer.user = self.owner
        consumer.session_id = s1.id
        consumer.peer_id = str(p1.id)
        consumer.channel_layer = MagicMock()
        consumer.channel_layer.group_send = AsyncMock()
        consumer.send = AsyncMock()

        self.assertTrue(WebRTCSignalConsumer._peer_in_session(s1.id, str(p1.id)))
        self.assertFalse(WebRTCSignalConsumer._peer_in_session(s1.id, str(p2.id)))

        consumer.is_peer_in_session = AsyncMock(return_value=False)
        asyncio.run(consumer.handle_offer({"to_peer_id": str(p2.id), "sdp": "v=0"}))
        consumer.channel_layer.group_send.assert_not_called()

    def test_appliance_backup_prefix_and_wifi_cert_traversal_blocked(self):
        self.assertIsNotNone(ApplianceViewSet._validate_destination("/opt/cupcake/backups-evil"))
        self.assertIsNone(ApplianceViewSet._validate_destination("/opt/cupcake/backups/daily"))

        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "ssid": "LabWiFi",
                "interfaceName": "wlan0",
                "authType": "wpa2-enterprise",
                "eapMethod": "tls",
                "identity": "u",
                "clientCertFilename": "../etc/passwd",
                "clientKeyFilename": "client_key.pem",
            }
            with patch("ccc.viewsets._WIFI_CERT_DIR", Path(tmp)):
                err = ApplianceViewSet._validate_wifi_config(cfg)
            self.assertIsNotNone(err)

    def test_appliance_wifi_secret_files_written_0600(self):
        staff = User.objects.create_user("appstaff", "as@lab.org", "pw", is_staff=True)
        client = APIClient()
        client.force_authenticate(user=staff)
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "wifi-config.json"
            with patch("ccc.viewsets._WIFI_CONFIG_PATH", cfg_path):
                with patch.object(ApplianceViewSet, "_send_network_command", return_value={"ok": True, "output": ""}):
                    resp = client.post(
                        "/api/v1/appliance/apply-wifi/",
                        {
                            "config": {
                                "ssid": "LabWiFi",
                                "interfaceName": "wlan0",
                                "authType": "wpa2-personal",
                                "password": "supersecretpassword",
                            }
                        },
                        format="json",
                    )
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            mode = stat.S_IMODE(cfg_path.stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_message_thread_non_moderator_cannot_edit_or_delete(self):
        thread = MessageThread.objects.create(title="Lab Chat", creator=self.owner)
        ThreadParticipant.objects.create(thread=thread, user=self.owner, is_moderator=True)
        ThreadParticipant.objects.create(thread=thread, user=self.other, is_moderator=False)
        client = APIClient()
        client.force_authenticate(user=self.other)
        self.assertEqual(
            client.patch(f"/api/v1/threads/{thread.id}/", {"title": "Renamed"}).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            client.delete(f"/api/v1/threads/{thread.id}/").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    @patch("ccv.excel_launch_views.LaunchCodeClaimThrottle.allow_request", return_value=True)
    def test_excel_launch_code_is_single_use(self, _mock_throttle):
        cache.clear()
        code = create_launch_code(self.owner.id, self.table.id)
        client = APIClient()
        r1 = client.post("/api/v1/excel-launch/claim/", {"code": code}, format="json")
        r2 = client.post("/api/v1/excel-launch/claim/", {"code": code}, format="json")
        self.assertEqual(r1.status_code, status.HTTP_200_OK)
        self.assertEqual(r2.status_code, status.HTTP_410_GONE)
