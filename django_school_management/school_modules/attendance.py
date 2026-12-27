"""Saisie mensuelle, individuelle ou par classe."""

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import StudentConductAbsence, TRIMESTRE_CHOICES


class Period(forms.Form):
    trimestre = forms.TypedChoiceField(choices=TRIMESTRE_CHOICES, coerce=int)
    month_label = forms.DateField(input_formats=['%Y-%m'])

    def clean_month_label(self):
        month = self.cleaned_data['month_label']
        if month > timezone.localdate():
            raise ValidationError("Choisissez un mois passé ou en cours.")
        return month.strftime('%Y-%m')


class Entry(forms.Form):
    absence_hours = forms.IntegerField(min_value=0, max_value=744)
    conduct_score = forms.DecimalField(required=False, min_value=0, max_value=20, decimal_places=2)
    appreciation = forms.CharField(required=False, max_length=120)


@transaction.atomic
def record_month(data, students, user, closed=()):
    period = Period(data)
    if not period.is_valid():
        raise ValidationError("Vérifiez le trimestre et le mois. Les mois futurs sont interdits.")
    if period.cleaned_data['trimestre'] in closed:
        raise ValidationError('La saisie de ce trimestre est verrouillée par la direction.')
    if data.get('action') == 'single':
        entries = {data.get('student'): Entry(data)}
    elif data.get('action') == 'bulk_class':
        entries = {
            key[4:]: Entry({'absence_hours': val, 'conduct_score': data.get('cond_' + key[4:])})
            for key, val in data.items()
            if key.startswith('abs_') and (val or data.get('cond_' + key[4:]))
        }
    else:
        raise ValidationError("Mode de saisie inconnu.")
    if not entries or any(not key or not key.isdecimal() or len(key) > 18 for key in entries):
        raise ValidationError("Sélectionnez au moins un élève.")
    locked = students.select_related(None).select_for_update(of=('self',)).filter(pk__in=entries).order_by('pk')
    ids = [str(st.pk) for st in locked]
    if set(ids) != set(entries):
        raise ValidationError("La sélection contient un élève hors de votre périmètre.")
    for pk in ids:
        entry = entries[pk]
        if not entry.is_valid():
            raise ValidationError(
                "Vérifiez les heures (0 à 744), la conduite (0 à 20) et l’appréciation (120 caractères)."
            )
        values = entry.cleaned_data
        if data['action'] == 'bulk_class':
            values.pop('appreciation')
            if values['conduct_score'] is None:
                values.pop('conduct_score')
        lookup = dict(student_id=pk, **period.cleaned_data)
        record = StudentConductAbsence.objects.filter(**lookup).first() or StudentConductAbsence(**lookup)
        for key, value in values.items():
            setattr(record, key, value)
        record.recorded_by = user
        record.save()
    return len(ids)
