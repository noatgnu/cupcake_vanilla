from django.contrib.auth.models import User
from django.test import TestCase

from rest_framework.test import APIClient

from ccc.models import LabGroup
from ccv.models import MetadataColumn, MetadataTableTemplate, Schema


class TemplateColumnRemovalTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pw")
        self.template = MetadataTableTemplate.objects.create(name="Plate", owner=self.user)
        self.first = self.template.add_column_to_template(
            {"name": "characteristics[organism]", "type": "characteristics"}
        )
        self.second = self.template.add_column_to_template({"name": "comment[label]", "type": "comment"})
        self.third = self.template.add_column_to_template({"name": "comment[fraction identifier]", "type": "comment"})
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _remove(self, column_id):
        return self.client.post(
            f"/api/v1/metadata-table-templates/{self.template.id}/remove_column/",
            {"column_id": column_id},
            format="json",
        )

    def test_removing_a_column_deletes_it_and_closes_the_gap(self):
        response = self._remove(self.second.id)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(MetadataColumn.objects.filter(id=self.second.id).exists())
        positions = {column.name: column.column_position for column in self.template.user_columns.all()}
        self.assertEqual(positions, {"characteristics[organism]": 0, "comment[fraction identifier]": 1})

    def test_a_column_shared_with_another_template_is_kept(self):
        other = MetadataTableTemplate.objects.create(name="Other", owner=self.user)
        other.user_columns.add(self.second)

        response = self._remove(self.second.id)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(self.template.user_columns.filter(id=self.second.id).exists())
        self.assertTrue(other.user_columns.filter(id=self.second.id).exists())

    def test_an_unknown_column_is_a_bad_request(self):
        self.assertEqual(self._remove(999999).status_code, 400)


class CreateFromSchemaNamesTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        Schema.sync_builtin_schemas()

    def test_schema_names_and_lab_group_create_a_group_template(self):
        user = User.objects.create_user(username="member", password="pw")
        lab_group = LabGroup.objects.create(name="Lab", creator=user)
        lab_group.members.add(user)
        schema = Schema.objects.filter(is_builtin=True, is_active=True).first()
        client = APIClient()
        client.force_authenticate(user)

        response = client.post(
            "/api/v1/metadata-table-templates/create_from_schema/",
            {"name": "From names", "schemas": [schema.name], "lab_group": lab_group.id, "visibility": "group"},
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content)
        template = MetadataTableTemplate.objects.get(id=response.json()["id"])
        self.assertEqual(list(template.schemas.values_list("name", flat=True)), [schema.name])
        self.assertEqual((template.visibility, template.lab_group_id), ("group", lab_group.id))
