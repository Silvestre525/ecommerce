from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("geo", "0002_populate_geo_data")]

    operations = [
        migrations.AlterField(
            model_name="province", name="country",
            field=models.ForeignKey(db_column="province_country", on_delete=django.db.models.deletion.PROTECT, related_name="provinces", to="geo.country"),
        ),
        migrations.AlterField(
            model_name="city", name="province",
            field=models.ForeignKey(db_column="city_province", on_delete=django.db.models.deletion.PROTECT, related_name="cities", to="geo.province"),
        ),
    ]
