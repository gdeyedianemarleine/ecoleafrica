# Champs ajoutés sans supprimer ni recalculer aucune donnée existante.

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone
import model_utils.fields


class Migration(migrations.Migration):

    dependencies = [
        ("academics", "0019_subject_subject_template"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("students", "0040_private_portrait"),
        ("institute", "0019_alter_instituteprofile_active"),
        ("school_modules", "0024_coefficients_niveau"),
    ]

    operations = [
        migrations.CreateModel(
            name="PageVisit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("route", models.CharField(max_length=100)),
                ("day", models.DateField()),
                ("hits", models.PositiveIntegerField(default=1)),
                ("last_at", models.DateTimeField()),
            ],
            options={
                "ordering": ["-last_at"],
            },
        ),
        migrations.CreateModel(
            name="PreviousYearBalance",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "created",
                    model_utils.fields.AutoCreatedField(
                        default=django.utils.timezone.now,
                        editable=False,
                        verbose_name="created",
                    ),
                ),
                (
                    "modified",
                    model_utils.fields.AutoLastModifiedField(
                        default=django.utils.timezone.now,
                        editable=False,
                        verbose_name="modified",
                    ),
                ),
                ("classroom", models.CharField(blank=True, default="", max_length=120)),
                ("due", models.DecimalField(decimal_places=0, max_digits=12)),
                (
                    "reduction",
                    models.DecimalField(decimal_places=0, default=0, max_digits=12),
                ),
            ],
            options={
                "ordering": ["-ac_session__year", "pk"],
            },
        ),
        migrations.AddField(
            model_name="autoreminderschedule",
            name="institute",
            field=models.ForeignKey(
                blank=True,
                help_text="Vide : ancienne programmation, jamais exécutée tant que l'école ne la réactive pas.",
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="sms_reminders",
                to="institute.instituteprofile",
            ),
        ),
        migrations.AddField(
            model_name="autoreminderschedule",
            name="last_run_on",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="feereduction",
            name="ac_session",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="academics.academicsession",
            ),
        ),
        migrations.AddField(
            model_name="feereduction",
            name="cancelled_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="feereduction",
            name="cancelled_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="gradedeadline",
            name="institute",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="grade_deadlines",
                to="institute.instituteprofile",
            ),
        ),
        migrations.AddField(
            model_name="schoolmodulesettings",
            name="institute",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="module_settings",
                to="institute.instituteprofile",
            ),
        ),
        migrations.AddField(
            model_name="smsmessage",
            name="attempts",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="smsmessage",
            name="error",
            field=models.CharField(blank=True, max_length=160, null=True),
        ),
        migrations.AddField(
            model_name="smsmessage",
            name="provider_id",
            field=models.CharField(blank=True, db_index=True, max_length=64, null=True),
        ),
        migrations.AddField(
            model_name="smsmessage",
            name="queued_at",
            field=models.DateTimeField(
                blank=True, help_text="Envoi demandé par un utilisateur", null=True
            ),
        ),
        migrations.AddField(
            model_name="smsmessage",
            name="sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="smstransactionnotification",
            name="attempts",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="smstransactionnotification",
            name="error",
            field=models.CharField(blank=True, max_length=160, null=True),
        ),
        migrations.AddField(
            model_name="smstransactionnotification",
            name="provider_id",
            field=models.CharField(blank=True, max_length=64, null=True),
        ),
        migrations.AddField(
            model_name="smstransactionnotification",
            name="queued_at",
            field=models.DateTimeField(
                blank=True, help_text="Envoi demandé par un utilisateur", null=True
            ),
        ),
        migrations.AddField(
            model_name="tuitionpayment",
            name="ac_session",
            field=models.ForeignKey(
                blank=True,
                help_text="Année réglée. Vide : année en cours de l'élève.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="academics.academicsession",
            ),
        ),
        migrations.AlterField(
            model_name="gradedeadline",
            name="trimestre",
            field=models.PositiveSmallIntegerField(
                choices=[(1, "1er Trimestre"), (2, "2e Trimestre"), (3, "3e Trimestre")]
            ),
        ),
        migrations.AlterField(
            model_name="schoolmodulesettings",
            name="saisie_mode",
            field=models.CharField(
                choices=[
                    ("mixte", "Notes de devoirs et moyennes"),
                    ("notes", "Saisie de notes de devoirs"),
                    ("moyennes", "Saisie directe des moyennes"),
                ],
                default="moyennes",
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="smsmessage",
            name="status",
            field=models.CharField(
                choices=[
                    ("sent", "Envoyé"),
                    ("pending", "En attente"),
                    ("sending", "En cours d'envoi"),
                    ("unknown", "Envoi à vérifier"),
                    ("cancelled", "Annulé"),
                    ("failed", "Non envoyé"),
                    ("received", "Reçu"),
                ],
                default="pending",
                max_length=15,
            ),
        ),
        migrations.AlterField(
            model_name="smstransactionnotification",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "En attente"),
                    ("sending", "En cours d'envoi"),
                    ("unknown", "Envoi à vérifier"),
                    ("sent", "Envoyé"),
                    ("failed", "Échoué"),
                    ("delivered", "Livré"),
                    ("cancelled", "Annulé"),
                ],
                default="pending",
                max_length=15,
            ),
        ),
        migrations.AddConstraint(
            model_name="gradedeadline",
            constraint=models.UniqueConstraint(
                fields=("institute", "trimestre"), name="unique_school_term"
            ),
        ),
        migrations.AddConstraint(
            model_name="gradedeadline",
            constraint=models.UniqueConstraint(
                condition=models.Q(("institute", None)),
                fields=("trimestre",),
                name="unique_shared_term",
            ),
        ),
        migrations.AddField(
            model_name="previousyearbalance",
            name="ac_session",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to="academics.academicsession",
            ),
        ),
        migrations.AddField(
            model_name="previousyearbalance",
            name="institute",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to="institute.instituteprofile",
            ),
        ),
        migrations.AddField(
            model_name="previousyearbalance",
            name="student",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="previous_balances",
                to="students.student",
            ),
        ),
        migrations.AddField(
            model_name="pagevisit",
            name="institute",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to="institute.instituteprofile",
            ),
        ),
        migrations.AddField(
            model_name="pagevisit",
            name="user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="page_visits",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="previousyearbalance",
            constraint=models.UniqueConstraint(
                fields=("institute", "student", "ac_session"),
                name="unique_previous_balance",
            ),
        ),
        migrations.AddConstraint(
            model_name="pagevisit",
            constraint=models.UniqueConstraint(
                fields=("institute", "user", "route", "day"),
                name="unique_daily_page_visit",
            ),
        ),
    ]
