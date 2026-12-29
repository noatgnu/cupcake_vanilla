from django.contrib.auth.models import User
from django.test import TestCase

from ccc.models import LabGroup
from ccv.models import MetadataColumn, MetadataColumnTemplate, MetadataTable, MetadataTableTemplate
from ccv.tasks.export_utils import export_excel_template_data
from ccv.tasks.import_utils import import_excel_data


class ExcelImportNewColumnFromTemplateTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="xlsxtemplate", password="testpass")
        self.lab_group = LabGroup.objects.create(name="Template Lab", creator=self.user)
        self.lab_group.members.add(self.user)
        self.organism_template = MetadataColumnTemplate.objects.create(
            name="Organism",
            column_name="characteristics[organism]",
            column_type="characteristics",
            ontology_type="species",
            owner=self.user,
        )
        self.label_template = MetadataColumnTemplate.objects.create(
            name="Label",
            column_name="comment[label]",
            column_type="comment",
            ontology_type="ms_unique_vocabularies",
            enable_typeahead=False,
            owner=self.user,
        )
        table_template = MetadataTableTemplate.objects.create(name="HEp-3 TMT", owner=self.user)
        for position, column_template in enumerate([self.organism_template, self.label_template]):
            table_template.user_columns.add(
                MetadataColumn.objects.create(
                    name=column_template.column_name,
                    type=column_template.column_type,
                    column_position=position,
                    template=column_template,
                    ontology_type=column_template.ontology_type,
                    enable_typeahead=column_template.enable_typeahead,
                    mandatory=column_template is self.label_template,
                )
            )
        self.table = self._table("Target", with_label=False)
        self.source = self._table("Source", with_label=True)

    def _table(self, name, with_label):
        table = MetadataTable.objects.create(name=name, owner=self.user, lab_group=self.lab_group, sample_count=2)
        MetadataColumn.objects.create(
            metadata_table=table,
            name="characteristics[organism]",
            type="characteristics",
            column_position=0,
            value="homo sapiens",
            template=self.organism_template,
        )
        if with_label:
            MetadataColumn.objects.create(
                metadata_table=table, name="comment[label]", type="comment", column_position=1, value="TMT126"
            )
        return table

    def test_new_column_takes_its_settings_from_the_table_template(self):
        export_result = export_excel_template_data(self.source, self.user)
        self.assertTrue(export_result.get("success"), export_result.get("error"))

        import_result = import_excel_data(
            file_data=export_result["file_data"],
            metadata_table=self.table,
            user=self.user,
            validate_ontologies=False,
        )

        self.assertTrue(import_result.get("success"), import_result.get("error"))
        label = self.table.columns.get(name="comment[label]")
        self.assertEqual(label.template, self.label_template)
        self.assertEqual(label.ontology_type, "ms_unique_vocabularies")
        self.assertFalse(label.enable_typeahead)
        self.assertTrue(label.mandatory)
        self.assertEqual(label.value, "TMT126")
