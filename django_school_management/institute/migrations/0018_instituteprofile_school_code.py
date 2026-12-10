# Add school_code field to InstituteProfile

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('institute', '0017_remove_educationboard_institute_educationboard_country_name_uniq_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='instituteprofile',
            name='school_code',
            field=models.CharField(
                blank=True,
                help_text="Code unique d'accès à l'école (ex: ECD001)",
                max_length=20,
                null=True,
                unique=True,
            ),
        ),
    ]