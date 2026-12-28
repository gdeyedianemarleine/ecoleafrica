"""Fiche privée d’établissement, distincte des comptes et du code d’accès."""
from django.conf import settings
from django.db import models


class SchoolConfiguration(models.Model):
    institute = models.OneToOneField('institute.InstituteProfile', on_delete=models.CASCADE,
                                    related_name='configuration_ecole')
    enseignement = models.CharField("Type d’enseignement", max_length=30, choices=[
        ('general', 'Général'), ('technique', 'Technique'), ('professionnel', 'Professionnel'),
        ('mixte', 'Général et technique'), ('specialise', 'Spécialisé'), ('autre', 'Autre')])
    # Plusieurs types possibles ; vide : ancien réglage `enseignement` seul.
    types_enseignement = models.JSONField('Types d’enseignement', default=list, blank=True)
    nommage = models.CharField("Nommage des classes", max_length=10,
                              choices=[('lettres', 'Lettres · 6ème A, 6ème B'), ('chiffres', 'Chiffres · 6ème 1, 6ème 2')])
    plan = models.JSONField(default=dict)
    rentree = models.DateField('Date de rentrée', null=True, blank=True)
    fin = models.DateField('Fin des cours', null=True, blank=True)
    directeur = models.CharField('Responsable de l’établissement', max_length=150, blank=True)
    fondateur = models.CharField('Fondateur ou organisme gestionnaire', max_length=160, blank=True)
    telephone = models.CharField('Téléphone principal', max_length=30, blank=True)
    secondaire = models.CharField('Téléphone secondaire', max_length=30, blank=True)
    site = models.URLField('Site internet', blank=True)
    ville = models.CharField('Ville', max_length=100, blank=True)
    commune = models.CharField('Commune', max_length=100, blank=True)
    adresse = models.CharField('Quartier, rue et repère', max_length=255, blank=True)
    boite_postale = models.CharField('Boîte postale', max_length=80, blank=True)
    latitude = models.DecimalField('Latitude', max_digits=10, decimal_places=7, blank=True, null=True)
    longitude = models.DecimalField('Longitude', max_digits=10, decimal_places=7, blank=True, null=True)
    inspection = models.CharField('Inspection ou circonscription', max_length=150, blank=True)
    raison_sociale = models.CharField('Raison sociale', max_length=200, blank=True)
    forme = models.CharField('Forme juridique', max_length=100, blank=True)
    agrement = models.CharField('Arrêté d’ouverture ou agrément', max_length=120, blank=True)
    date_agrement = models.DateField('Date de l’agrément', blank=True, null=True)
    rccm = models.CharField('Numéro RCCM', max_length=80, blank=True)
    contribuable = models.CharField('Numéro de compte contribuable', max_length=80, blank=True)
    cnps = models.CharField('Numéro employeur CNPS', max_length=80, blank=True)
    regime = models.CharField('Régime fiscal', max_length=100, blank=True)
    comptable = models.CharField('Responsable financier', max_length=150, blank=True)
    exercice_debut = models.DateField('Début de l’exercice', blank=True, null=True)
    exercice_fin = models.DateField('Fin de l’exercice', blank=True, null=True)
    banque = models.CharField('Banque ou établissement de paiement', max_length=120, blank=True)
    titulaire = models.CharField('Titulaire du compte', max_length=150, blank=True)
    paiement = models.CharField('Référence de paiement ou RIB', max_length=100, blank=True)
    logo_png = models.BinaryField(null=True, editable=False)
    logo_key = models.CharField(max_length=100, blank=True, editable=False, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, editable=False)
