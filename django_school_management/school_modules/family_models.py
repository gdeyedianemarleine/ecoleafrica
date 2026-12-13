"""Dossiers familiaux privés rattachés explicitement à une inscription."""
from django.conf import settings
from django.db import models


class FamilyLink(models.Model):
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    parent = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='family_links')
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE, related_name='family_links')
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')

    class Meta:
        constraints = [models.UniqueConstraint(fields=('institute', 'parent', 'student'), name='family_unique_link')]


class FamilyMessage(models.Model):
    link = models.ForeignKey(FamilyLink, on_delete=models.CASCADE, related_name='messages')
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    body = models.TextField(max_length=4000)
    created = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ('created', 'pk')


class FamilyMeeting(models.Model):
    link = models.ForeignKey(FamilyLink, on_delete=models.CASCADE, related_name='meetings')
    organizer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    title = models.CharField(max_length=150)
    location = models.CharField(max_length=200)
    starts_at = models.DateTimeField()
    details = models.TextField(max_length=4000, blank=True)
    status = models.CharField(max_length=12, default='pending', choices=(
        ('pending', 'En attente'), ('yes', 'Présence confirmée'), ('no', 'Indisponible'), ('cancelled', 'Annulée'),
    ))

    class Meta:
        ordering = ('starts_at', 'pk')
