from django.db import migrations


def remove_supplier_permission(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    alias = schema_editor.connection.alias
    permission_ids = Permission.objects.using(alias).filter(
        content_type__app_label="suppliers", codename="view_suppliers"
    ).values_list("pk", flat=True)
    for group in Group.objects.using(alias).filter(name="Visitante"):
        group.permissions.remove(*permission_ids)


class Migration(migrations.Migration):
    dependencies = [("role", "0003_remove_visitor_person_permission")]

    operations = [migrations.RunPython(remove_supplier_permission, migrations.RunPython.noop)]
