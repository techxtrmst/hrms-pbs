import re

from django.db import migrations


def update_airdhaka_badge_ids(apps, schema_editor):
    Employee = apps.get_model("employees", "Employee")
    for emp in Employee.objects.filter(badge_id__startswith="AIRDHA"):
        m = re.match(r"^AIRDHA(\d+)$", emp.badge_id or "")
        if m:
            new_id = f"AIRDHAKA{m.group(1)}"
            if not Employee.objects.filter(badge_id=new_id).exclude(pk=emp.pk).exists():
                emp.badge_id = new_id
                emp.save(update_fields=["badge_id"])


def reverse_airdhaka_badge_ids(apps, schema_editor):
    Employee = apps.get_model("employees", "Employee")
    for emp in Employee.objects.filter(badge_id__startswith="AIRDHAKA"):
        m = re.match(r"^AIRDHAKA(\d+)$", emp.badge_id or "")
        if m:
            old_id = f"AIRDHA{m.group(1)}"
            if not Employee.objects.filter(badge_id=old_id).exclude(pk=emp.pk).exists():
                emp.badge_id = old_id
                emp.save(update_fields=["badge_id"])


class Migration(migrations.Migration):

    dependencies = [
        ("employees", "0050_payslip_reimbursement"),
    ]

    operations = [
        migrations.RunPython(update_airdhaka_badge_ids, reverse_airdhaka_badge_ids),
    ]
