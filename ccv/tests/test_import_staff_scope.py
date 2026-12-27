import io

from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from openpyxl import Workbook
from rest_framework import status
from rest_framework.test import APITestCase

from ccc.models import ResourcePermission, ResourceRole
from ccm.models import InstrumentJob
from ccv.models import MetadataColumn
from ccv.permissions import _effective_import_type
from tests.factories import LabGroupFactory, MetadataTableFactory, UserFactory


class ImportStaffScopeTest(APITestCase):
    def setUp(self):
        self.submitter = UserFactory.create_user()
        self.job_staff = UserFactory.create_user()
        self.lab_group = LabGroupFactory.create_lab_group()
        self.table = MetadataTableFactory.create_basic_table(
            user=self.submitter, lab_group=self.lab_group, sample_count=4, source_app="ccm"
        )
        ResourcePermission.objects.create(
            resource_content_type=ContentType.objects.get_for_model(self.table),
            resource_object_id=self.table.pk,
            user=self.job_staff,
            role=ResourceRole.EDITOR,
        )
        self.job = InstrumentJob.objects.create(
            user=self.submitter,
            lab_group=self.lab_group,
            job_type="analysis",
            job_name="Scope Job",
            status="submitted",
            metadata_table=self.table,
        )
        self.job.staff.add(self.job_staff)
        self.submitter_column = MetadataColumn.objects.create(
            metadata_table=self.table, name="characteristics[organism]", type="characteristics", column_position=0
        )
        self.staff_column = MetadataColumn.objects.create(
            metadata_table=self.table,
            name="comment[instrument]",
            type="comment",
            column_position=1,
            value="staff value",
            staff_only=True,
        )

    def sdrf_upload(self, content):
        return SimpleUploadedFile("scope.sdrf.tsv", content.encode("utf-8"), content_type="text/tab-separated-values")

    def post_sdrf(self, user, content, **extra):
        self.client.force_authenticate(user=user)
        payload = {
            "file": self.sdrf_upload(content),
            "metadata_table_id": self.table.id,
            "replace_existing": True,
            "create_pools": False,
        }
        payload.update(extra)
        return self.client.post(reverse("ccv:metadatamanagement-import-sdrf-file"), payload, format="multipart")

    def test_effective_import_type_follows_job_staff_rule(self):
        self.assertEqual(_effective_import_type("both", self.submitter, self.table), "user_metadata")
        self.assertEqual(_effective_import_type("staff_metadata", self.submitter, self.table), "user_metadata")
        self.assertEqual(_effective_import_type("both", self.job_staff, self.table), "both")
        self.assertEqual(_effective_import_type("user_metadata", self.job_staff, self.table), "user_metadata")

    def test_submitter_cannot_widen_scope_to_touch_staff_columns(self):
        content = "source name\tcomment[instrument]\nS1\tforged\nS2\tforged\n"

        response = self.post_sdrf(self.submitter, content, import_type="both")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.staff_column.refresh_from_db()
        self.assertTrue(self.staff_column.staff_only)
        self.assertEqual(self.staff_column.value, "staff value")
        self.assertFalse(MetadataColumn.objects.filter(id=self.submitter_column.id).exists())

    def test_assigned_job_staff_can_write_staff_columns(self):
        content = "source name\tcomment[instrument]\nS1\tOrbitrap\nS2\tOrbitrap\n"

        response = self.post_sdrf(self.job_staff, content, import_type="both")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        column = self.table.columns.get(name="comment[instrument]")
        self.assertEqual(column.value, "Orbitrap")

    def test_replace_moves_kept_staff_columns_after_imported_columns(self):
        content = "source name\tcharacteristics[organism]\tassay name\nS1\thomo sapiens\trun 1\n"

        response = self.post_sdrf(self.submitter, content)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        positions = list(self.table.columns.order_by("column_position").values_list("name", "column_position"))
        self.assertEqual(
            positions,
            [
                ("source name", 0),
                ("characteristics[organism]", 1),
                ("assay name", 2),
                ("comment[instrument]", 3),
            ],
        )

    def test_override_sample_count_uses_file_rows(self):
        content = "source name\tcharacteristics[organism]\nS1\thomo sapiens\nS2\thomo sapiens\n"

        response = self.post_sdrf(self.submitter, content, override_sample_count=True)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.table.refresh_from_db()
        self.assertEqual(self.table.sample_count, 2)

    def test_sample_count_kept_without_override(self):
        content = "source name\tcharacteristics[organism]\nS1\thomo sapiens\nS2\thomo sapiens\n"

        response = self.post_sdrf(self.submitter, content)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.table.refresh_from_db()
        self.assertEqual(self.table.sample_count, 4)

    def excel_upload(self, headers, rows, column_map):
        workbook = Workbook()
        main = workbook.active
        main.title = "main"
        main.append(headers)
        for row in rows:
            main.append(row)
        mapping = workbook.create_sheet("id_metadata_column_map")
        mapping.append(["id", "column", "name", "type", "hidden"])
        for entry in column_map:
            mapping.append(entry)
        buffer = io.BytesIO()
        workbook.save(buffer)
        return SimpleUploadedFile(
            "scope.xlsx",
            buffer.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def post_excel(self, user, upload, **extra):
        self.client.force_authenticate(user=user)
        payload = {"file": upload, "metadata_table_id": self.table.id, "create_pools": False}
        payload.update(extra)
        return self.client.post(reverse("ccv:metadatamanagement-import-excel-file"), payload, format="multipart")

    def test_excel_replace_keeps_staff_columns_for_submitter(self):
        upload = self.excel_upload(
            ["comment[instrument]"],
            [["forged"], ["forged"]],
            [[self.staff_column.id, 0, "comment[instrument]", "comment", False]],
        )

        response = self.post_excel(self.submitter, upload, replace_existing=True, import_type="both")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.staff_column.refresh_from_db()
        self.assertEqual(self.staff_column.value, "staff value")

    def test_excel_column_map_cannot_target_another_tables_column(self):
        other_table = MetadataTableFactory.create_basic_table(sample_count=4)
        foreign_column = MetadataColumn.objects.create(
            metadata_table=other_table, name="characteristics[organism]", type="characteristics", value="untouched"
        )
        upload = self.excel_upload(
            ["characteristics[organism]"],
            [["hijacked"], ["hijacked"]],
            [[foreign_column.id, 0, "characteristics[organism]", "characteristics", False]],
        )

        response = self.post_excel(self.submitter, upload)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        foreign_column.refresh_from_db()
        self.assertEqual(foreign_column.value, "untouched")
        self.assertEqual(foreign_column.metadata_table_id, other_table.id)
