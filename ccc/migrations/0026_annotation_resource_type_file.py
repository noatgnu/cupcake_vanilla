from django.db import migrations


def fill_resource_type(apps, schema_editor):
    """Mark annotations saved without a resource type as file resources."""
    apps.get_model("ccc", "Annotation").objects.filter(resource_type="").update(resource_type="file")


class Migration(migrations.Migration):
    dependencies = [("ccc", "0025_plugin_connection_verified_at")]

    operations = [migrations.RunPython(fill_resource_type, migrations.RunPython.noop)]
