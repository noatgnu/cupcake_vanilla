"""
Test cases for combining metadata tables column-wise and row-wise.
"""

from django.contrib.auth import get_user_model

from rest_framework import status
from rest_framework.test import APITestCase

from ccv.models import MetadataColumn, MetadataTable, SamplePool

User = get_user_model()


class CombineTablesTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="combiner", password="combine-pass-1")
        self.client.force_authenticate(user=self.user)

    def make_table(self, name, sample_count, columns):
        table = MetadataTable.objects.create(name=name, sample_count=sample_count, owner=self.user)
        for position, (column_name, column_type, value, modifiers) in enumerate(columns):
            MetadataColumn.objects.create(
                metadata_table=table,
                name=column_name,
                type=column_type,
                value=value,
                modifiers=modifiers,
                column_position=position,
            )
        return table

    def combined_values(self, response):
        table = MetadataTable.objects.get(id=response.data["combined_table"]["id"])
        return table, [
            (column.name, MetadataTable._combine_sample_values(column, table.sample_count))
            for column in table.columns.order_by("column_position", "id")
        ]

    def post(self, endpoint, tables, **extra):
        return self.client.post(
            f"/api/v1/metadata-tables/{endpoint}/",
            {
                "source_table_ids": [table.id for table in tables],
                "target_name": "Combined",
                "apply_schema_reordering": False,
                **extra,
            },
            format="json",
        )

    def test_columnwise_places_columns_side_by_side_and_keeps_shared_columns_once(self):
        first = self.make_table(
            "A",
            2,
            [
                ("source name", "source_name", "HEp-3 D0", [{"samples": "2", "value": "HEp-3 D7"}]),
                ("characteristics[organism]", "characteristics", "homo sapiens", []),
            ],
        )
        second = self.make_table(
            "B",
            2,
            [
                ("source name", "source_name", "HEp-3 D0", [{"samples": "2", "value": "HEp-3 D7"}]),
                ("comment[data file]", "comment", "run.raw", [{"samples": "2", "value": "run2.raw"}]),
            ],
        )

        response = self.post("combine_columnwise", [first, second])

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        table, columns = self.combined_values(response)
        self.assertEqual(table.sample_count, 2)
        self.assertEqual(
            columns,
            [
                ("source name", ["HEp-3 D0", "HEp-3 D7"]),
                ("characteristics[organism]", ["homo sapiens", "homo sapiens"]),
                ("comment[data file]", ["run.raw", "run2.raw"]),
            ],
        )

    def test_columnwise_leaves_samples_past_a_smaller_table_empty(self):
        first = self.make_table("A", 1, [("characteristics[organism]", "characteristics", "homo sapiens", [])])
        second = self.make_table("B", 3, [("comment[data file]", "comment", "run.raw", [])])

        response = self.post("combine_columnwise", [first, second])

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        table, columns = self.combined_values(response)
        self.assertEqual(table.sample_count, 3)
        self.assertEqual(
            columns,
            [
                ("characteristics[organism]", ["homo sapiens", "", ""]),
                ("comment[data file]", ["run.raw", "run.raw", "run.raw"]),
            ],
        )

    def test_columnwise_copies_column_settings(self):
        first = self.make_table("A", 1, [("characteristics[organism]", "characteristics", "homo sapiens", [])])
        first.columns.update(mandatory=True, staff_only=True, ontology_type="species")

        response = self.post("combine_columnwise", [first])

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        table, _ = self.combined_values(response)
        column = table.columns.get()
        self.assertTrue(column.mandatory)
        self.assertTrue(column.staff_only)
        self.assertEqual(column.ontology_type, "species")

    def test_rowwise_union_carries_each_tables_values_to_its_own_samples(self):
        first = self.make_table(
            "A",
            2,
            [
                ("source name", "source_name", "HEp-3 D0", [{"samples": "2", "value": "HEp-3 D7"}]),
                ("characteristics[organism]", "characteristics", "homo sapiens", []),
            ],
        )
        second = self.make_table(
            "B",
            3,
            [
                ("source name", "source_name", "mouse 1", [{"samples": "2-3", "value": "mouse 2"}]),
                ("characteristics[organism]", "characteristics", "mus musculus", []),
                ("comment[data file]", "comment", "mouse.raw", []),
            ],
        )

        response = self.post("combine_rowwise", [first, second], merge_strategy="union")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        table, columns = self.combined_values(response)
        self.assertEqual(table.sample_count, 5)
        self.assertEqual(
            columns,
            [
                ("source name", ["HEp-3 D0", "HEp-3 D7", "mouse 1", "mouse 2", "mouse 2"]),
                (
                    "characteristics[organism]",
                    ["homo sapiens", "homo sapiens", "mus musculus", "mus musculus", "mus musculus"],
                ),
                ("comment[data file]", ["", "", "mouse.raw", "mouse.raw", "mouse.raw"]),
            ],
        )

    def test_rowwise_intersection_keeps_only_shared_columns(self):
        first = self.make_table("A", 1, [("characteristics[organism]", "characteristics", "homo sapiens", [])])
        second = self.make_table(
            "B",
            1,
            [
                ("characteristics[organism]", "characteristics", "mus musculus", []),
                ("comment[data file]", "comment", "mouse.raw", []),
            ],
        )

        response = self.post("combine_rowwise", [first, second], merge_strategy="intersection")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        _, columns = self.combined_values(response)
        self.assertEqual(columns, [("characteristics[organism]", ["homo sapiens", "mus musculus"])])

    def test_rowwise_matches_repeated_headers_by_order(self):
        first = self.make_table(
            "A",
            1,
            [
                ("comment[modification parameters]", "comment", "NT=Oxidation", []),
                ("comment[modification parameters]", "comment", "NT=Carbamidomethyl", []),
            ],
        )
        second = self.make_table(
            "B",
            1,
            [
                ("comment[modification parameters]", "comment", "NT=Acetyl", []),
                ("comment[modification parameters]", "comment", "NT=Carbamidomethyl", []),
            ],
        )

        response = self.post("combine_rowwise", [first, second])

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        _, columns = self.combined_values(response)
        self.assertEqual(
            columns,
            [
                ("comment[modification parameters]", ["NT=Oxidation", "NT=Acetyl"]),
                ("comment[modification parameters]", ["NT=Carbamidomethyl", "NT=Carbamidomethyl"]),
            ],
        )

    def test_rowwise_shifts_sample_pools(self):
        first = self.make_table("A", 2, [("source name", "source_name", "a", [])])
        second = self.make_table("B", 2, [("source name", "source_name", "b", [])])
        SamplePool.objects.create(metadata_table=second, pool_name="pool", pooled_only_samples=[1, 2])

        response = self.post("combine_rowwise", [first, second])

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        table, _ = self.combined_values(response)
        pool = table.sample_pools.get()
        self.assertEqual(pool.pool_name, "T2_pool")
        self.assertEqual(pool.pooled_only_samples, [3, 4])

    def test_rowwise_intersection_without_common_columns_is_a_bad_request(self):
        first = self.make_table("A", 1, [("characteristics[organism]", "characteristics", "homo sapiens", [])])
        second = self.make_table("B", 1, [("comment[data file]", "comment", "mouse.raw", [])])

        response = self.post("combine_rowwise", [first, second], merge_strategy="intersection")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(MetadataTable.objects.filter(name="Combined").exists())

    def test_cannot_combine_a_table_you_cannot_view(self):
        stranger = User.objects.create_user(username="stranger", password="stranger-pass-1")
        hidden = MetadataTable.objects.create(name="Hidden", sample_count=1, owner=stranger)
        mine = self.make_table("A", 1, [("source name", "source_name", "a", [])])

        response = self.post("combine_columnwise", [mine, hidden])

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
