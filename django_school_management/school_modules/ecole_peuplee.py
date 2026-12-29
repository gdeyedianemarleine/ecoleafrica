"""École de test entièrement peuplée : un objet de chaque modèle, avec un identifiant connu d'avance.

Sert à `test_matrice_roles` : un modèle ajouté demain est rempli sans rien écrire de plus.
"""
from datetime import time, timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import IntegrityError, models, transaction
from django.utils import timezone

MARK = 'ZZFUITE'
APPS = ('institute', 'academics', 'teachers', 'students', 'result', 'school_modules', 'payroll',
        'financial_documents')
# Restent communs à toute la plateforme ou sans école : les remplir fausserait l'année et les périodes.
SHARED = {'AcademicSession', 'Semester', 'Designation', 'InstituteProfile', 'City', 'EducationBoard', 'Quartier'}


def _value(field, pk, text):
    """Valeur simple et valable pour un champ obligatoire."""
    if field.choices:
        return field.flatchoices[0][0]
    if isinstance(field, models.EmailField):
        return f'{text}{pk}@ecole.test'.lower()
    if isinstance(field, models.URLField):
        return 'https://ecole.test/'
    if isinstance(field, (models.CharField, models.TextField)):
        value = f'{text} {field.model.__name__}{pk}' if not field.unique else f'{text}{pk}'
        return value[:field.max_length]
    if isinstance(field, models.DateTimeField):
        return timezone.now()
    if isinstance(field, models.DateField):
        return timezone.localdate()
    if isinstance(field, models.TimeField):
        return time(18 if 'end' in field.name or 'departure' in field.name else 8)
    if isinstance(field, models.BooleanField):
        return False
    if isinstance(field, models.JSONField):
        return {}
    if isinstance(field, (models.IntegerField, models.DecimalField, models.FloatField)):
        return pk if field.unique else 1
    if isinstance(field, models.BinaryField):
        return b'x'
    if isinstance(field, models.DurationField):
        return timedelta(hours=1)
    return None


def _empty(field):
    return not field.null and (not field.has_default() or field.default is None)


def _build(model, pk, known, text, full):
    """Objet rempli : relations de l'école, puis champs obligatoires. `full` renseigne aussi les relations facultatives."""
    row = model(pk=pk)
    for field in model._meta.concrete_fields:
        if field.primary_key:
            continue
        if field.is_relation:
            target = known.get(field.related_model)
            if target is not None and (full or not field.null or field.name in ('institute', 'student', 'department')):
                setattr(row, field.attname, target)
            elif not field.null:
                return None
        elif _empty(field) and (
                not field.blank or field.name in ('name', 'title', 'label')) and not getattr(field, 'auto_now', False):
            setattr(row, field.attname, _value(field, pk, text))
        elif _empty(field) and not isinstance(field, (models.CharField, models.TextField)):
            setattr(row, field.attname, 'image.png' if isinstance(field, models.FileField) else _value(field, pk, text))
    if model.__name__ == 'JournalItem':
        row.debit = 1  # Une ligne d'écriture est au débit ou au crédit, jamais aux deux.
    return row


def fill(school, known, pk, text='Témoin'):
    """Crée un objet `pk` pour chaque modèle encore absent de `known`. Rend les modèles impossibles à remplir."""
    known = {type(school): school.pk, **known}
    waiting = [m for name in APPS for m in apps.get_app_config(name).get_models()
               if m._meta.managed and not m._meta.proxy and m not in known and m.__name__ not in SHARED]
    failed = {}
    while waiting:
        progress = False
        for model in list(waiting):
            for full in (True, False):
                row = _build(model, pk, known, text, full)
                if row is None:
                    failed[model.__name__] = 'relation manquante'
                    continue
                try:
                    with transaction.atomic():
                        # Sans `save` : ni règle métier ni signal, seules les contraintes de la base comptent.
                        model._base_manager.bulk_create([row])
                except IntegrityError as error:
                    failed[model.__name__] = str(error)
                    continue
                known[model], progress = pk, True
                failed.pop(model.__name__, None)
                waiting.remove(model)
                break
        if not progress:
            break
    return known, failed
