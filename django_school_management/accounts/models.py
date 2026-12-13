from django_countries.fields import CountryField
from ckeditor_uploader.fields import RichTextUploadingField
from django_prometheus.models import ExportModelOperationsMixin

from django.db import models
from django.db.models.signals import pre_save
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import Group
from django.conf import settings
from django.urls import reverse


class User(ExportModelOperationsMixin('user'), AbstractUser):
    REQUESTED_ACCOUNT_TYPE_CHOICES = (
        ('subscriber', 'Compte sans affectation'),
        ('student', 'Élève'),
        ('teacher', 'Professeur'),
        ('editor', 'Éditeur'),
        ('academic_officer', 'Censeur'),
        ('admin', 'Administrateur école'),
        ('caissiere', 'Caissière'),
        ('comptable', 'Comptable'),
        ('directeur_etudes', 'Directeur des études'),
        ('directeur_general', 'Directeur général'),
        ('econome', 'Économe'),
        ('educateur', 'Éducateur'),
        ('fondateur', 'Fondateur'),
        ('informaticien', 'Informaticien'),
        ('secretaire', 'Secrétaire'),
        ('parent', 'Parent ou tuteur'),
        ('director', "Chef d’établissement"),
        ('accountant', 'Économe ou comptable'),
        ('educator', 'Éducateur'),
    )
    SEXE_CHOICES = (
        ('M', 'Masculin'),
        ('F', 'Féminin'),
    )
    CIVILITE_CHOICES = (
        ('monsieur', 'Monsieur'),
        ('madame', 'Madame'),
        ('mademoiselle', 'Mademoiselle'),
    )
    FONCTIONNAIRE_CHOICES = (
        ('FONCTIONNAIRE', 'Fonctionnaire'),
        ('NON FONCTIONNAIRE', 'Non fonctionnaire'),
    )
    TYPE_PERSONNEL_CHOICES = (
        ('PERMANENT', 'Permanent'),
        ('VACATAIRE', 'Vacataire'),
    )
    APPROVAL_CHOICES = (
        ('n', 'Demande à compléter'),
        ('p', 'En attente de validation'),
        ('d', 'Demande refusée'),
        ('a', 'Compte validé')
    )
    approval_status = models.CharField(
        max_length=2,
        choices=APPROVAL_CHOICES,
        default='n',
    )
    employee_or_student_id = models.CharField(
        max_length=50,
        blank=True, null=True
    )
    requested_role = models.CharField(
        choices=REQUESTED_ACCOUNT_TYPE_CHOICES,
        max_length=50,
        default=REQUESTED_ACCOUNT_TYPE_CHOICES[0][0]
    )
    approval_extra_note = models.TextField(
        blank=True, null=True
    )
    institute = models.ForeignKey(
        'institute.InstituteProfile',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='users',
    )
    date_naissance = models.DateField(
        blank=True, null=True, verbose_name='Date de naissance'
    )
    lieu_naissance = models.CharField(
        max_length=50, blank=True, verbose_name='Lieu de naissance'
    )
    sexe = models.CharField(
        max_length=1, choices=SEXE_CHOICES, blank=True, verbose_name='Sexe'
    )
    civilite = models.CharField(
        max_length=12, choices=CIVILITE_CHOICES, blank=True,
        verbose_name='Civilité'
    )
    nationalite = models.CharField(
        max_length=80, blank=True, verbose_name='Nationalité'
    )
    matiere = models.CharField(
        max_length=80, blank=True, verbose_name='Matière'
    )
    fonctionnaire = models.CharField(
        max_length=20, choices=FONCTIONNAIRE_CHOICES, blank=True,
        verbose_name='Fonctionnaire'
    )
    type_personnel = models.CharField(
        max_length=12, choices=TYPE_PERSONNEL_CHOICES, blank=True,
        verbose_name='Type de personnel'
    )
    telephone_whatsapp = models.CharField(
        max_length=20, blank=True, verbose_name='Téléphone WhatsApp'
    )
    quartier = models.CharField(
        max_length=80, blank=True, verbose_name='Quartier'
    )

    def get_author_url(self):
        """Conserve les appels historiques sans exposer de profil public."""
        return reverse('school_modules:espace_personnel')


class CustomGroup(ExportModelOperationsMixin('custom_group'), Group):
    group_creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE)

    def display_group(self):
        return f'{self.name} created by {self.group_creator}'


class CommonUserProfile(ExportModelOperationsMixin('common_user_profile'), models.Model):
    """Core details of user profile created only after account verification by institute."""
    user = models.OneToOneField(
        User,
        related_name='profile',
        on_delete=models.SET_NULL,
        null=True
    )
    profile_picture = models.ImageField(
        upload_to='profile-pictures',
        blank=True,
        null=True
    )
    headline = models.CharField(
        max_length=255,
        blank=True,
        null=True
    )
    summary = RichTextUploadingField(
        blank=True,
        null=True
    )
    country = CountryField(
        blank=True,
        null=True
    )

    class Meta:
        verbose_name = 'User Profile'
        verbose_name_plural = 'User Profiles'

    def __str__(self):
        return f'{self.user}\'s profile'
