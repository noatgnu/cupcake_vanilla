from datetime import timedelta

from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccv.models import MetadataColumn
from tests.factories import MetadataTableFactory, UserFactory


class MetadataColumnConflictTest(APITestCase):
    def setUp(self):
        self.user = UserFactory.create_user()
        self.table = MetadataTableFactory.create_basic_table(user=self.user, sample_count=10)
        self.column = MetadataColumn.objects.create(
            metadata_table=self.table,
            name="characteristics[organism]",
            type="characteristics",
            value="Homo sapiens",
            column_position=1,
        )
        self.client.force_authenticate(user=self.user)
        self.update_url = reverse("ccv:metadatacolumn-update-column-value", args=[self.column.id])
        self.bulk_url = reverse("ccv:metadatacolumn-bulk-update-sample-values", args=[self.column.id])

    def _serialized_updated_at(self):
        detail_url = reverse("ccv:metadatacolumn-detail", args=[self.column.id])
        response = self.client.get(detail_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.json()["updated_at"]

    def test_update_column_value_succeeds_with_matching_expected_updated_at(self):
        expected = self._serialized_updated_at()
        response = self.client.post(
            self.update_url,
            {
                "value": "Mus musculus",
                "value_type": "default",
                "expected_updated_at": expected,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.column.refresh_from_db()
        self.assertEqual(self.column.value, "Mus musculus")
        self.assertNotEqual(response.json()["column"]["updated_at"], expected)

    def test_update_column_value_returns_409_on_stale_expected_updated_at(self):
        stale = (self.column.updated_at - timedelta(seconds=10)).isoformat()
        response = self.client.post(
            self.update_url,
            {
                "value": "Mus musculus",
                "value_type": "default",
                "expected_updated_at": stale,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        data = response.json()
        self.assertEqual(data["code"], "metadata_column_conflict")
        self.assertEqual(data["column_id"], self.column.id)
        self.assertIsNotNone(data["server_updated_at"])
        self.column.refresh_from_db()
        self.assertEqual(self.column.value, "Homo sapiens")

    def test_update_column_value_without_expected_updated_at_overwrites(self):
        response = self.client.post(
            self.update_url,
            {
                "value": "Rattus norvegicus",
                "value_type": "default",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.column.refresh_from_db()
        self.assertEqual(self.column.value, "Rattus norvegicus")

    def test_update_column_value_rejects_invalid_expected_updated_at(self):
        response = self.client.post(
            self.update_url,
            {
                "value": "Mus musculus",
                "value_type": "default",
                "expected_updated_at": "not-a-timestamp",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_bulk_update_succeeds_with_matching_expected_updated_at(self):
        expected = self._serialized_updated_at()
        response = self.client.post(
            self.bulk_url,
            {
                "updates": [
                    {"sample_index": 1, "value": "Sample A"},
                    {"sample_index": 2, "value": "Sample B"},
                ],
                "expected_updated_at": expected,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()["updated_count"], 2)
        self.column.refresh_from_db()
        self.assertEqual(len(self.column.modifiers), 2)

    def test_bulk_update_returns_409_on_stale_expected_updated_at(self):
        first_expected = self._serialized_updated_at()
        self.column.value = "Updated by someone else"
        self.column.save()

        response = self.client.post(
            self.bulk_url,
            {
                "updates": [
                    {"sample_index": 1, "value": "Sample A"},
                    {"sample_index": 2, "value": "Sample B"},
                ],
                "expected_updated_at": first_expected,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.json()["code"], "metadata_column_conflict")
        self.column.refresh_from_db()
        self.assertEqual(self.column.value, "Updated by someone else")
        self.assertEqual(self.column.modifiers or [], [])

    def test_bulk_update_without_expected_updated_at_overwrites(self):
        response = self.client.post(
            self.bulk_url,
            {
                "updates": [
                    {"sample_index": 1, "value": "Keep Mine A"},
                    {"sample_index": 3, "value": "Keep Mine B"},
                ],
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()["updated_count"], 2)

    def test_bulk_update_rejects_invalid_expected_updated_at(self):
        response = self.client.post(
            self.bulk_url,
            {
                "updates": [{"sample_index": 1, "value": "Sample A"}],
                "expected_updated_at": "invalid",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
