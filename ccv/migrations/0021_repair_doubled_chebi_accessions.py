from django.db import migrations

DOUBLED = "AC=chebi:CHEBI:"
FIXED = "AC=CHEBI:"


def _repair(text):
    if isinstance(text, str) and DOUBLED in text:
        return text.replace(DOUBLED, FIXED)
    return text


def _repair_doubled_chebi_accessions(apps, schema_editor):
    MetadataColumn = apps.get_model("ccv", "MetadataColumn")
    for column in MetadataColumn.objects.filter(value__contains=DOUBLED).iterator():
        column.value = _repair(column.value)
        column.save(update_fields=["value"])
    for column in MetadataColumn.objects.filter(modifiers__icontains=DOUBLED).iterator():
        modifiers = column.modifiers or []
        column.modifiers = [
            {**modifier, "value": _repair(modifier.get("value"))} if isinstance(modifier, dict) else modifier
            for modifier in modifiers
        ]
        column.save(update_fields=["modifiers"])
    FavouriteMetadataOption = apps.get_model("ccv", "FavouriteMetadataOption")
    for option in FavouriteMetadataOption.objects.filter(value__contains=DOUBLED).iterator():
        option.value = _repair(option.value)
        option.save(update_fields=["value"])
    for option in FavouriteMetadataOption.objects.filter(display_value__contains=DOUBLED).iterator():
        option.display_value = _repair(option.display_value)
        option.save(update_fields=["display_value"])
    MetadataColumnTemplate = apps.get_model("ccv", "MetadataColumnTemplate")
    for template in MetadataColumnTemplate.objects.filter(default_value__contains=DOUBLED).iterator():
        template.default_value = _repair(template.default_value)
        template.save(update_fields=["default_value"])


class Migration(migrations.Migration):
    dependencies = [
        ("ccv", "0020_vocabulary_filter_presets"),
    ]

    operations = [
        migrations.RunPython(_repair_doubled_chebi_accessions, migrations.RunPython.noop),
    ]
