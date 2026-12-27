from django.db import migrations, models
import django.db.models.deletion
import django.db.models.manager


def date_existing(apps, schema_editor):
    # Aucune note n'est modifiée ni masquée : chacune rejoint l'année où l'élève la voit aujourd'hui.
    Result = apps.get_model('result', 'Result')
    Student = apps.get_model('students', 'Student')
    year = Student._base_manager.filter(pk=models.OuterRef('student_id')).order_by().values('ac_session_id')[:1]
    Result._base_manager.filter(ac_session=None).update(ac_session_id=models.Subquery(year))


class Migration(migrations.Migration):

    dependencies = [
        ("academics", "0019_subject_subject_template"),
        ("result", "0011_alter_exam_id_alter_result_id_alter_subjectgroup_id"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="result",
            options={"base_manager_name": "every_year"},
        ),
        migrations.AlterModelManagers(
            name="result",
            managers=[
                ("objects", django.db.models.manager.Manager()),
                ("every_year", django.db.models.manager.Manager()),
            ],
        ),
        migrations.AlterUniqueTogether(
            name="result",
            unique_together=set(),
        ),
        migrations.AddField(
            model_name="result",
            name="ac_session",
            field=models.ForeignKey(
                blank=True,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="academics.academicsession",
            ),
        ),
        migrations.AddConstraint(
            model_name="result",
            constraint=models.UniqueConstraint(
                fields=("student", "semester", "subject", "ac_session"),
                name="unique_result_year",
            ),
        ),
        migrations.AddConstraint(
            model_name="result",
            constraint=models.UniqueConstraint(
                condition=models.Q(("ac_session", None)),
                fields=("student", "semester", "subject"),
                name="unique_result_without_year",
            ),
        ),
        migrations.RunPython(date_existing, migrations.RunPython.noop),
    ]
