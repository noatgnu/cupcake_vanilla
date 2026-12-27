import os
import tempfile
import uuid
from types import SimpleNamespace
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccc.models import LabGroupPermission
from ccm.models import InstrumentJob, InstrumentJobAnnotation
from ccv.chunked_upload import MetadataChunkedUploadView
from ccv.models import MetadataColumn
from ccv.permissions import _effective_import_type
from tests.factories import LabGroupFactory, MetadataTableFactory, UserFactory


class StaffOnlyRuleTest(APITestCase):
    def setUp(self):
        self.submitter = UserFactory.create_user()
        self.assigned = UserFactory.create_user()
        self.group_member = UserFactory.create_user()
        self.site_staff = UserFactory.create_user(is_staff=True)
        self.outsider = UserFactory.create_user()
        self.lab_group = LabGroupFactory.create_lab_group()
        self.lab_group.members.add(self.group_member, self.assigned)
        LabGroupPermission.objects.create(lab_group=self.lab_group, user=self.assigned, can_process_jobs=True)
        self.table = MetadataTableFactory.create_basic_table(user=self.submitter, sample_count=2, source_app="ccm")
        self.job = InstrumentJob.objects.create(
            user=self.submitter,
            lab_group=self.lab_group,
            job_type="analysis",
            job_name="Rule Job",
            status="submitted",
            metadata_table=self.table,
        )
        self.job.staff.add(self.assigned)
        self.user_column = MetadataColumn.objects.create(
            metadata_table=self.table, name="characteristics[organism]", type="characteristics", column_position=0
        )
        self.staff_column = MetadataColumn.objects.create(
            metadata_table=self.table,
            name="comment[instrument]",
            type="comment",
            column_position=1,
            value="before",
            staff_only=True,
        )

    def staff_side(self):
        return [self.assigned, self.group_member, self.site_staff]

    def patch_staff_column(self, user, value):
        self.client.force_authenticate(user=user)
        return self.client.patch(
            reverse("ccv:metadatacolumn-detail", args=[self.staff_column.id]), {"value": value}, format="json"
        )

    def test_staff_side_can_edit_staff_only_column(self):
        for index, user in enumerate(self.staff_side()):
            response = self.patch_staff_column(user, f"value {index}")
            self.assertEqual(response.status_code, status.HTTP_200_OK, user.username)
            self.staff_column.refresh_from_db()
            self.assertEqual(self.staff_column.value, f"value {index}")

    def test_submitter_and_outsider_cannot_edit_staff_only_column(self):
        for user in [self.submitter, self.outsider]:
            response = self.patch_staff_column(user, "forged")
            self.assertIn(response.status_code, [status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND])
        self.staff_column.refresh_from_db()
        self.assertEqual(self.staff_column.value, "before")

    def test_job_flag_follows_rule(self):
        for user, expected in [
            (self.assigned, True),
            (self.group_member, True),
            (self.site_staff, True),
            (self.submitter, False),
        ]:
            self.client.force_authenticate(user=user)
            response = self.client.get(reverse("ccm:instrumentjob-detail", args=[self.job.id]))
            self.assertEqual(response.status_code, status.HTTP_200_OK, user.username)
            self.assertEqual(response.data["can_edit_staff_only_columns"], expected, user.username)

    def test_table_can_edit_includes_staff_side(self):
        for user in self.staff_side():
            self.assertTrue(self.table.can_edit(user), user.username)
        self.assertFalse(self.table.can_edit(self.outsider))

    def test_draft_job_table_stays_with_owner(self):
        self.job.status = "draft"
        self.job.save(update_fields=["status"])
        self.assertTrue(self.table.can_edit(self.submitter))
        self.assertFalse(self.table.can_edit(self.group_member))

    def test_bulk_staff_only_update_follows_rule(self):
        url = reverse("ccv:metadatatable-bulk-update-staff-only", args=[self.table.id])
        self.client.force_authenticate(user=self.group_member)
        response = self.client.post(url, {"column_ids": [self.user_column.id], "staff_only": True}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["updated_count"], 1)
        self.user_column.refresh_from_db()
        self.assertTrue(self.user_column.staff_only)

        self.client.force_authenticate(user=self.submitter)
        response = self.client.post(url, {"column_ids": [self.staff_column.id], "staff_only": False}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.staff_column.refresh_from_db()
        self.assertTrue(self.staff_column.staff_only)

    def test_bulk_delete_staff_only_column_follows_rule(self):
        url = reverse("ccv:metadatatable-bulk-delete-columns", args=[self.table.id])
        self.client.force_authenticate(user=self.submitter)
        response = self.client.post(url, {"column_ids": [self.staff_column.id]}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(MetadataColumn.objects.filter(id=self.staff_column.id).exists())

        self.client.force_authenticate(user=self.site_staff)
        response = self.client.post(url, {"column_ids": [self.staff_column.id]}, format="json")
        self.assertEqual(response.data["deleted_count"], 1)
        self.assertFalse(MetadataColumn.objects.filter(id=self.staff_column.id).exists())

    def test_import_scope_follows_rule(self):
        for user in self.staff_side():
            self.assertEqual(_effective_import_type("both", user, self.table), "both", user.username)
        self.assertEqual(_effective_import_type("both", self.submitter, self.table), "user_metadata")

    def test_group_member_import_writes_staff_column(self):
        content = (
            "source name\tcharacteristics[organism]\tcomment[instrument]\nS1\thuman\tOrbitrap\nS2\thuman\tOrbitrap\n"
        )
        self.client.force_authenticate(user=self.group_member)
        response = self.client.post(
            reverse("ccv:metadatamanagement-import-sdrf-file"),
            {
                "file": SimpleUploadedFile(
                    "rule.sdrf.tsv", content.encode("utf-8"), content_type="text/tab-separated-values"
                ),
                "metadata_table_id": self.table.id,
                "import_type": "both",
                "replace_existing": True,
                "create_pools": False,
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        staff_column = self.table.columns.get(name="comment[instrument]")
        self.assertEqual(staff_column.value, "Orbitrap")
        self.assertTrue(staff_column.staff_only)


class JobStaffSideRuleTest(APITestCase):
    def setUp(self):
        self.submitter = UserFactory.create_user()
        self.assigned = UserFactory.create_user()
        self.group_member = UserFactory.create_user()
        self.site_staff = UserFactory.create_user(is_staff=True)
        self.outsider = UserFactory.create_user()
        self.lab_group = LabGroupFactory.create_lab_group()
        self.lab_group.members.add(self.group_member, self.assigned)
        LabGroupPermission.objects.create(lab_group=self.lab_group, user=self.assigned, can_process_jobs=True)
        self.table = MetadataTableFactory.create_basic_table(user=self.submitter, sample_count=1, source_app="ccm")
        self.job = InstrumentJob.objects.create(
            user=self.submitter,
            lab_group=self.lab_group,
            job_type="analysis",
            job_name="Group Job",
            status="submitted",
            metadata_table=self.table,
        )
        self.job.staff.add(self.assigned)

    def test_group_member_can_edit_job_with_other_staff_assigned(self):
        self.client.force_authenticate(user=self.group_member)
        response = self.client.patch(
            reverse("ccm:instrumentjob-detail", args=[self.job.id]), {"method": "label free"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.job.refresh_from_db()
        self.assertEqual(self.job.method, "label free")

    def test_outsider_cannot_edit_job(self):
        self.assertFalse(self.job.can_edit(self.outsider))
        self.assertFalse(self.job.can_edit(self.submitter))

    def test_job_edit_flags_match_staff_only_rule(self):
        for user in [self.assigned, self.group_member, self.site_staff]:
            self.assertTrue(self.job.can_edit(user), user.username)
            self.assertTrue(self.job.can_user_edit_metadata(user), user.username)

    def test_group_member_can_view_and_add_job_notes(self):
        note = InstrumentJobAnnotation(instrument_job=self.job)
        self.assertTrue(note.can_create(self.group_member))
        self.assertTrue(note.can_view(self.group_member))
        self.assertTrue(note.can_create(self.site_staff))
        self.assertFalse(note.can_create(self.outsider))

    def test_group_member_can_complete_job(self):
        self.job.status = "in_progress"
        self.job.save(update_fields=["status"])
        self.client.force_authenticate(user=self.group_member)
        response = self.client.post(reverse("ccm:instrumentjob-complete", args=[self.job.id]))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, "completed")


class ChunkedImportScopeTest(APITestCase):
    def setUp(self):
        self.submitter = UserFactory.create_user()
        self.group_member = UserFactory.create_user()
        self.lab_group = LabGroupFactory.create_lab_group()
        self.lab_group.members.add(self.group_member)
        self.table = MetadataTableFactory.create_basic_table(user=self.submitter, sample_count=1, source_app="ccm")
        InstrumentJob.objects.create(
            user=self.submitter,
            lab_group=self.lab_group,
            job_type="analysis",
            job_name="Chunked Job",
            status="submitted",
            metadata_table=self.table,
        )
        handle = tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False)
        handle.write("source name\tcomment[instrument]\nS1\tforged\n")
        handle.close()
        self.addCleanup(os.remove, handle.name)
        self.upload = SimpleNamespace(
            id=uuid.uuid4(), filename="scope.tsv", file=SimpleNamespace(path=handle.name, size=40, name=handle.name)
        )

    def complete(self, user, **data):
        request = SimpleNamespace(user=user, data={"metadata_table_id": str(self.table.id), **data})
        with mock.patch("ccv.chunked_upload.import_sdrf_task") as task:
            task.delay.return_value = None
            response = MetadataChunkedUploadView().on_completion(self.upload, request)
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED, response.data)
        return task.delay.call_args.kwargs["import_type"]

    def test_submitter_upload_is_limited_to_submitter_columns(self):
        self.assertEqual(self.complete(self.submitter), "user_metadata")
        self.assertEqual(self.complete(self.submitter, import_type="both"), "user_metadata")

    def test_staff_side_upload_keeps_requested_scope(self):
        self.assertEqual(self.complete(self.group_member), "both")
        self.assertEqual(self.complete(self.group_member, import_type="user_metadata"), "user_metadata")

    def test_unknown_import_type_falls_back_to_submitter_columns(self):
        self.assertEqual(_effective_import_type("everything", self.group_member, self.table), "user_metadata")
