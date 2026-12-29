"""Droits réglés par l'école : par rôle, par personne, périmètre de classes et fin d'accès."""
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from model_utils.models import TimeStampedModel


ACTIONS = [('view', 'Voir'), ('create', 'Créer'), ('edit', 'Modifier'), ('delete', 'Supprimer'),
           ('print', 'Imprimer'), ('export', 'Exporter'), ('validate', 'Valider')]


class AccessRight(TimeStampedModel):
    """Un réglage de l'école pour un rôle OU pour une personne. Aucune ligne : le droit habituel du rôle s'applique."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='access_rights')
    role = models.CharField(max_length=30, blank=True, default='')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name='access_rights')
    module = models.CharField(max_length=50)
    action = models.CharField(max_length=10, choices=ACTIONS)
    granted = models.BooleanField()
    ends_on = models.DateField('Dernier jour', null=True, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        constraints = [
            models.CheckConstraint(check=(Q(user=None) & ~Q(role='')) | (Q(user__isnull=False) & Q(role='')),
                                   name='access_right_role_or_user'),
            models.UniqueConstraint(fields=['institute', 'role', 'module', 'action'], condition=Q(user=None),
                                    name='access_right_role_once'),
            models.UniqueConstraint(fields=['institute', 'user', 'module', 'action'], condition=Q(user__isnull=False),
                                    name='access_right_user_once'),
        ]


class StaffAccess(TimeStampedModel):
    """Accès d'un agent dans une école : dernier jour, classes suivies, abandon des anciennes limites du compte."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='staff_accesses')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='staff_accesses')
    ends_on = models.DateField('Dernier jour d’accès', null=True, blank=True)
    levels = models.JSONField(default=list, blank=True)
    departments = models.ManyToManyField('academics.Department', blank=True, related_name='+')
    # Les anciens réglages (UserModulePermission, UserMenuPermission) restent enregistrés mais ne limitent plus ici.
    follow_role = models.BooleanField(default=False)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'user'], name='staff_access_once')]

    @property
    def expired(self):
        return bool(self.ends_on and self.ends_on < timezone.localdate())


class AccessRightLog(models.Model):
    """Historique des réglages : qui, quand, pour quel rôle ou quelle personne. Jamais modifié."""
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE, related_name='+')
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    role = models.CharField(max_length=30, blank=True, default='')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    summary = models.TextField()
    at = models.DateTimeField(default=timezone.now)
    ip_address = models.CharField(max_length=45, blank=True, default='')

    class Meta:
        ordering = ['-at', '-pk']
        indexes = [models.Index(fields=['institute', '-at'], name='access_log_school_at')]
