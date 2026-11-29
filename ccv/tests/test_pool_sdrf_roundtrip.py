"""Sample pools read from and written to SDRF files, following the SDRF-Proteomics pooled samples section."""

from django.contrib.auth.models import User
from django.test import TestCase

from rest_framework.test import APIClient

from ccv.models import MetadataTable
from ccv.tasks.export_utils import export_sdrf_data
from ccv.tasks.import_utils import import_sdrf_data_bulk

HEADERS = [
    "source name",
    "characteristics[organism]",
    "characteristics[age]",
    "characteristics[biological replicate]",
    "characteristics[pooled sample]",
    "assay name",
    "comment[label]",
    "comment[data file]",
]


def sdrf(*rows):
    """An SDRF file's text with the test headers and these rows."""
    return "\n".join("\t".join(row) for row in [HEADERS, *rows]) + "\n"


class PoolRoundTripTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="pw")

    def round_trip(self, content):
        table = MetadataTable.objects.create(name="TMT study", owner=self.owner, sample_count=1)
        import_sdrf_data_bulk(content, table, self.owner, replace_existing=True, override_sample_count=True)
        lines = export_sdrf_data(table, self.owner, include_pools=True)["sdrf_content"].strip().split("\n")
        header = lines[0].split("\t")
        rows = [dict(zip(header, line.split("\t"))) for line in lines[1:]]
        table.refresh_from_db()
        return table, rows

    def test_a_reference_pool_of_known_samples_is_written_back_as_one_pool_row(self):
        table, rows = self.round_trip(
            sdrf(
                ["sample_1", "homo sapiens", "45Y", "1", "not pooled", "run 1", "TMT126", "file01.raw"],
                ["sample_2", "homo sapiens", "52Y", "2", "not pooled", "run 1", "TMT127N", "file01.raw"],
                [
                    "pooled_ref",
                    "homo sapiens",
                    "pooled",
                    "pooled",
                    "SN=sample_1;SN=sample_2",
                    "run 1",
                    "TMT131C",
                    "file01.raw",
                ],
            )
        )
        self.assertEqual(table.sample_count, 2)
        self.assertEqual(table.sample_pools.count(), 1)
        self.assertEqual([row["source name"] for row in rows], ["sample_1", "sample_2", "pooled_ref"])
        self.assertEqual([row["characteristics[pooled sample]"] for row in rows[:2]], ["not pooled", "not pooled"])
        pool = rows[2]
        self.assertEqual(pool["characteristics[pooled sample]"], "SN=sample_1;SN=sample_2")
        self.assertEqual(pool["characteristics[age]"], "pooled")
        self.assertEqual(pool["characteristics[biological replicate]"], "pooled")
        self.assertEqual(pool["comment[label]"], "TMT131C")
        self.assertEqual(pool["comment[data file]"], "file01.raw")

    def test_a_pool_of_unknown_samples_stays_one_pooled_row(self):
        table, rows = self.round_trip(
            sdrf(
                ["sample_1", "homo sapiens", "45Y", "1", "not pooled", "run 1", "label free sample", "file01.raw"],
                ["mixed", "homo sapiens", "pooled", "pooled", "pooled", "run 2", "label free sample", "file02.raw"],
            )
        )
        self.assertEqual(table.sample_pools.count(), 0)
        self.assertEqual([row["source name"] for row in rows], ["sample_1", "mixed"])
        self.assertEqual([row["characteristics[pooled sample]"] for row in rows], ["not pooled", "pooled"])
        self.assertEqual(rows[1]["comment[data file]"], "file02.raw")


class PoolCreatedInTheAppTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="pw")
        self.table = MetadataTable.objects.create(name="TMT study", owner=self.owner, sample_count=1)
        import_sdrf_data_bulk(
            sdrf(
                ["sample_1", "homo sapiens", "45Y", "1", "not pooled", "run 1", "TMT126", "file01.raw"],
                ["sample_2", "homo sapiens", "52Y", "2", "not pooled", "run 1", "TMT127N", "file01.raw"],
            ),
            self.table,
            self.owner,
            replace_existing=True,
            override_sample_count=True,
        )

    def test_a_pool_takes_the_values_its_members_share_and_pooled_where_they_differ(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        created = client.post(
            "/api/v1/sample-pools/",
            {
                "metadata_table": self.table.id,
                "pool_name": "pooled_ref",
                "pooled_and_independent_samples": [1, 2],
                "is_reference": True,
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        pool = self.table.sample_pools.get()
        values = {column.name: column.value for column in pool.metadata_columns.all()}
        self.assertEqual(values["characteristics[organism]"], "homo sapiens")
        self.assertEqual(values["characteristics[age]"], "pooled")
        self.assertEqual(values["characteristics[biological replicate]"], "pooled")
        self.assertEqual(values["characteristics[pooled sample]"], "SN=sample_1;SN=sample_2")
        self.assertEqual(values["source name"], "pooled_ref")
        self.assertEqual(values["comment[data file]"], "file01.raw")
        self.assertEqual(values["comment[label]"], "")

    def test_a_pool_run_on_its_own_is_one_row_and_its_pooled_only_members_have_none(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        created = client.post(
            "/api/v1/sample-pools/",
            {
                "metadata_table": self.table.id,
                "pool_name": "mixed",
                "pooled_only_samples": [1, 2],
                "is_reference": False,
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        pool = self.table.sample_pools.get()
        for column in pool.metadata_columns.filter(name__in=["comment[data file]", "comment[label]"]):
            column.value = {"comment[data file]": "file02.raw", "comment[label]": "TMT131C"}[column.name]
            column.save()
        lines = export_sdrf_data(self.table, self.owner, include_pools=True)["sdrf_content"].strip().split("\n")
        header = lines[0].split("\t")
        rows = [dict(zip(header, line.split("\t"))) for line in lines[1:]]
        self.assertEqual([row["source name"] for row in rows], ["mixed"])
        self.assertEqual(rows[0]["characteristics[pooled sample]"], "SN=sample_1;SN=sample_2")
        self.assertEqual(rows[0]["comment[data file]"], "file02.raw")
        self.assertEqual(rows[0]["characteristics[age]"], "pooled")

    def test_the_download_endpoint_writes_the_same_pool_row(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        created = client.post(
            "/api/v1/sample-pools/",
            {"metadata_table": self.table.id, "pool_name": "pooled_ref", "pooled_and_independent_samples": [1, 2]},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        response = client.post(
            "/api/v1/metadata-management/export_sdrf_file/",
            {
                "metadata_table_id": self.table.id,
                "metadata_column_ids": list(self.table.columns.values_list("id", flat=True)),
                "sample_number": self.table.sample_count,
                "include_pools": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        lines = response.content.decode().strip().split("\n")
        header = lines[0].split("\t")
        rows = [dict(zip(header, line.split("\t"))) for line in lines[1:]]
        self.assertEqual([row["source name"] for row in rows], ["sample_1", "sample_2", "pooled_ref"])
        self.assertEqual(rows[2]["characteristics[pooled sample]"], "SN=sample_1;SN=sample_2")
        self.assertEqual(rows[2]["characteristics[age]"], "pooled")


class PoolColumnAccessTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="pw")
        self.outsider = User.objects.create_user("outsider", password="pw")
        self.table = MetadataTable.objects.create(name="TMT study", owner=self.owner, sample_count=1)
        import_sdrf_data_bulk(
            sdrf(
                ["sample_1", "homo sapiens", "45Y", "1", "not pooled", "run 1", "TMT126", "file01.raw"],
                ["sample_2", "homo sapiens", "52Y", "2", "not pooled", "run 1", "TMT127N", "file01.raw"],
            ),
            self.table,
            self.owner,
            replace_existing=True,
            override_sample_count=True,
        )
        client = APIClient()
        client.force_authenticate(self.owner)
        client.post(
            "/api/v1/sample-pools/",
            {"metadata_table": self.table.id, "pool_name": "pooled_ref", "pooled_and_independent_samples": [1, 2]},
            format="json",
        )
        self.label = self.table.sample_pools.get().metadata_columns.get(name="comment[label]")

    def edit_label(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client.patch(f"/api/v1/metadata-columns/{self.label.id}/", {"value": "TMT131C"}, format="json")

    def test_the_tables_owner_can_change_a_pools_value(self):
        self.assertEqual(self.edit_label(self.owner).status_code, 200)
        self.label.refresh_from_db()
        self.assertEqual(self.label.value, "TMT131C")

    def test_someone_who_cannot_edit_the_table_cannot_change_or_see_its_pools_values(self):
        self.assertIn(self.edit_label(self.outsider).status_code, (403, 404))
        self.label.refresh_from_db()
        self.assertEqual(self.label.value, "")
        client = APIClient()
        client.force_authenticate(self.outsider)
        self.assertIn(client.get(f"/api/v1/metadata-columns/{self.label.id}/").status_code, (403, 404))
