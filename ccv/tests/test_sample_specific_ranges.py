from django.test import SimpleTestCase
from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccv.models import MetadataColumn
from ccv.utils import sample_modifier_values
from ccv.viewsets import MetadataColumnViewSet
from tests.factories import MetadataTableFactory, UserFactory


def _column_with(modifiers):
    return MetadataColumn(name="characteristics[organism part]", value="D", modifiers=modifiers)


class SampleSpecificRangeTests(SimpleTestCase):
    def test_one_sample_inside_a_range_is_split_out(self):
        column = _column_with([{"samples": "1-5", "value": "A"}])
        column.update_column_value_smart("X", [3], "sample_specific")
        self.assertEqual(sample_modifier_values(column.modifiers), {1: "A", 2: "A", 3: "X", 4: "A", 5: "A"})

    def test_several_samples_across_ranges_leave_the_rest_unchanged(self):
        column = _column_with([{"samples": "1-3", "value": "A"}, {"samples": "4-6", "value": "B"}])
        column.update_column_value_smart("X", [3, 4], "sample_specific")
        self.assertEqual(sample_modifier_values(column.modifiers), {1: "A", 2: "A", 3: "X", 4: "X", 5: "B", 6: "B"})

    def test_a_sample_never_ends_up_in_two_modifiers(self):
        column = _column_with([{"samples": "1-2", "value": "A"}, {"samples": "3-4", "value": "B"}])
        column.update_column_value_smart("A", [3], "sample_specific")
        seen = []
        for modifier in column.modifiers:
            seen.extend(column._modifier_sample_indices(modifier["samples"]))
        self.assertEqual(sorted(seen), [1, 2, 3, 4])
        self.assertEqual(column.modifiers, [{"samples": "1-3", "value": "A"}, {"samples": "4", "value": "B"}])

    def test_emptied_modifiers_are_dropped(self):
        column = _column_with([{"samples": "2", "value": "A"}, {"samples": "5", "value": "B"}])
        column.update_column_value_smart("X", [2], "sample_specific")
        self.assertEqual(column.modifiers, [{"samples": "5", "value": "B"}, {"samples": "2", "value": "X"}])

    def test_new_samples_outside_any_range_get_their_own_modifier(self):
        column = _column_with([{"samples": "1-2", "value": "A"}])
        column.update_column_value_smart("X", [5, 6], "sample_specific")
        self.assertEqual(column.modifiers, [{"samples": "1-2", "value": "A"}, {"samples": "5-6", "value": "X"}])

    def test_list_style_samples_are_understood(self):
        column = _column_with([{"samples": [1, 2, 3], "value": "A"}])
        column.update_column_value_smart("X", [2], "sample_specific")
        self.assertEqual(sample_modifier_values(column.modifiers), {1: "A", 2: "X", 3: "A"})

    def test_reported_old_modifiers_are_not_altered(self):
        column = _column_with([{"samples": "1-5", "value": "A"}])
        changes = column.update_column_value_smart("A", [6], "sample_specific")
        self.assertEqual(changes["old_modifiers"], [{"samples": "1-5", "value": "A"}])
        self.assertEqual(changes["new_modifiers"], [{"samples": "1-6", "value": "A"}])


class SampleSpecificRangeEndpointTests(APITestCase):
    def setUp(self):
        self.user = UserFactory.create_user()
        self.table = MetadataTableFactory.create_basic_table(user=self.user, sample_count=6)
        self.column = MetadataColumn.objects.create(
            metadata_table=self.table,
            name="characteristics[organism part]",
            type="characteristics",
            value="D",
            modifiers=[{"samples": "1-5", "value": "A"}],
            column_position=1,
        )
        self.client.force_authenticate(user=self.user)

    def stored_values(self):
        self.column.refresh_from_db()
        return sample_modifier_values(self.column.modifiers)

    def test_update_column_value_changes_only_the_requested_sample(self):
        response = self.client.post(
            reverse("ccv:metadatacolumn-update-column-value", args=[self.column.id]),
            {"value": "X", "sample_indices": [3], "value_type": "sample_specific"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.stored_values(), {1: "A", 2: "A", 3: "X", 4: "A", 5: "A"})
        self.assertEqual(
            sample_modifier_values(response.json()["column"]["modifiers"]),
            {1: "A", 2: "A", 3: "X", 4: "A", 5: "A"},
        )

    def test_bulk_update_with_different_values_keeps_each_one(self):
        response = self.client.post(
            reverse("ccv:metadatacolumn-bulk-update-sample-values", args=[self.column.id]),
            {"updates": [{"sample_index": 3, "value": "X"}, {"sample_index": 4, "value": "Y"}]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.stored_values(), {1: "A", 2: "A", 3: "X", 4: "Y", 5: "A"})


class ReplaceValueInModifiersTests(SimpleTestCase):
    def replace(self, modifiers, old_value, new_value):
        column = _column_with(modifiers)
        stats = MetadataColumnViewSet()._replace_value_in_modifiers(column, old_value, new_value)
        return column, stats

    def test_merges_into_a_later_modifier_after_earlier_ones_are_removed(self):
        column, stats = self.replace(
            [{"samples": "1", "value": "A"}, {"samples": "2", "value": "C"}, {"samples": "3", "value": "B"}], "A", "B"
        )
        self.assertEqual(sample_modifier_values(column.modifiers), {1: "B", 2: "C", 3: "B"})
        self.assertEqual(stats["modifiers_merged"], 1)

    def test_other_values_are_never_moved(self):
        column, _ = self.replace(
            [{"samples": "1", "value": "A"}, {"samples": "2", "value": "B"}, {"samples": "3", "value": "X"}], "A", "B"
        )
        self.assertEqual(sample_modifier_values(column.modifiers), {1: "B", 2: "B", 3: "X"})

    def test_replacing_with_the_default_reverts_those_samples(self):
        column, stats = self.replace([{"samples": "1-2", "value": "A"}, {"samples": "3", "value": "B"}], "A", "D")
        self.assertEqual(column.modifiers, [{"samples": "3", "value": "B"}])
        self.assertEqual(stats["samples_reverted_to_default"], 2)


class ReplaceValueEndpointTests(APITestCase):
    def setUp(self):
        self.user = UserFactory.create_user()
        self.table = MetadataTableFactory.create_basic_table(user=self.user, sample_count=6)
        self.column = MetadataColumn.objects.create(
            metadata_table=self.table,
            name="characteristics[organism part]",
            type="characteristics",
            value="D",
            modifiers=[{"samples": "1", "value": "A"}, {"samples": "2", "value": "C"}, {"samples": "3", "value": "B"}],
            column_position=1,
        )
        self.client.force_authenticate(user=self.user)

    def stored_values(self):
        self.column.refresh_from_db()
        return sample_modifier_values(self.column.modifiers)

    def test_replace_value_merges_into_a_later_modifier(self):
        response = self.client.post(
            reverse("ccv:metadatacolumn-replace-value", args=[self.column.id]),
            {"old_value": "A", "new_value": "B"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.stored_values(), {1: "B", 2: "C", 3: "B"})

    def test_replace_value_with_a_new_value_is_saved(self):
        response = self.client.post(
            reverse("ccv:metadatacolumn-replace-value", args=[self.column.id]),
            {"old_value": "C", "new_value": "Z"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()["modifiers_merged"], 1)
        self.assertEqual(self.stored_values(), {1: "A", 2: "Z", 3: "B"})

    def test_table_replace_with_a_new_value_is_saved(self):
        response = self.client.post(
            reverse("ccv:metadatatable-replace-column-value", args=[self.table.id]),
            {"old_value": "C", "new_value": "Z", "column_id": self.column.id},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.stored_values(), {1: "A", 2: "Z", 3: "B"})
