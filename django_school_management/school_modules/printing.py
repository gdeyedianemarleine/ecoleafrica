"""Sélection d'une classe ou d'un élève dans le centre d'impression."""
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from .bulletins import can_issue, cards_for, class_label, menu, selection
from .fee_rules import billing_students, student_terms
from .models import FeeConfig, TRIMESTRE_CHOICES
from .workspace import workspace

DOCUMENTS = {
    'liste_classe': ('Liste de classe', 'list-ol'),
    'bulletin': ('Bulletin', 'file-alt'),
    'resultats_trimestriels': ('Résultats trimestriels', 'chart-bar'),
    'tableau_honneur': ('Tableau d’honneur', 'award'),
    'badges_eleves': ('Badges des élèves', 'id-card'),
    'fiche_inscription': ('Fiche de droit d’inscription', 'file-invoice'),
    'carte_entree': ('Carte d’entrée', 'ticket-alt'),
    'attestation_frequentation': ('Attestation de fréquentation', 'file-signature'),
    'certificat_scolarite': ('Certificat de scolarité', 'graduation-cap'),
    'badges_controle': ('Badges de contrôle élève', 'user-check'),
    'badges_personnel': ('Badges du personnel', 'id-badge'),
}
RESULTS = ('resultats_trimestriels', 'tableau_honneur')
# Papiers du secrétariat : aucun ne porte de note, de moyenne ni de rang.
OFFICE = ('liste_classe', 'certificat_scolarite', 'attestation_frequentation', 'fiche_inscription', 'badges_eleves',
          'badges_controle', 'carte_entree')


def available(space):
    if not space.impressions:
        raise PermissionDenied
    if not space.can_grade:
        return {key: DOCUMENTS[key] for key in OFFICE}
    if not can_issue(space):
        return {'liste_classe': DOCUMENTS['liste_classe']}
    return {k: v for k, v in DOCUMENTS.items()
            if not (k == 'badges_personnel' and 'profs' in space.denied)
            and (space.offre.trimestres or k not in ('bulletin', *RESULTS))}


def papers(space):
    """Certificat et attestation proposés depuis le dossier de l'élève."""
    try:
        found = available(space)
    except PermissionDenied:
        return []
    return [(key, found[key][0]) for key in ('certificat_scolarite', 'attestation_frequentation') if key in found]


@never_cache
def hub(request):
    space = workspace(request)
    options = available(space)
    current = request.GET.get('document', 'bulletin' if 'bulletin' in options else 'liste_classe')
    if current not in options:
        raise Http404
    params = menu(space, request.GET)
    return render(request, 'school_modules/impressions_hub.html', {
        **params, 'documents': options.items(), 'current': current, 'title': options[current][0],
        'by_term': current in RESULTS, 'trimestres': TRIMESTRE_CHOICES,
        'periods': (*TRIMESTRE_CHOICES, ('annuel', 'Bulletin annuel')),
        'classic': request.GET.get('vue') == 'classique',
        'show_council': space.management and 'inscription' not in space.denied,
    })


def registration_fees(space, cards):
    pupils = billing_students(space.students.filter(pk__in=[c['student'].pk for c in cards]))
    statuses = {s.pk: student_terms(s)[1] for s in pupils}
    first = cards[0]['student']
    fees = FeeConfig.objects.filter(department=first.admission_student.choosen_department,
                                    ac_session_id=first.ac_session_id)
    amounts = {}
    for status, amount in fees.values_list('statut', 'droit_inscription'):
        amounts.setdefault(status.casefold(), set()).add(amount)
    for card in cards:
        status = 'Affecté' if statuses[card['student'].pk] == 'assigned' else 'Non Affecté'
        values = amounts.get(status.casefold(), set())
        card['status'] = status
        card['fee'] = next(iter(values)) if len(values) == 1 else None


def personnel(space):
    staff = list(space.teachers.select_related('designation'))
    known = {t.employee_id for t in staff}
    accounts = get_user_model().objects.filter(
        institute=space.school, approval_status='a', is_active=True, is_superuser=False,
    ).exclude(requested_role__in=['student', 'parent', '']).order_by('last_name', 'first_name')
    for user in accounts:
        if user.employee_or_student_id in known:
            continue
        staff.append(dict(pk=user.pk, name=user.get_full_name() or user.username,
                          employee_id=user.employee_or_student_id or f'P-{user.pk}',
                          designation=user.get_requested_role_display()))
    return staff


@never_cache
def print_sheet(request, doc_type):
    space = workspace(request)
    options = available(space)
    if doc_type not in DOCUMENTS:
        raise Http404
    if doc_type not in options and not space.offre.trimestres and doc_type in ('bulletin', *RESULTS):
        from django.shortcuts import redirect
        return redirect('school_modules:primaire_annee')  # livrets et compositions remplacent les bulletins
    if doc_type not in options:
        raise PermissionDenied
    if doc_type == 'bulletin':
        from .bulletins import issue
        return issue(request)
    params = request.GET
    term = params.get('trimestre', '1')
    cards = []
    if doc_type != 'badges_personnel':
        if not any(params.get(k) for k in ('classe', 'department', 'student', 'idee')):
            return render(request, 'school_modules/bulletin_summary.html', {
                'error': 'Choisissez une classe ou un élève dans le centre d’impression.',
                'back': reverse('school_modules:impressions_hub') + '?document=' + doc_type,
            })
        try:
            students, key = selection(space, params)
            if doc_type in RESULTS:
                if term not in ('1', '2', '3'):
                    raise ValidationError('Trimestre invalide.')
                cards = cards_for(space, students, int(term))
                if doc_type == 'tableau_honneur':
                    from .conseils import honoured
                    cards = honoured(space, cards, int(term))
                    if not any(not key or c['student'].pk == key for c in cards):
                        raise ValidationError('Aucun élève sélectionné n’a droit au tableau d’honneur : moyenne sous le seuil de l’école, '
                                              'ou conduite manquante, inférieure ou égale à 10.')
                if params.get('sort') != 'alpha':
                    cards.sort(key=lambda c: c['rank'] or len(students)+1)
            else:
                cards = [dict(student=s, classroom=class_label(s.admission_student.choosen_department.name, s.section))
                         for s in students]
            if key:
                cards = [c for c in cards if c['student'].pk == key]
            if doc_type == 'fiche_inscription':
                registration_fees(space, cards)
        except ValidationError as exc:
            return render(request, 'school_modules/bulletin_summary.html',
                          {'error': exc.messages[0]}, status=400)
    return render(request, 'school_modules/print_document.html', {
        'doc_type': doc_type, 'doc_title': options[doc_type][0], 'institute': space.school,
        'student_cards': cards, 'teachers': personnel(space) if doc_type == 'badges_personnel' else [],
        'trimestre': term, 'can_photo': 'photos' not in space.denied,
    })
