from datetime import date

from django.db import migrations


DEFAULT_TRIMESTRE_DATES = {
    1: (date(2026, 9, 14), date(2026, 12, 4), date(2026, 12, 4)),
    2: (date(2026, 12, 7), date(2027, 3, 12), date(2027, 3, 12)),
    3: (date(2027, 3, 15), date(2027, 6, 11), date(2027, 6, 11)),
}


def forwards(apps, schema_editor):
    GradeDeadline = apps.get_model("school_modules", "GradeDeadline")
    for num, (start, end, entry) in DEFAULT_TRIMESTRE_DATES.items():
        obj, _ = GradeDeadline.objects.get_or_create(trimestre=num)
        obj.start_date = start
        obj.end_date = end
        obj.entry_deadline = entry
        obj.is_locked = False
        obj.save()


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("school_modules", "0012_add_permission_audit_log"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
