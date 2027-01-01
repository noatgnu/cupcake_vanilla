from django.contrib.auth.models import User

from rest_framework.test import APITestCase

from ccm.models import Instrument
from ccv.models import MetadataColumn, MetadataColumnTemplate, MetadataTable


class InstrumentMetadataColumnTemplateLinkTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner")
        self.outsider = User.objects.create_user(username="outsider")
        self.instrument = Instrument.objects.create(instrument_name="Orbitrap", user=self.owner)
        self.instrument.metadata_table = MetadataTable.objects.create(name="Orbitrap metadata", owner=self.owner)
        self.instrument.save()
        self.public_template = MetadataColumnTemplate.objects.create(
            name="Instrument",
            column_name="comment[instrument]",
            column_type="comment",
            owner=self.outsider,
            visibility="public",
        )
        self.hidden_template = MetadataColumnTemplate.objects.create(
            name="Private instrument",
            column_name="comment[instrument]",
            column_type="comment",
            owner=self.outsider,
            visibility="private",
        )
        self.client.force_authenticate(self.owner)

    def _add(self, **extra):
        return self.client.post(
            f"/api/v1/instruments/{self.instrument.id}/add_metadata_column/",
            {"name": "comment[instrument]", "type": "comment", **extra},
            format="json",
        )

    def test_a_visible_template_is_linked(self):
        response = self._add(template_id=self.public_template.id)
        self.assertEqual(response.status_code, 201, response.content)
        column = MetadataColumn.objects.get(id=response.json()["column"]["id"])
        self.assertEqual(column.template, self.public_template)
        self.assertEqual(response.json()["column"]["template"], self.public_template.id)

    def test_a_template_the_user_cannot_see_is_not_linked(self):
        response = self._add(template_id=self.hidden_template.id)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertIsNone(MetadataColumn.objects.get(id=response.json()["column"]["id"]).template)

    def test_no_template_keeps_the_column_unlinked(self):
        response = self._add()
        self.assertEqual(response.status_code, 201, response.content)
        self.assertIsNone(MetadataColumn.objects.get(id=response.json()["column"]["id"]).template)
