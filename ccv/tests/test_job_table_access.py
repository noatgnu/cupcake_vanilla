from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccm.models import InstrumentJob
from tests.factories import LabGroupFactory, MetadataTableFactory, UserFactory


class JobTableAccessTest(APITestCase):
    def setUp(self):
        self.submitter = UserFactory.create_user()
        self.job_staff = UserFactory.create_user()
        self.outsider = UserFactory.create_user()
        self.lab_group = LabGroupFactory.create_lab_group()
        self.table = MetadataTableFactory.create_basic_table(user=self.submitter, sample_count=2, source_app="ccm")
        self.job = InstrumentJob.objects.create(
            user=self.submitter,
            lab_group=self.lab_group,
            job_type="analysis",
            job_name="Access Job",
            status="submitted",
            metadata_table=self.table,
        )
        self.job.staff.add(self.job_staff)
        self.detail_url = reverse("ccv:metadatatable-detail", args=[self.table.id])

    def test_assigned_staff_can_open_submitters_job_table(self):
        self.client.force_authenticate(user=self.job_staff)
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["id"], self.table.id)

    def test_submitter_can_open_own_job_table(self):
        self.client.force_authenticate(user=self.submitter)
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_unrelated_user_cannot_open_job_table(self):
        self.client.force_authenticate(user=self.outsider)
        response = self.client.get(self.detail_url)
        self.assertIn(response.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

    def test_unrelated_user_cannot_edit_job_table(self):
        self.client.force_authenticate(user=self.outsider)
        response = self.client.patch(self.detail_url, {"name": "Renamed"}, format="json")
        self.assertIn(response.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))
        self.table.refresh_from_db()
        self.assertNotEqual(self.table.name, "Renamed")

    def test_list_still_hides_job_tables(self):
        self.client.force_authenticate(user=self.job_staff)
        response = self.client.get(reverse("ccv:metadatatable-list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        ids = [row["id"] for row in response.data.get("results", response.data)]
        self.assertNotIn(self.table.id, ids)
