from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Journal en lecture seule.")

    def delete(self):
        raise ValidationError("Journal en lecture seule.")

    def bulk_update(self, *args, **kwargs):
        raise ValidationError("Journal en lecture seule.")

class SlotEvent(models.Model):
    school = models.ForeignKey('institute.InstituteProfile', on_delete=models.PROTECT)
    session_id_record = models.BigIntegerField()
    source_id = models.BigIntegerField()
    action = models.CharField(max_length=16, choices=[
        ('release','Libération'), ('assign','Réattribution'), ('restore','Restauration'),
        ('generate','Génération'), ('move','Déplacement'),
    ])
    release = models.OneToOneField('self', null=True, blank=True, on_delete=models.PROTECT, related_name='assignment')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    actor_label = models.CharField(max_length=255)
    reason = models.CharField(max_length=500)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    created = models.DateTimeField(auto_now_add=True)
    objects = AppendOnlyQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Journal en lecture seule.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Journal en lecture seule.")

    class Meta:
        ordering = ['-created','-pk']
        indexes = [models.Index(fields=['school','session_id_record','created'])]
        permissions = [
            ('release_slot','Libérer un créneau'),
            ('assign_slot','Réattribuer un créneau'),
            ('export_slot_history','Exporter le journal'),
            ('generate_schedule','Générer un planning'),
            ('move_slot','Déplacer une séance'),
        ]

class RoomProfile(models.Model):
    school = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    name = models.CharField(max_length=50)
    key = models.CharField(max_length=50, editable=False)
    capacity = models.PositiveIntegerField()
    laboratory = models.BooleanField(default=False)
    equipment = models.CharField(max_length=250, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['school','key'],name='recovery_room_unique')]

    def save(self,*args,**kwargs):
        from .rules import room_key
        self.key = room_key(self.name)
        if not self.key or self.capacity < 1:
            raise ValidationError("Nom et capacité obligatoires.")
        return super().save(*args,**kwargs)
