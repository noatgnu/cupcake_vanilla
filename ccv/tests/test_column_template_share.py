from django.contrib.auth.models import User
from django.test import TestCase

from rest_framework.test import APIClient

from ccv.models import MetadataColumnTemplate

URL = "/api/v1/column-templates/"


class ColumnTemplateSharePermissionTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.recipient = User.objects.create_user(username="recipient", password="pw")
        self.template = MetadataColumnTemplate.objects.create(
            name="Organism",
            column_name="characteristics[organism]",
            column_type="characteristics",
            owner=self.owner,
            visibility="private",
        )
        self.owner_client = APIClient()
        self.owner_client.force_authenticate(self.owner)
        self.recipient_client = APIClient()
        self.recipient_client.force_authenticate(self.recipient)

    def _share(self, level):
        response = self.owner_client.post(
            f"{URL}{self.template.id}/share_template/",
            {"user_id": self.recipient.id, "permission_level": level},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def _edit(self):
        return self.recipient_client.patch(f"{URL}{self.template.id}/", {"description": "changed"}, format="json")

    def test_edit_share_lets_the_recipient_edit(self):
        self._share("edit")
        detail = self.recipient_client.get(f"{URL}{self.template.id}/")
        self.assertTrue(detail.json()["can_edit"])
        response = self._edit()
        self.assertEqual(response.status_code, 200, response.content)
        self.template.refresh_from_db()
        self.assertEqual(self.template.description, "changed")

    def test_use_and_view_shares_do_not_allow_editing(self):
        for level in ("use", "view"):
            self._share(level)
            self.assertFalse(self.recipient_client.get(f"{URL}{self.template.id}/").json()["can_edit"])
            self.assertEqual(self._edit().status_code, 403)

    def test_edit_share_does_not_allow_deleting(self):
        self._share("edit")
        self.assertFalse(self.recipient_client.get(f"{URL}{self.template.id}/").json()["can_delete"])
        self.assertEqual(self.recipient_client.delete(f"{URL}{self.template.id}/").status_code, 403)

    def test_edit_share_cannot_edit_a_locked_template(self):
        self._share("edit")
        MetadataColumnTemplate.objects.filter(id=self.template.id).update(is_locked=True)
        self.assertEqual(self._edit().status_code, 403)

    def test_removing_the_share_removes_edit_access(self):
        self._share("edit")
        response = self.owner_client.delete(
            f"{URL}{self.template.id}/unshare_template/", {"user_id": self.recipient.id}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotEqual(self._edit().status_code, 200)
