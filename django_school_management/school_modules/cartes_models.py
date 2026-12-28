"""Photo d'un membre du personnel, pour sa carte d'accès. Celle d'un élève reste sur sa fiche."""
from django.db import models
from model_utils.models import TimeStampedModel

from .presence_models import HOLDERS, Holder, one_holder


class CardPhoto(Holder, TimeStampedModel):
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    image = models.BinaryField(editable=False)  # JPEG déjà vérifié et réduit

    class Meta:
        constraints = [
            models.CheckConstraint(check=one_holder(), name='card_photo_holder'),
            *(models.UniqueConstraint(fields=['institute', name], name=f'card_photo_{name}') for name in HOLDERS),
        ]
