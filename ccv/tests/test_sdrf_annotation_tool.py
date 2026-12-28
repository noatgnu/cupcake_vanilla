import io
import zipfile
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from rest_framework.test import APIClient

from ccv.models import MetadataTable
from ccv.tasks.export_utils import export_multiple_sdrf_data, export_sdrf_data
from ccv.tasks.import_utils import import_sdrf_data_bulk
from ccv.tests.test_pool_sdrf_roundtrip import HEADERS
from ccv.utils import _with_annotation_tool

SAMPLES = [
    ["D-HEp3 #1", "homo sapiens", "61Y", "1", "not pooled", "run 1", "label free sample", "file01.raw"],
    ["D-HEp3 #2", "homo sapiens", "62Y", "2", "not pooled", "run 2", "label free sample", "file02.raw"],
]


def _table_text(headers, rows):
    return "\n".join("\t".join(row) for row in [headers, *rows]) + "\n"


def _parsed(text):
    lines = text.strip().split("\n")
    header = lines[0].split("\t")
    return header, [dict(zip(header, line.split("\t"))) for line in lines[1:]]


class AnnotationToolRowsTest(TestCase):
    def test_a_new_column_goes_before_the_factor_values(self):
        rows = [["source name", "comment[data file]", "factor value[disease]"], ["a", "a.raw", "normal"]]
        self.assertEqual(
            _with_annotation_tool(rows, "cupcake-ios v1.4.0"),
            [
                ["source name", "comment[data file]", "comment[sdrf annotation tool]", "factor value[disease]"],
                ["a", "a.raw", "cupcake-ios v1.4.0", "normal"],
            ],
        )

    def test_without_factor_values_the_column_goes_last(self):
        rows = [["source name", "comment[data file]"], ["a", "a.raw"]]
        self.assertEqual(
            _with_annotation_tool(rows, "cupcake v0.0.54")[0],
            ["source name", "comment[data file]", "comment[sdrf annotation tool]"],
        )

    def test_the_older_tool_metadata_column_becomes_the_annotation_tool(self):
        rows = [["source name", "comment[tool metadata]", "comment[data file]"], ["a", "lesSDRF v0.1.0", "a.raw"]]
        self.assertEqual(
            _with_annotation_tool(rows, "cupcake v0.0.54"),
            [["source name", "comment[sdrf annotation tool]", "comment[data file]"], ["a", "cupcake v0.0.54", "a.raw"]],
        )

    def test_both_names_leave_a_single_column(self):
        rows = [
            ["source name", "comment[tool metadata]", "comment[sdrf annotation tool]"],
            ["a", "lesSDRF v0.1.0", "manual curation"],
        ]
        self.assertEqual(
            _with_annotation_tool(rows, "cupcake v0.0.54"),
            [["source name", "comment[sdrf annotation tool]"], ["a", "cupcake v0.0.54"]],
        )

    def test_an_existing_column_is_replaced_on_every_row(self):
        rows = [["source name", "comment[sdrf annotation tool]"], ["a", "lesSDRF v0.1.0"], ["b", ""]]
        self.assertEqual(
            _with_annotation_tool(rows, "cupcake-macos v1.4.0"),
            [
                ["source name", "comment[sdrf annotation tool]"],
                ["a", "cupcake-macos v1.4.0"],
                ["b", "cupcake-macos v1.4.0"],
            ],
        )


@override_settings(CUPCAKE_VERSION="0.0.54")
class AnnotationToolExportTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="pw")
        self.table = MetadataTable.objects.create(name="HEp-3 dormancy", owner=self.owner, sample_count=1)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def load(self, headers, rows):
        import_sdrf_data_bulk(
            _table_text(headers, rows), self.table, self.owner, replace_existing=True, override_sample_count=True
        )
        self.table.refresh_from_db()

    def export(self, **options):
        response = self.client.post(
            "/api/v1/metadata-management/export_sdrf_file/",
            {
                "metadata_table_id": self.table.id,
                "metadata_column_ids": list(self.table.columns.values_list("id", flat=True)),
                "sample_number": self.table.sample_count,
                "export_format": "sdrf",
                **options,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        return _parsed(response.content.decode())

    def test_exports_leave_the_tool_out_unless_asked(self):
        self.load(HEADERS, SAMPLES)
        header, _ = self.export()
        self.assertNotIn("comment[sdrf annotation tool]", header)

    def test_asking_without_a_name_writes_this_servers_cupcake(self):
        self.load(HEADERS, SAMPLES)
        _, rows = self.export(include_annotation_tool=True)
        self.assertEqual([row["comment[sdrf annotation tool]"] for row in rows], ["cupcake v0.0.54"] * 2)

    def test_the_app_can_name_itself(self):
        self.load(HEADERS, SAMPLES)
        _, rows = self.export(include_annotation_tool=True, annotation_tool="cupcake-ios v1.4.0")
        self.assertEqual({row["comment[sdrf annotation tool]"] for row in rows}, {"cupcake-ios v1.4.0"})

    def test_a_name_without_asking_changes_nothing(self):
        self.load(HEADERS, SAMPLES)
        header, _ = self.export(annotation_tool="cupcake-ios v1.4.0")
        self.assertNotIn("comment[sdrf annotation tool]", header)

    def test_an_imported_tool_is_replaced(self):
        self.load(HEADERS + ["comment[sdrf annotation tool]"], [row + ["lesSDRF v0.1.0"] for row in SAMPLES])
        header, rows = self.export(include_annotation_tool=True, annotation_tool="cupcake-android v1.2.0")
        self.assertEqual(header.count("comment[sdrf annotation tool]"), 1)
        self.assertEqual({row["comment[sdrf annotation tool]"] for row in rows}, {"cupcake-android v1.2.0"})

    def test_a_name_outside_the_sdrf_pattern_is_refused(self):
        self.load(HEADERS, SAMPLES)
        response = self.client.post(
            "/api/v1/metadata-management/export_sdrf_file/",
            {
                "metadata_table_id": self.table.id,
                "metadata_column_ids": [],
                "sample_number": 2,
                "export_format": "sdrf",
                "include_annotation_tool": True,
                "annotation_tool": "Cupcake for iOS 1.4",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    @override_settings(CUPCAKE_VERSION="")
    def test_without_a_release_version_the_package_version_is_used(self):
        self.load(HEADERS, SAMPLES)
        _, rows = self.export(include_annotation_tool=True)
        self.assertRegex(rows[0]["comment[sdrf annotation tool]"], r"^cupcake v[\d.]+$")

    def test_the_background_export_passes_the_tool_to_the_task(self):
        self.load(HEADERS, SAMPLES)
        with mock.patch("ccv.async_views.export_sdrf_task") as task:
            task.delay.return_value = None
            response = self.client.post(
                "/api/v1/async-export/sdrf_file/",
                {
                    "metadata_table_id": self.table.id,
                    "metadata_column_ids": [],
                    "sample_number": 2,
                    "export_format": "sdrf",
                    "include_annotation_tool": True,
                    "annotation_tool": "cupcake-macos v1.4.0",
                },
                format="json",
            )
        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(task.delay.call_args.kwargs["annotation_tool"], "cupcake-macos v1.4.0")

    def test_the_export_function_writes_the_tool_too(self):
        self.load(HEADERS, SAMPLES)
        _, rows = _parsed(export_sdrf_data(self.table, self.owner, annotation_tool="cupcake v0.0.54")["sdrf_content"])
        self.assertEqual(rows[1]["comment[sdrf annotation tool]"], "cupcake v0.0.54")

    def bulk_export(self, **options):
        with mock.patch("ccv.async_views.export_multiple_sdrf_task") as task:
            task.delay.return_value = None
            response = self.client.post(
                "/api/v1/async-export/multiple_sdrf_files/",
                {"metadata_table_ids": [self.table.id], **options},
                format="json",
            )
        return response, task

    def test_the_bulk_export_passes_the_tool_to_the_task(self):
        self.load(HEADERS, SAMPLES)
        response, task = self.bulk_export(include_annotation_tool=True, annotation_tool="cupcake v0.0.54")
        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(task.delay.call_args.kwargs["annotation_tool"], "cupcake v0.0.54")

    def test_the_bulk_export_leaves_the_tool_out_unless_asked(self):
        self.load(HEADERS, SAMPLES)
        response, task = self.bulk_export(annotation_tool="cupcake v0.0.54")
        self.assertEqual(response.status_code, 202, response.content)
        self.assertIsNone(task.delay.call_args.kwargs["annotation_tool"])

    def test_the_bulk_export_refuses_a_name_outside_the_sdrf_pattern(self):
        self.load(HEADERS, SAMPLES)
        response, task = self.bulk_export(include_annotation_tool=True, annotation_tool="Cupcake 1.4")
        self.assertEqual(response.status_code, 400)
        task.delay.assert_not_called()

    def test_every_file_in_a_bulk_export_names_the_tool(self):
        self.load(HEADERS, SAMPLES)
        second = MetadataTable.objects.create(name="HEp-3 follow-up", owner=self.owner, sample_count=1)
        import_sdrf_data_bulk(
            _table_text(HEADERS, SAMPLES), second, self.owner, replace_existing=True, override_sample_count=True
        )
        result = export_multiple_sdrf_data([self.table.id, second.id], self.owner, annotation_tool="cupcake v0.0.54")
        with zipfile.ZipFile(io.BytesIO(result["file_data"])) as archive:
            names = [name for name in archive.namelist() if name.endswith(".tsv")]
            self.assertEqual(len(names), 2)
            for name in names:
                _, rows = _parsed(archive.read(name).decode())
                self.assertEqual({row["comment[sdrf annotation tool]"] for row in rows}, {"cupcake v0.0.54"})
