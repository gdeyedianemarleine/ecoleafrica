"""Historique des pages consultées : un compteur par agent, page et jour, sans contenu ni paramètre."""
import logging
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from .access import MODULE
from .models import LoginAuditLog, PageVisit
from .role_policy import MENUS
from .workspace import workspace

logger = logging.getLogger(__name__)
RETENTION = timedelta(days=365)
PAGES = {
    'sms_from_data': 'Messages préparés depuis les données', 'finance_list': 'États de comptabilité',
    'notes_hub': 'Saisie des notes', 'conduite_absences': 'Conduite et absences', 'user_access': 'Comptes utilisateurs',
    'archives_hub': 'Archives', 'print_document': 'Document imprimé', 'print_receipt': 'Reçu',
    'comptabilite_hub': 'Comptabilité', 'payslip': 'Bulletin de paie', 'login_history': 'Historique des connexions',
}


def label(route):
    module = MENUS.get(MODULE.get(route, ''), '')
    return PAGES.get(route) or f"{module} · {route.replace('_hub', '').replace('_', ' ')}".strip(' ·')


def record(request, response):
    match = getattr(request, 'resolver_match', None)
    if (request.method != 'GET' or response.status_code != 200 or not match or match.namespace != 'school_modules'
            or match.url_name not in MODULE or request.user.is_superuser):
        return
    school = workspace(request).school
    if not school:
        return
    now = timezone.now()
    key = dict(institute=school, user=request.user, route=match.url_name, day=timezone.localdate(now))
    try:
        with transaction.atomic():
            if not PageVisit.objects.filter(**key).update(hits=F('hits') + 1, last_at=now):
                PageVisit.objects.create(**key, last_at=now)
    except DatabaseError:
        # Deux premières visites simultanées, ou journal indisponible : la page reste servie.
        logger.warning('Visite non enregistrée', exc_info=True)


def logins(school):
    """Connexions à montrer à la direction de `school`, à l'écran comme dans l'API.

    Un agent peut travailler dans plusieurs écoles : une journée passée uniquement dans une autre n'est pas montrée,
    ni une bascule vers une autre école. L'opérateur de la plateforme n'apparaît jamais.
    """
    days = PageVisit.objects.filter(user=OuterRef('user'), day=OuterRef('on'))
    return LoginAuditLog.objects.filter(user__is_superuser=False).annotate(
        on=TruncDate('created'), here=Exists(days.filter(institute=school)),
        away=Exists(days.exclude(institute=school)),
    ).filter(
        Q(page_visited__startswith=f'SWITCH_ECOLE:{school.pk}:')
        | (~Q(page_visited__contains='SWITCH_ECOLE:') & (Q(here=True) | Q(user__institute=school, away=False)))
    ).select_related('user')


def purge():
    PageVisit.objects.filter(day__lt=timezone.localdate() - RETENTION).delete()
