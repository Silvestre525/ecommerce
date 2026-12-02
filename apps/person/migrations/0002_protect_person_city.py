import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("person", "0001_initial")]

    operations = [
        migrations.AlterField(
            model_name="person",
            name="city",
            field=models.ForeignKey(
                default=1,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="persons",
                to="geo.city",
            ),
        ),
    ]
