from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("category", "0003_alter_category_creation_date")]

    operations = [
        migrations.AddField(
            model_name="category", name="is_active", field=models.BooleanField(default=True),
        ),
    ]
