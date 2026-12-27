from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("students", "0040_private_portrait"),
        ("school_modules", "0025_modules_par_ecole"),
    ]

    operations = [
        migrations.AddField(
            model_name="studenttransferrequest",
            name="matricule",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="studenttransferrequest",
            name="new_student",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="arrivals",
                to="students.student",
            ),
        ),
    ]
