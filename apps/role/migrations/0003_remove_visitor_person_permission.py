from django.db import migrations


def remove_person_permission(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    alias = schema_editor.connection.alias
    permission_ids = Permission.objects.using(alias).filter(
        content_type__app_label="person", codename="view_person"
    ).values_list("pk", flat=True)
    for group in Group.objects.using(alias).filter(name="Visitante"):
        group.permissions.remove(*permission_ids)


class Migration(migrations.Migration):
    dependencies = [
        ("role", "0002_auto_20250925_2156"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [migrations.RunPython(remove_person_permission, migrations.RunPython.noop)]
