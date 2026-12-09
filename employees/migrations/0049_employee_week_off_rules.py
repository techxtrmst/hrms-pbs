from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("employees", "0048_add_rejoining_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="employee",
            name="week_off_rules",
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text="Optional per-weekday week-of-month rules, e.g. {'5': [2, 4]} for 2nd & 4th Saturday.",
            ),
        ),
    ]
