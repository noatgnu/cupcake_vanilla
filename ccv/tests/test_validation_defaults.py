"""Validating a table without choosing schemas checks it against the MS proteomics schema."""

from django.contrib.auth.models import User
from django.test import TestCase

from ccv.models import MetadataTable
from ccv.tasks.import_utils import import_sdrf_data_bulk
from ccv.tasks.validation_utils import validate_metadata_table
from ccv.tests.test_pool_sdrf_roundtrip import sdrf


class ValidationDefaultTests(TestCase):
    def test_a_table_is_checked_against_ms_proteomics_when_no_schema_is_chosen(self):
        owner = User.objects.create_user("owner", password="pw")
        table = MetadataTable.objects.create(name="TMT study", owner=owner, sample_count=1)
        import_sdrf_data_bulk(
            sdrf(["sample_1", "homo sapiens", "45Y", "1", "not pooled", "run 1", "TMT126", "file01.raw"]),
            table,
            owner,
            replace_existing=True,
            override_sample_count=True,
        )
        results = validate_metadata_table(table, owner, {"schema_names": [], "skip_ontology": True})
        self.assertEqual([result["schema_name"] for result in results["schema_results"]], ["ms-proteomics"])
        self.assertFalse(any("not found" in error for error in results["errors"]), results["errors"])
        self.assertTrue(results["validation_timestamp"])
