from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from rest_framework.test import APIClient

from ccc.models import AsyncTaskStatus
from ccv.models import MetadataColumn
from ccv.tasks.import_utils import (
    _current_sample_values,
    apply_column_override,
    compute_column_override_diff,
    parse_override_file,
)
from ccv.tasks.reorder_tasks import reorder_metadata_table_columns_task
from tests.factories import MetadataTableFactory, UserFactory


class ColumnOverrideTests(TestCase):
    def setUp(self):
        self.user = UserFactory.create_user()
        self.table = MetadataTableFactory.create_basic_table(user=self.user, sample_count=4)
        self.column = MetadataColumn.objects.create(
            metadata_table=self.table,
            name="characteristics[organism part]",
            type="characteristics",
            value="liver",
            modifiers=[{"samples": "4", "value": "kidney"}],
            column_position=1,
        )

    def _override(self, tsv, update_value=True, update_modifiers=True, name="override.tsv"):
        file_type = "csv" if name.endswith(".csv") else "tsv"
        parsed = parse_override_file(tsv.encode(), file_type)
        mapping = [{"fileColIndex": 0, "columnId": self.column.id}]
        diff = compute_column_override_diff(self.table, parsed, mapping, update_value, update_modifiers)
        apply_column_override(self.table, diff)
        self.column.refresh_from_db()
        return diff

    def _values(self):
        return _current_sample_values(self.column, 4)

    def test_samples_beyond_the_file_keep_their_values(self):
        diff = self._override("characteristics[organism part]\nheart\nheart\n")
        self.assertIn("trailing 2 samples keep existing values", diff["warnings"][0])
        self.assertEqual(self._values(), {1: "heart", 2: "heart", 3: "liver", 4: "kidney"})

    def test_updating_only_the_default_keeps_per_sample_values(self):
        self._override("characteristics[organism part]\nlung\nlung\nlung\nlung\n", update_modifiers=False)
        self.assertEqual(self.column.value, "lung")
        self.assertEqual(self.column.modifiers, [{"samples": "4", "value": "kidney"}])

    def test_updating_only_per_sample_values_keeps_the_default(self):
        self._override("characteristics[organism part]\nliver\nbrain\nliver\nliver\n", update_value=False)
        self.assertEqual(self.column.value, "liver")
        self.assertEqual(self._values(), {1: "liver", 2: "brain", 3: "liver", 4: "liver"})

    def test_not_applicable_and_not_available_cells_are_kept(self):
        self._override("characteristics[organism part]\nheart\nnot applicable\nheart\nnot available\n")
        self.assertEqual(self._values(), {1: "heart", 2: "not applicable", 3: "heart", 4: "not available"})

    def test_empty_cells_keep_the_current_value(self):
        self._override("characteristics[organism part]\tassay name\nheart\trun 1\n\trun 2\nheart\trun 3\n\trun 4\n")
        self.assertEqual(self._values(), {1: "heart", 2: "liver", 3: "heart", 4: "kidney"})

    def test_blank_rows_in_the_middle_keep_their_sample_and_trailing_ones_are_dropped(self):
        parsed = parse_override_file(b"a\tb\n1\tx\n\t\n3\tz\n\n\t\n", "tsv")
        self.assertEqual(parsed["rows"], [["1", "x"], ["", ""], ["3", "z"]])
        self._override("characteristics[organism part]\nheart\n\nbrain\n")
        self.assertEqual(self._values(), {1: "heart", 2: "liver", 3: "brain", 4: "kidney"})

    def test_csv_files_are_split_on_commas_with_quotes(self):
        parsed = parse_override_file(b'source name,characteristics[organism]\n"sample 1","homo sapiens, male"\n', "csv")
        self.assertEqual(parsed["headers"], ["source name", "characteristics[organism]"])
        self.assertEqual(parsed["rows"], [["sample 1", "homo sapiens, male"]])

    def test_tsv_files_keep_quotes_and_commas(self):
        parsed = parse_override_file(b'source name\tcomment[note]\r\nsample 1\t"a, b"\r\n', "tsv")
        self.assertEqual(parsed["headers"], ["source name", "comment[note]"])
        self.assertEqual(parsed["rows"], [["sample 1", '"a, b"']])

    def test_column_mapping_endpoint_reads_csv_uploads(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        upload = SimpleUploadedFile("override.csv", b"source name,characteristics[organism part]\nsample 1,heart\n")
        response = client.post(
            reverse("ccv:metadatatable-suggest-column-mapping", args=[self.table.id]),
            {"file": upload},
            format="multipart",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [h["header"] for h in response.data["fileHeaders"]], ["source name", "characteristics[organism part]"]
        )


class ReorderTaskFailureTests(TestCase):
    def test_a_failed_reorder_marks_the_task_failed(self):
        user = UserFactory.create_user()
        task = AsyncTaskStatus.objects.create(task_type="REORDER_TABLE_COLUMNS", user=user)
        reorder_metadata_table_columns_task(metadata_table_id=999999, user_id=user.id, task_id=str(task.id))
        task.refresh_from_db()
        self.assertEqual(task.status, "FAILURE")
        self.assertTrue(task.error_message)
