"""Removing chosen samples from a metadata table: the remaining samples keep their values, in their order."""

from django.contrib.auth.models import User
from django.test import TestCase

from rest_framework.test import APIClient

from ccv.models import MetadataTable, SamplePool
from ccv.tasks.export_utils import export_sdrf_data
from ccv.tasks.import_utils import import_sdrf_data_bulk
from ccv.tests.test_pool_sdrf_roundtrip import sdrf

SAMPLES = [
    ["D-HEp3 #1", "homo sapiens", "61Y", "1", "not pooled", "run 1", "TMT126", "file01.raw"],
    ["D-HEp3 #2", "homo sapiens", "62Y", "2", "not pooled", "run 2", "TMT127N", "file02.raw"],
    ["T-HEp3 #1", "mus musculus", "63Y", "1", "not pooled", "run 3", "TMT127C", "file03.raw"],
    ["T-HEp3 #2", "mus musculus", "64Y", "2", "not pooled", "run 4", "TMT128N", "file04.raw"],
]


class RemoveSamplesTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="pw")
        self.table = MetadataTable.objects.create(name="HEp-3 dormancy", owner=self.owner, sample_count=1)
        import_sdrf_data_bulk(sdrf(*SAMPLES), self.table, self.owner, replace_existing=True, override_sample_count=True)
        self.table.refresh_from_db()
        SamplePool.objects.create(
            metadata_table=self.table,
            pool_name="T-HEp3 pool",
            pooled_only_samples=[],
            pooled_and_independent_samples=[4],
            created_by=self.owner,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def rows(self):
        self.table.refresh_from_db()
        lines = export_sdrf_data(self.table, self.owner, include_pools=False)["sdrf_content"].strip().split("\n")
        header = lines[0].split("\t")
        return [dict(zip(header, line.split("\t"))) for line in lines[1:]]

    def test_removing_a_sample_keeps_the_others_with_their_values_in_order(self):
        response = self.client.post(
            f"/api/v1/metadata-tables/{self.table.id}/remove_samples/", {"sample_indices": [2]}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data, {"old_sample_count": 4, "new_sample_count": 3, "removed": [2]})
        self.table.refresh_from_db()
        self.assertEqual(self.table.sample_count, 3)
        rows = self.rows()
        self.assertEqual([row["source name"] for row in rows], ["D-HEp3 #1", "T-HEp3 #1", "T-HEp3 #2"])
        self.assertEqual([row["characteristics[age]"] for row in rows], ["61Y", "63Y", "64Y"])
        self.assertEqual(
            [row["characteristics[organism]"] for row in rows], ["homo sapiens", "mus musculus", "mus musculus"]
        )
        self.assertEqual(SamplePool.objects.get(metadata_table=self.table).pooled_and_independent_samples, [3])

    def test_removing_several_samples_and_their_pool(self):
        response = self.client.post(
            f"/api/v1/metadata-tables/{self.table.id}/remove_samples/", {"sample_indices": [4, 1]}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row["source name"] for row in self.rows()], ["D-HEp3 #2", "T-HEp3 #1"])
        self.assertFalse(SamplePool.objects.filter(metadata_table=self.table).exists())

    def test_every_sample_cannot_be_removed_and_indices_must_exist(self):
        for indices in ([1, 2, 3, 4], [5], []):
            response = self.client.post(
                f"/api/v1/metadata-tables/{self.table.id}/remove_samples/", {"sample_indices": indices}, format="json"
            )
            self.assertEqual(response.status_code, 400, (indices, response.data))
        self.table.refresh_from_db()
        self.assertEqual(self.table.sample_count, 4)

    def test_people_who_cannot_edit_the_table_cannot_remove_samples(self):
        self.client.force_authenticate(User.objects.create_user("outsider", password="pw"))
        response = self.client.post(
            f"/api/v1/metadata-tables/{self.table.id}/remove_samples/", {"sample_indices": [2]}, format="json"
        )
        self.assertIn(response.status_code, (403, 404))


class BatchChangeSampleIndicesTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="pw")
        self.table = MetadataTable.objects.create(name="HEp-3 dormancy", owner=self.owner, sample_count=1)
        import_sdrf_data_bulk(sdrf(*SAMPLES), self.table, self.owner, replace_existing=True, override_sample_count=True)
        self.table.refresh_from_db()
        SamplePool.objects.create(
            metadata_table=self.table,
            pool_name="T-HEp3 pool",
            pooled_only_samples=[],
            pooled_and_independent_samples=[4],
            created_by=self.owner,
        )

    def names(self):
        self.table.refresh_from_db()
        lines = export_sdrf_data(self.table, self.owner, include_pools=False)["sdrf_content"].strip().split("\n")
        header = lines[0].split("\t")
        return [
            (row["source name"], row["characteristics[age]"])
            for row in (dict(zip(header, line.split("\t"))) for line in lines[1:])
        ]

    def test_swapping_two_samples_moves_their_values_and_pools(self):
        summary = self.table.batch_change_sample_indices({1: 4, 4: 1})
        self.assertTrue(summary["changed"])
        self.assertEqual(
            self.names(), [("T-HEp3 #2", "64Y"), ("D-HEp3 #2", "62Y"), ("T-HEp3 #1", "63Y"), ("D-HEp3 #1", "61Y")]
        )
        self.assertEqual(SamplePool.objects.get(metadata_table=self.table).pooled_and_independent_samples, [1])
        self.assertEqual(summary["pools_updated"], 1)

    def test_rotating_three_samples(self):
        self.table.batch_change_sample_indices({1: 2, 2: 3, 3: 1})
        self.assertEqual([name for name, _ in self.names()], ["T-HEp3 #1", "D-HEp3 #1", "D-HEp3 #2", "T-HEp3 #2"])

    def test_moving_onto_a_sample_that_stays_is_refused_and_changes_nothing(self):
        before = self.names()
        for mapping in ({1: 2}, {1: 5}, {1: 3, 2: 3}):
            with self.assertRaises(ValueError):
                self.table.batch_change_sample_indices(mapping)
        self.assertEqual(self.names(), before)
