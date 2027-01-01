from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from rest_framework import status
from rest_framework.test import APIClient

from ccc.models import LabGroup, ResourcePermission, ResourceRole, ResourceVisibility
from ccv.models import MetadataColumn, MetadataTable, MetadataTableTemplate


class MetadataTableDetailAccessTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.editor = User.objects.create_user(username="editor", password="pw")
        self.viewer = User.objects.create_user(username="viewer", password="pw")
        self.member = User.objects.create_user(username="member", password="pw")
        self.stranger = User.objects.create_user(username="stranger", password="pw")
        self.staff = User.objects.create_user(username="staff", password="pw", is_staff=True)
        self.lab_group = LabGroup.objects.create(name="Lab", creator=self.owner)
        self.lab_group.members.add(self.member)
        self.table = MetadataTable.objects.create(
            name="Shared Table",
            owner=self.owner,
            lab_group=self.lab_group,
            sample_count=2,
            visibility=ResourceVisibility.PRIVATE,
        )
        MetadataColumn.objects.create(
            metadata_table=self.table,
            name="characteristics[organism]",
            type="characteristics",
            column_position=0,
            value="homo sapiens",
        )
        self.share(self.editor, ResourceRole.EDITOR)
        self.share(self.viewer, ResourceRole.VIEWER)
        self.client = APIClient()
        self.url = f"/api/v1/metadata-tables/{self.table.id}/"

    def share(self, user, role):
        ResourcePermission.objects.create(
            resource_content_type=ContentType.objects.get_for_model(self.table),
            resource_object_id=self.table.pk,
            user=user,
            role=role,
        )

    def get(self, user, query=""):
        self.client.force_authenticate(user=user)
        return self.client.get(self.url + query)

    def test_shared_users_can_open_the_table(self):
        for user in (self.owner, self.editor, self.viewer, self.staff):
            response = self.get(user)
            self.assertEqual(response.status_code, status.HTTP_200_OK, user.username)
            self.assertEqual(len(response.data["columns"]), 1)

    def test_group_members_can_open_a_group_table(self):
        self.assertIn(self.get(self.member).status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))
        self.table.visibility = ResourceVisibility.GROUP
        self.table.save()
        self.assertEqual(self.get(self.member).status_code, status.HTTP_200_OK)

    def test_strangers_still_cannot_open_the_table(self):
        self.assertIn(self.get(self.stranger).status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

    def test_show_shared_on_a_single_table_no_longer_fails(self):
        self.assertEqual(self.get(self.viewer, "?show_shared=true").status_code, status.HTTP_200_OK)
        self.assertIn(
            self.get(self.stranger, "?show_shared=true").status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )

    def test_editor_can_change_settings_but_viewer_cannot(self):
        self.client.force_authenticate(user=self.editor)
        response = self.client.patch(self.url, {"description": "edited"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.table.refresh_from_db()
        self.assertEqual(self.table.description, "edited")

        self.client.force_authenticate(user=self.viewer)
        response = self.client.patch(self.url, {"description": "viewer"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_only_owner_admin_or_staff_can_delete(self):
        for user in (self.editor, self.viewer):
            self.client.force_authenticate(user=user)
            self.assertEqual(self.client.delete(self.url).status_code, status.HTTP_403_FORBIDDEN, user.username)
        self.assertTrue(MetadataTable.objects.filter(pk=self.table.pk).exists())

        admin = User.objects.create_user(username="admin", password="pw")
        self.share(admin, ResourceRole.ADMIN)
        self.client.force_authenticate(user=admin)
        self.assertEqual(self.client.delete(self.url).status_code, status.HTTP_204_NO_CONTENT)

    def test_owner_can_delete(self):
        self.client.force_authenticate(user=self.owner)
        self.assertEqual(self.client.delete(self.url).status_code, status.HTTP_204_NO_CONTENT)

    def test_list_still_shows_only_own_tables_by_default(self):
        self.client.force_authenticate(user=self.viewer)
        self.assertEqual(self.client.get("/api/v1/metadata-tables/").data["count"], 0)
        self.assertEqual(self.client.get("/api/v1/metadata-tables/?show_shared=true").data["count"], 1)

    def test_table_reports_what_the_user_can_do(self):
        expected = {
            self.owner: (True, True),
            self.editor: (True, False),
            self.viewer: (False, False),
            self.staff: (True, True),
        }
        for user, (can_edit, can_delete) in expected.items():
            data = self.get(user).data
            self.assertEqual((data["can_edit"], data["can_delete"]), (can_edit, can_delete), user.username)

    def test_a_table_made_from_a_template_reports_owner_rights(self):
        template = MetadataTableTemplate.objects.create(name="Template", owner=self.viewer)
        self.client.force_authenticate(user=self.viewer)
        response = self.client.post(
            "/api/v1/metadata-table-templates/create_table_from_template/",
            {"name": "From Template", "template_id": template.id, "sample_count": 2},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertTrue(response.data["can_edit"])
        self.assertTrue(response.data["can_delete"])
