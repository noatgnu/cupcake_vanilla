"""Tests for loading Unimod modifications from the Unimod OBO file."""

from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase

from ccv.models import Unimod

UNIMOD_OBO = """format-version: 1.2
date: 06:10:2026 11:26

[Term]
id: UNIMOD:0
name: unimod root node

[Term]
id: UNIMOD:1
name: Acetyl
def: "Acetylation." []
xref: delta_mono_mass "42.010565"
xref: spec_1_site "K"
is_a: UNIMOD:0 ! unimod root node

[Term]
id: UNIMOD:35
name: Oxidation
def: "Oxidation or Hydroxylation." []
xref: delta_mono_mass "15.994915"
is_a: UNIMOD:0 ! unimod root node
"""


def unimod_response():
    """Return a fake download of the Unimod OBO file."""
    response = MagicMock()
    response.text = UNIMOD_OBO
    response.content = UNIMOD_OBO.encode()
    return response


@patch("ccv.management.commands.load_ms_mod.download", side_effect=lambda url: unimod_response())
class LoadMsModTests(TestCase):
    def run_command(self):
        out = StringIO()
        call_command("load_ms_mod", stdout=out)
        return out.getvalue()

    def test_terms_are_created(self, download):
        output = self.run_command()

        self.assertEqual(Unimod.objects.count(), 2)
        acetyl = Unimod.objects.get(accession="UNIMOD:1")
        self.assertEqual(acetyl.name, "Acetyl")
        self.assertIn({"id": "delta_mono_mass", "description": "42.010565"}, acetyl.additional_data)
        self.assertIn("2 created, 0 updated", output)

    def test_loading_again_updates_existing_terms(self, download):
        Unimod.objects.create(accession="UNIMOD:35", name="Old name")

        output = self.run_command()

        self.assertEqual(Unimod.objects.count(), 2)
        self.assertEqual(Unimod.objects.get(accession="UNIMOD:35").name, "Oxidation")
        self.assertIn("1 created, 1 updated", output)
        self.assertNotIn("Warning", output)
