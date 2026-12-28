"""État d'un devoir programmé, déduit des dates et des notes datées (guide École Média 2018, étape 8)."""
from datetime import timedelta

from django.db.models import Case, CharField, Exists, OuterRef, Q, Value, When
from django.utils import timezone

from . import evaluations
from .models import EvaluationMark, SchoolModuleSettings

STATES = {'a-venir': 'À venir', 'effectue': 'Effectué', 'non-rendu': 'Non rendu', 'rendu': 'Rendu'}
# Un devoir de maison ou un exposé n'est pas toujours noté : il n'est jamais déclaré « non rendu ».
GRADED = ('devoir_surveille', 'interrogation')


def tracks_marks(school):
    """Une école qui saisit seulement des moyennes n'a pas de notes datées à attendre."""
    return SchoolModuleSettings.for_school(school).saisie_mode != 'moyennes' and evaluations.available()


def with_state(records, delay, tracked):
    """Ajouter `etat`. Les notes d'un devoir portent sa date, sa classe et sa matière."""
    today = timezone.localdate()
    cases = [When(due_date__gt=today, then=Value('a-venir'))]
    if tracked:
        cases += [
            When(Exists(EvaluationMark.objects.filter(
                evaluated_on=OuterRef('due_date'), result__subject=OuterRef('subject'),
                result__student__admission_student__choosen_department=OuterRef('department'))), then=Value('rendu')),
            When(Q(due_date__lt=today - timedelta(days=delay), devoir_type__in=GRADED), then=Value('non-rendu')),
        ]
    return records.annotate(etat=Case(*cases, default=Value('effectue'), output_field=CharField()))
