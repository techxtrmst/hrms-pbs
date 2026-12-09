from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("employees", "0049_employee_week_off_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="payslip",
            name="reimbursement",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
    ]
