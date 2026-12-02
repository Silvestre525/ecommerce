from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("suppliers", "0001_initial"),
        ("geo", "0003_protect_geo_references"),
    ]

    operations = [
        migrations.AddField(
            model_name="suppliers", name="is_active", field=models.BooleanField(default=True),
        ),
        migrations.AlterField(
            model_name="suppliers", name="city",
            field=models.ForeignKey(default=1, on_delete=django.db.models.deletion.PROTECT, related_name="suppliers", to="geo.city"),
        ),
    ]
