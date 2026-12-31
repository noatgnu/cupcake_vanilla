import importlib

from django.apps import apps
from django.test import TestCase

from ccv.models import FavouriteMetadataOption, MetadataColumn
from tests.factories import MetadataTableFactory, UserFactory

repair = importlib.import_module("ccv.migrations.0021_repair_doubled_chebi_accessions")


class RepairDoubledChebiAccessionsTests(TestCase):
    def test_doubled_prefix_is_removed_from_values_modifiers_and_favourites(self):
        user = UserFactory.create_user()
        table = MetadataTableFactory.create_basic_table(user=user, sample_count=4)
        column = MetadataColumn.objects.create(
            metadata_table=table,
            name="characteristics[compound]",
            type="characteristics",
            value="NT=water;AC=chebi:CHEBI:15377",
            modifiers=[
                {"samples": "1-2", "value": "NT=ethanol;AC=chebi:CHEBI:16236"},
                {"samples": "3", "value": "NT=urea;AC=CHEBI:16199"},
            ],
            column_position=1,
        )
        untouched = MetadataColumn.objects.create(
            metadata_table=table,
            name="characteristics[organism]",
            type="characteristics",
            value="homo sapiens",
            modifiers=[{"samples": "4", "value": "mus musculus"}],
            column_position=2,
        )
        favourite = FavouriteMetadataOption.objects.create(
            user=user,
            name="characteristics[compound]",
            type="characteristics",
            value="NT=water;AC=chebi:CHEBI:15377",
            display_value="NT=water;AC=chebi:CHEBI:15377",
        )

        repair._repair_doubled_chebi_accessions(apps, None)

        column.refresh_from_db()
        untouched.refresh_from_db()
        favourite.refresh_from_db()
        self.assertEqual(column.value, "NT=water;AC=CHEBI:15377")
        self.assertEqual(
            column.modifiers,
            [
                {"samples": "1-2", "value": "NT=ethanol;AC=CHEBI:16236"},
                {"samples": "3", "value": "NT=urea;AC=CHEBI:16199"},
            ],
        )
        self.assertEqual(untouched.value, "homo sapiens")
        self.assertEqual(untouched.modifiers, [{"samples": "4", "value": "mus musculus"}])
        self.assertEqual(favourite.value, "NT=water;AC=CHEBI:15377")
        self.assertEqual(favourite.display_value, "NT=water;AC=CHEBI:15377")
