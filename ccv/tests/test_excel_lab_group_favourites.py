"""
The favourites an Excel export offers in its dropdowns: lab group ones only from groups the user may use, each value once
at its most personal level, and every choice listed on a hidden options sheet, however many there are.
"""

import io

from django.contrib.auth.models import User
from django.test import TestCase

from openpyxl import load_workbook

from ccc.models import LabGroup
from ccm.models import InstrumentJob
from ccv.models import FavouriteMetadataOption, MetadataTable
from ccv.tasks.export_utils import export_excel_template_data
from ccv.tasks.import_utils import import_sdrf_data_bulk
from ccv.tests.test_pool_sdrf_roundtrip import sdrf


class LabGroupFavouritesInExportsTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="pw")
        other = User.objects.create_user("other", password="pw")
        self.mine = LabGroup.objects.create(name="Proteomics core", creator=self.owner)
        self.mine.members.add(self.owner)
        self.theirs = LabGroup.objects.create(name="Imaging core", creator=other)
        self.theirs.members.add(other)
        for group, display, value in [(self.mine, "mouse", "mus musculus"), (self.theirs, "rat", "rattus norvegicus")]:
            FavouriteMetadataOption.objects.create(
                name="organism", type="characteristics[organism]", value=value, display_value=display, lab_group=group
            )
        self.table = MetadataTable.objects.create(name="TMT study", owner=self.owner, sample_count=1)
        import_sdrf_data_bulk(
            sdrf(["sample_1", "homo sapiens", "45Y", "1", "not pooled", "run 1", "TMT126", "file01.raw"]),
            self.table,
            self.owner,
            replace_existing=True,
            override_sample_count=True,
        )

    def workbook(self, lab_group_ids):
        result = export_excel_template_data(self.table, self.owner, lab_group_ids=lab_group_ids)
        return load_workbook(io.BytesIO(result["file_data"]))

    def organism_choices(self, lab_group_ids):
        """The organism column's dropdown choices, read from the range its validation refers to."""
        workbook = self.workbook(lab_group_ids)
        main = workbook["main"]
        letter = next(cell.column_letter for cell in main[1] if cell.value == "characteristics[organism]")
        for validation in main.data_validations.dataValidation:
            if any(str(cell_range).startswith(f"{letter}2") for cell_range in validation.sqref.ranges):
                sheet, cells = validation.formula1.split("!")
                return [row[0].value for row in workbook[sheet][cells.replace("$", "")]]
        return []

    def test_all_groups_means_the_groups_the_user_is_part_of(self):
        choices = " ".join(map(str, self.organism_choices([])))
        self.assertIn("mouse[**]", choices)
        self.assertNotIn("rat", choices)

    def test_a_selected_group_the_user_is_not_part_of_is_left_out(self):
        choices = " ".join(map(str, self.organism_choices([self.mine.id, self.theirs.id])))
        self.assertIn("mouse[**]", choices)
        self.assertNotIn("rat", choices)
        self.assertNotIn("rat", " ".join(map(str, self.organism_choices([self.theirs.id]))))

    def test_a_job_submitter_is_offered_the_favourites_of_the_group_processing_the_job(self):
        InstrumentJob.objects.create(user=self.owner, job_name="HEp-3 dormancy", lab_group=self.theirs)
        self.assertIn(f"[{self.rat().id}] rat[**]", self.organism_choices([self.theirs.id]))

    def rat(self):
        return FavouriteMetadataOption.objects.get(display_value="rat")

    def test_a_value_is_offered_once_at_its_most_personal_level(self):
        FavouriteMetadataOption.objects.create(
            name="organism",
            type="characteristics[organism]",
            value="mus musculus",
            display_value="house mouse",
            user=self.owner,
        )
        FavouriteMetadataOption.objects.create(
            name="organism",
            type="characteristics[organism]",
            value="mus musculus",
            display_value="mouse",
            is_global=True,
        )
        choices = self.organism_choices([])
        self.assertEqual(
            [choice for choice in choices if "mouse" in str(choice)],
            [next(choice for choice in choices if choice.endswith("house mouse[*]"))],
        )

    def test_long_lists_and_values_with_commas_are_offered_whole(self):
        for index in range(30):
            FavouriteMetadataOption.objects.create(
                name="organism",
                type="characteristics[organism]",
                value=f"strain {index}",
                display_value=f"mus musculus, strain {index:02d}",
                user=self.owner,
            )
        choices = self.organism_choices(None)
        self.assertGreater(len(",".join(str(choice) for choice in choices)), 255)
        self.assertEqual(len([choice for choice in choices if "strain" in str(choice)]), 30)
        self.assertTrue(any(str(choice).endswith("mus musculus, strain 07[*]") for choice in choices))

    def test_the_choices_sheet_is_hidden_and_the_import_sheets_are_unchanged(self):
        workbook = self.workbook([])
        self.assertEqual(workbook["options"].sheet_state, "veryHidden")
        self.assertEqual(workbook["main"].sheet_state, "visible")
        self.assertIn("id_metadata_column_map", workbook.sheetnames)
