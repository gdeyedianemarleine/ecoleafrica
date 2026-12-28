"""Points « À traiter » des séances et des préinscriptions des familles."""
from datetime import timedelta

from django.db.models import Count, Exists, Min, Q, Subquery

from django_school_management.institute.models import InstituteProfile
from .models import CahierDeTexteEntry
from .preinscription_famille_models import FamilyRequest
from .seances import Register, allowed
from .seances_models import LessonFollowUp

WEEKS = 4


def lessons(assistant):
    from .assistant import Alert, page, plural

    space, today = assistant.space, assistant.today
    if not allowed(space):
        return
    start = today - timedelta(weeks=WEEKS)
    dates = dict(du=start.isoformat(), au=today.isoformat())
    overdue = Q(makeup_status='pending', dispensed=False, makeup_date__lte=today)
    # Une seule lecture tant que l'école n'utilise ni le cahier de textes ni les rattrapages.
    waiting = LessonFollowUp.objects.filter(institute=assistant.school)

    def only(rows, value):
        return Subquery(rows.order_by().values('institute').annotate(v=value).values('v'))
    pending = waiting.filter(reason_status='pending')
    found = InstituteProfile.objects.filter(pk=assistant.school.pk).values(
        total=only(waiting.filter(overdue), Count('pk')), first=only(waiting.filter(overdue), Min('makeup_date')),
        reasons=only(pending, Count('pk')), used=Exists(CahierDeTexteEntry.objects.filter(
            department__institute=assistant.school, session_date__range=(start, today)))).get()
    total, first, reasons = found['total'] or 0, found['first'], found['reasons'] or 0
    if space.role != 'teacher':

        def lines(items):
            return [dict(title=f'{item.department.nom_classe} · {item.subject.name}', action='Traiter',
                         detail=f'{item.teacher.name if item.teacher else "Sans professeur"} · séance du {item.day:%d/%m/%Y}',
                         url=page('seance', classe=item.department_id, matiere=item.subject_id, jour=item.day.isoformat(),
                                  heure=f'{item.start_time:%H:%M}')) for item in items]
        related = ('department', 'subject', 'teacher')
        yield Alert('rattrapages', 'pedagogie', 'important', total,
                    'rattrapage à valider' if total == 1 else 'rattrapages à valider',
                    f'Le plus ancien date du {first:%d/%m/%Y}.' if first else '',
                    'Rattrapages déclarés dont la date est passée, sans décision de la direction.',
                    due=first, rows=lambda: waiting.filter(overdue).select_related(*related).order_by('makeup_date', 'pk'),
                    lines=lines)
        yield Alert('motifs-seances', 'pedagogie', 'prevoir', reasons,
                    'motif de cours non fait à examiner' if reasons == 1 else 'motifs de cours non faits à examiner',
                    'Transmis par les professeurs.', 'Motifs saisis par un professeur, sans décision de la direction.',
                    rows=lambda: pending.select_related(*related).order_by('day', 'pk'),
                    lines=lines)
    # Un cahier de textes jamais rempli ne dit rien des cours : aucun signalement dans ce cas.
    count = sum(bool(row.to_make_up) for row in Register(space, start, today).lessons) if found['used'] else 0
    yield Alert('seances', 'pedagogie', 'prevoir', count,
                'séance à renseigner ou à rattraper' if count == 1 else 'séances à renseigner ou à rattraper',
                f'Sur les {plural(WEEKS, "dernière semaine", "dernières semaines")}.',
                'Cours prévus à l’emploi du temps, hors jours sans cours saisis, absents du cahier de textes et sans '
                'rattrapage validé. Rien n’est signalé si le cahier de textes n’a pas servi sur la période.',
                url=page('seances', etat='a_rattraper', **dates), action='Voir les séances')


def family_requests(assistant):
    from .assistant import Alert, page

    if not assistant.space.enrollment:
        return
    rows = FamilyRequest.objects.filter(institute=assistant.school)
    waiting = Q(status='received')
    found = rows.aggregate(count=Count('pk', filter=waiting), first=Min('created', filter=waiting),
                           accepted=Count('pk', filter=Q(status='accepted')))
    count, first, accepted = found['count'], found['first'], found['accepted']
    yield Alert('demandes-familles', 'scolarite', 'important', count,
                'préinscription de famille à examiner' if count == 1 else 'préinscriptions de familles à examiner',
                f'La plus ancienne date du {first:%d/%m/%Y}.' if first else '',
                'Demandes envoyées depuis la page publique de l’école, sans décision ou complétées par la famille.',
                url=page('demandes_familles', etat='received'), action='Examiner')
    yield Alert('demandes-acceptees', 'scolarite', 'prevoir', accepted,
                'élève accepté à inscrire' if accepted == 1 else 'élèves acceptés à inscrire',
                'La demande est acceptée, l’inscription reste à faire.', 'Demandes de familles acceptées, sans élève inscrit.',
                url=page('demandes_familles', etat='accepted'), action='Inscrire')
