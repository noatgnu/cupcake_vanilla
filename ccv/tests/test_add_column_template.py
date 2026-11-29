"""Adding a column to a table from a column template keeps the column linked to its template."""

from django.contrib.auth.models import User

from rest_framework.test import APITestCase

from ccv.models import MetadataColumnTemplate, MetadataTable


class AddColumnFromTemplateTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="pw")
        self.table = MetadataTable.objects.create(name="HEp-3 dormancy", owner=self.owner, sample_count=13)
        self.template = MetadataColumnTemplate.objects.create(
            name="developmental stage",
            column_name="characteristics[developmental stage]",
            column_type="characteristics",
            owner=self.owner,
            ontology_type="ms_unique_vocabularies",
            custom_ontology_filters={"ms_unique_vocabularies": {"term_type": "developmental stage"}},
        )
        self.client.force_authenticate(self.owner)

    def test_a_column_added_with_its_template_id_is_linked_to_the_template(self):
        response = self.client.post(
            f"/api/v1/metadata-tables/{self.table.id}/add_column_with_auto_reorder/",
            {
                "column_data": {
                    "name": "characteristics[developmental stage]",
                    "type": "characteristics",
                    "template_id": self.template.id,
                    "ontology_type": "ms_unique_vocabularies",
                    "custom_ontology_filters": {"ms_unique_vocabularies": {"term_type": "developmental stage"}},
                }
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        column = self.table.columns.get(name="characteristics[developmental stage]")
        self.assertEqual(column.template_id, self.template.id)
        self.assertEqual(column.ontology_type, "ms_unique_vocabularies")

    def test_a_column_added_without_a_template_has_none(self):
        response = self.client.post(
            f"/api/v1/metadata-tables/{self.table.id}/add_column_with_auto_reorder/",
            {"column_data": {"name": "comment[notes]", "type": "comment"}},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(self.table.columns.get(name="comment[notes]").template_id)

    def add(self, template_id):
        return self.client.post(
            f"/api/v1/metadata-tables/{self.table.id}/add_column_with_auto_reorder/",
            {"column_data": {"name": "comment[notes]", "type": "comment", "template_id": template_id}},
            format="json",
        )

    def test_a_column_added_with_a_template_that_does_not_exist_is_added_without_the_link(self):
        self.assertEqual(self.add(999999).status_code, 200)
        self.assertIsNone(self.table.columns.get(name="comment[notes]").template_id)

    def test_a_column_added_with_someone_elses_private_template_is_added_without_the_link(self):
        stranger = User.objects.create_user("stranger", password="pw")
        private = MetadataColumnTemplate.objects.create(
            name="internal notes",
            column_name="comment[notes]",
            column_type="comment",
            owner=stranger,
            visibility="private",
        )
        self.assertEqual(self.add(private.id).status_code, 200)
        self.assertIsNone(self.table.columns.get(name="comment[notes]").template_id)
