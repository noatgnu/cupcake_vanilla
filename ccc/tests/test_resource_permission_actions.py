from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType

import requests
from rest_framework import status
from rest_framework.test import APITestCase

from ccc.models import AnnotationFolder, RemoteHost, ResourcePermission

User = get_user_model()


class ResourcePermissionActionTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner.doe", password="testpass123")
        self.jane = User.objects.create_user(username="jane.doe", password="testpass123")
        self.john = User.objects.create_user(username="john.doe", password="testpass123")
        self.folder = AnnotationFolder.objects.create(folder_name="Gels", owner=self.owner, resource_type="file")
        self.content_type = ContentType.objects.get_for_model(AnnotationFolder)

    def _bulk(self, user, users, role="viewer"):
        self.client.force_authenticate(user=user)
        return self.client.post(
            "/api/v1/resource-permissions/bulk_create/",
            {
                "users": users,
                "role": role,
                "resource_content_type": self.content_type.id,
                "resource_object_id": self.folder.id,
            },
            format="json",
        )

    def test_the_owner_grants_several_people_at_once_and_unknown_users_are_reported(self):
        response = self._bulk(self.owner, [self.jane.id, self.john.id, self.jane.id, 999999])

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        self.assertEqual(sorted(p["user"] for p in response.data["created"]), sorted([self.jane.id, self.john.id]))
        self.assertEqual(response.data["errors"], [{"user": 999999, "error": "User does not exist."}])
        self.assertEqual(
            ResourcePermission.objects.filter(resource_object_id=self.folder.id, granted_by=self.owner).count(), 2
        )

    def test_granting_again_changes_the_role_instead_of_failing(self):
        self._bulk(self.owner, [self.jane.id])
        response = self._bulk(self.owner, [self.jane.id], role="editor")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        permission = ResourcePermission.objects.get(user=self.jane, resource_object_id=self.folder.id)
        self.assertEqual(permission.role, "editor")

    def test_someone_who_cannot_manage_the_resource_cannot_grant_access(self):
        response = self._bulk(self.jane, [self.john.id])

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(ResourcePermission.objects.exists())

    def test_the_owner_lists_everyone_with_access_to_the_resource(self):
        self._bulk(self.owner, [self.jane.id, self.john.id])
        self.client.force_authenticate(user=self.owner)

        response = self.client.get(
            "/api/v1/resource-permissions/by_resource/",
            {"resource_content_type": self.content_type.id, "resource_object_id": self.folder.id},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(sorted(p["user"] for p in response.data), sorted([self.jane.id, self.john.id]))

    def test_a_grantee_cannot_list_the_other_grantees(self):
        self._bulk(self.owner, [self.jane.id, self.john.id])
        self.client.force_authenticate(user=self.jane)

        response = self.client.get(
            "/api/v1/resource-permissions/by_resource/",
            {"resource_content_type": self.content_type.id, "resource_object_id": self.folder.id},
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_listing_needs_the_resource_reference(self):
        self.client.force_authenticate(user=self.owner)

        response = self.client.get("/api/v1/resource-permissions/by_resource/")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class RemoteHostConnectionTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="admin.doe", password="testpass123", is_staff=True)
        self.host = RemoteHost.objects.create(
            host_name="lab.example.org", host_port=443, host_protocol="https", host_token="abc"
        )
        self.url = f"/api/v1/remote-hosts/{self.host.id}/test_connection/"
        self.client.force_authenticate(user=self.admin)

    def _answer(self, status_code):
        return type("Answer", (), {"status_code": status_code})()

    @patch("ccc.viewsets.requests.get")
    def test_a_reachable_host_that_accepts_the_token_succeeds(self, get):
        get.side_effect = [self._answer(200), self._answer(200)]

        response = self.client.post(self.url)

        self.assertTrue(response.data["success"], response.data)
        self.assertEqual(get.call_args_list[0].args[0], "https://lab.example.org:443/api/v1/site-config/public/")
        self.assertEqual(get.call_args_list[1].kwargs["headers"], {"Authorization": "DeviceToken abc"})

    @patch("ccc.viewsets.requests.get")
    def test_a_rejected_token_is_reported(self, get):
        get.side_effect = [self._answer(200), self._answer(401)]

        response = self.client.post(self.url)

        self.assertFalse(response.data["success"])
        self.assertIn("401", response.data["message"])

    @patch("ccc.viewsets.requests.get")
    def test_an_unreachable_host_is_reported(self, get):
        get.side_effect = requests.ConnectionError()

        response = self.client.post(self.url)

        self.assertFalse(response.data["success"])
        self.assertIn("ConnectionError", response.data["message"])

    def test_a_host_with_an_odd_protocol_is_not_contacted(self):
        self.host.host_protocol = "file"
        self.host.save()

        with patch("ccc.viewsets.requests.get") as get:
            response = self.client.post(self.url)

        get.assert_not_called()
        self.assertFalse(response.data["success"])

    def test_only_admins_can_check_a_host(self):
        self.client.force_authenticate(user=User.objects.create_user(username="jane.doe", password="testpass123"))

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
