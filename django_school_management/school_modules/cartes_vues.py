"""Pages des cartes d'accès : listes, fiche d'une carte, impression et contrôle à l'entrée."""
from base64 import b64encode
from collections import OrderedDict

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from . import cartes as rules
from .bulletins import class_label, pupils, selection
from .cartes import CATEGORIES, attach, up_to_date
from .cartes_models import CardPhoto
from .cartes_pdf import contact, document
from .classes_ecole import cle_classe
from .photo_upload import portrait
from .planning import selected
from .presence_models import HOLDERS, AccessCard
from .workspace import workspace

LOT = 100  # cartes par fichier : la requête reste courte
SEARCH_LIMIT = 50


def allowed(space, category):
    return rules.manages_students(space) if category == 'eleve' else (
        category in CATEGORIES and rules.manages_staff(space))


def open_page(request, category=None):
    space = workspace(request)
    if not any(allowed(space, key) for key in ([category] if category else CATEGORIES)):
        raise PermissionDenied
    return space


def limit(space):
    """Fin de l'année suivie, ou le motif qui empêche de créer des cartes."""
    try:
        return rules.bounds(space.session)[1], ''
    except ValidationError as error:
        return None, error.messages[0]


def staff(request, space, category=None):
    """Personnel visible. Une personne connue par sa seule fiche de paie reste réservée à la paie."""
    files = rules.sees_pay_files(request)
    return attach(space.school, [p for p in rules.staff_people(space.school)
                                 if (not category or p.category == category) and (files or not p.pay_only)])


def class_people(space, group):
    try:
        students, _ = selection(space, {'classe': group})
    except ValidationError:
        raise Http404 from None
    return [rules.pupil(student) for student in students]


def state(person, end):
    """Repères d'affichage d'une ligne."""
    card, today = person.card, timezone.localdate()
    if not card:
        return 'none', 'Sans carte'
    if person.gone:
        return 'bad', 'À annuler'
    if card.valid_until and card.valid_until < today:
        return 'bad', 'Expirée'
    if end and not up_to_date(card, end):
        return 'warn', 'À renouveler'
    if card.valid_from and card.valid_from > today:
        return 'warn', f'Valable dès le {card.valid_from:%d/%m/%Y}'
    return 'good', 'Valable'


def describe(people, end):
    for person in people:
        person.state, person.state_label = state(person, end)
        person.ready = not person.gone and up_to_date(person.card, end) if end else False
        person.url = reverse('school_modules:carte_personne', args=person.holder)
    return people


def totals(people):
    here = [p for p in people if not p.gone]
    return {'total': len(here), 'ready': sum(p.ready for p in here), 'missing': sum(not p.ready for p in here),
            'photo': sum(not p.has_photo for p in here),
            'fresh': sum(p.ready and not p.card.printed_at for p in here)}


def class_table(space, end):
    """Effectif, cartes et photos de chaque classe, en deux requêtes."""
    if not space.session:
        return []
    covered = set(AccessCard.objects.filter(rules.covering(end), institute=space.school).exclude(
        student=None).values_list('student_id', flat=True)) if end else set()
    rows = OrderedDict()
    for pk, dept, name, index, photo in pupils(space).filter(ac_session=space.session).order_by().values_list(
            'pk', 'admission_student__choosen_department_id', 'admission_student__choosen_department__name',
            'section', 'admission_student__photo'):
        row = rows.setdefault((dept, index), {
            'key': f'{dept}:{index}', 'name': class_label(name, index), 'order': (cle_classe(name, index), dept),
            'total': 0, 'ready': 0, 'photo': 0})
        row['total'] += 1
        row['ready'] += pk in covered
        row['photo'] += not photo
    for row in rows.values():
        row['missing'] = row['total'] - row['ready']
    return sorted(rows.values(), key=lambda row: row['order'])


def pupils_of_year(space):
    return pupils(space).filter(ac_session=space.session).select_related(
        'extended_profile', 'admission_student__choosen_department')


def announce(request, made, kept):
    if made:
        messages.success(request, f'{made} carte{"s" if made > 1 else ""} créée{"s" if made > 1 else ""}.'
                         + (f' {kept} déjà à jour, non recréée{"s" if kept > 1 else ""}.' if kept else ''))
    else:
        messages.info(request, 'Aucune carte à créer : toutes sont déjà à jour.')


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def cards(request):
    data = request.POST if request.method == 'POST' else request.GET
    space = open_page(request)
    category = data.get('categorie') or next(key for key in CATEGORIES if allowed(space, key))
    if category not in CATEGORIES:
        raise Http404
    open_page(request, category)
    group = data.get('classe', '') if category == 'eleve' else ''
    if request.method == 'POST':
        if data.get('action') != 'create_cards':
            raise PermissionDenied
        if category != 'eleve':
            people = staff(request, space, category)
        elif group:
            people = class_people(space, group)
        else:
            people = [rules.pupil(student) for student in pupils_of_year(space)]
        try:
            announce(request, *rules.generate(space.school, people, space.session, request.user))
        except ValidationError as error:
            messages.error(request, error.messages[0])
        return redirect(f'{request.path}?categorie={category}' + (f'&classe={group}' if group else ''))

    end, blocked = limit(space)
    query = data.get('q', '').strip()[:100]
    classes = class_table(space, end) if category == 'eleve' else []
    people = None
    if category != 'eleve':
        # Une personne partie ne reste affichée que si sa carte est encore ouverte.
        people = [p for p in staff(request, space, category) if not p.gone or p.card]
        if query:
            people = [p for p in people if query.casefold() in p.name.casefold()]
    elif group:
        people = attach(space.school, class_people(space, group))
    elif query:
        people = attach(space.school, [rules.pupil(s) for s in pupils_of_year(space).filter(
            Q(admission_student__name__icontains=query) | Q(registration_number__iexact=query)).order_by(
                'admission_student__name', 'pk')[:SEARCH_LIMIT]])
    if people is not None:
        describe(people, end)
        summary = totals(people)
    else:
        summary = {key: sum(row[key] for row in classes) for key in ('total', 'ready', 'missing', 'photo')}
    current = next((row for row in classes if row['key'] == group), None)
    batch = people is not None and not query
    return render(request, 'school_modules/cartes/liste.html', {
        'space': space, 'category': category, 'people': people, 'classes': classes, 'group': current, 'query': query,
        'tabs': [(key, label) for key, label in CATEGORIES.items() if allowed(space, key)],
        'title': current['name'] if current else CATEGORIES[category], 'summary': summary, 'blocked': blocked,
        'can_make': space.can_create and not blocked and not query, 'batch': batch,
        'lots': lots(summary['ready']) if batch else [], 'fresh_lots': lots(summary['fresh']) if batch else [],
        'contact': any(contact(space.school)), 'controls': rules.controls(space),
        'hidden_files': category != 'eleve' and not rules.sees_pay_files(request),
    })


def lots(count):
    """[(numéro, « 1 à 100 »)] : un seul élément si tout tient dans un fichier."""
    return [(first // LOT + 1, f'{first + 1} à {min(first + LOT, count)}') for first in range(0, count, LOT)]


def load_person(request, kind, pk):
    if kind not in HOLDERS:
        raise Http404
    space = open_page(request, 'eleve' if kind == 'student' else 'personnel')
    if kind == 'student':
        # Un élève sorti garde sa page : l'historique de ses cartes reste consultable.
        student = selected(space.students.select_related('extended_profile'), str(pk)) if space.students.filter(
            pk=pk).exists() else former_student(space, pk)
        return space, attach(space.school, [rules.pupil(student)])[0]
    person = next((p for p in staff(request, space) if pk in p.ids.get(kind, ())), None)
    if not person:
        raise Http404
    return space, person


def former_student(space, pk):
    from django_school_management.students.models import Student
    return selected(Student._base_manager.filter(
        pk__in=AccessCard.objects.filter(institute=space.school).values('student'),
        admission_student__choosen_department__institute=space.school,
    ).select_related('admission_student__choosen_department', 'extended_profile'), str(pk))


class ChipForm(forms.Form):
    rfid = forms.RegexField(r'^[0-9A-Fa-f:]{4,32}$', label='Numéro de puce', required=False, max_length=32,
                            error_messages={'invalid': 'De 4 à 32 chiffres ou lettres de A à F, comme affiché par le lecteur.'},
                            help_text='Cliquez dans la case, puis passez la carte sur un lecteur USB. Laissez vide pour retirer la puce.')

    def __init__(self, *args, school, person, **kwargs):
        super().__init__(*args, **kwargs)
        self.school, self.person = school, person

    def clean_rfid(self):
        value = self.cleaned_data['rfid'].replace(':', '').upper()
        if value and AccessCard.objects.filter(institute=self.school, status='active', rfid=value).exclude(
                pk=self.person.card.pk).exists():
            raise ValidationError('Cette puce est déjà sur une autre carte ouverte.')
        return value


def act(request, space, person):
    """Appliquer une action de la fiche. Renvoie le formulaire de puce s'il est refusé."""
    action, school, card = request.POST.get('action'), space.school, person.card
    if action == 'create_card':
        announce(request, *rules.generate(school, [person], space.session, request.user))
    elif action == 'edit_replace':
        new = rules.replace(school, person, space.session, request.user)
        messages.success(request, f'Nouvelle carte {new.number}. L’ancienne ne passe plus. Imprimez la nouvelle.')
    elif action in ('edit_lost', 'edit_cancel', 'edit_chip'):
        with transaction.atomic():
            rules.lock(school)
            card = AccessCard.objects.filter(person.match(), institute=school, status='active').filter(
                pk=request.POST.get('carte') if str(request.POST.get('carte')).isdecimal() else None).first()
            if not card:
                raise ValidationError('Cette carte a déjà été fermée. Rechargez la page.')
            if action == 'edit_chip':
                person.card = card
                form = ChipForm(request.POST, school=school, person=person)
                if not form.is_valid():
                    return form
                card.rfid = form.cleaned_data['rfid']
                card.save(update_fields=['rfid', 'modified'])
                messages.success(request, 'Puce enregistrée.' if card.rfid else 'Puce retirée.')
            elif action == 'edit_lost':
                rules.close(card, 'lost', 'Déclarée perdue')
                messages.success(request, f'Carte {card.number} bloquée. Créez une nouvelle carte si besoin.')
            else:
                reason = ' '.join(request.POST.get('reason', '').split())
                if not reason:
                    raise ValidationError('Indiquez le motif de l’annulation.')
                rules.close(card, 'revoked', 'Annulée : ' + reason)
                messages.success(request, f'Carte {card.number} annulée.')
    elif action == 'edit_photo' and person.category != 'eleve':
        if not request.FILES.get('photo'):
            raise ValidationError('Choisissez une photo.')
        image = rules.thumbnail(portrait(request.FILES['photo'], '').read(), (440, 560))
        with transaction.atomic():
            rules.lock(school)
            CardPhoto.objects.filter(person.match(), institute=school).delete()
            kind, pk = person.holder
            CardPhoto.objects.create(institute=school, image=image, **{kind + '_id': pk})
        messages.success(request, 'Photo enregistrée. Imprimez de nouveau la carte si elle l’était déjà.')
    else:
        raise PermissionDenied


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def card_person(request, kind, pk):
    space, person = load_person(request, kind, pk)
    chip = None
    if request.method == 'POST':
        try:
            chip = act(request, space, person)
        except ValidationError as error:
            messages.error(request, error.messages[0])
        if not chip:
            return redirect(request.path)
    end, blocked = limit(space)
    describe([person], end)
    hidden = person.category == 'eleve' and 'photos' in space.denied
    photo = None if hidden else rules.load_photos(space.school, [person]).get(person.key)
    return render(request, 'school_modules/cartes/personne.html', {
        'space': space, 'person': person, 'card': person.card, 'blocked': blocked, 'photo': data_url(photo),
        'history': AccessCard.objects.filter(person.match(), institute=space.school).select_related('issued_by'),
        'chip': chip or (ChipForm(initial={'rfid': person.card.rfid}, school=space.school, person=person)
                         if person.card else None),
        'can_make': space.can_create and not blocked and not person.gone, 'title': person.name,
        'photo_page': rules.manages_students(space) and space.management and 'photos' not in space.denied,
    })


def data_url(image):
    return 'data:image/jpeg;base64,' + b64encode(image).decode() if image else ''


@login_required
@never_cache
@require_safe
def print_cards(request):
    params = request.GET
    kind, _, pk = params.get('personne', '').partition('-')
    if kind:
        if not pk.isdecimal() or len(pk) > 18:
            raise Http404
        space, person = load_person(request, kind, int(pk))
        people, name = [person], person.card.number if person.card else ''
    else:
        category = params.get('categorie', 'eleve')
        space = open_page(request, category)
        if category == 'eleve':
            people = attach(space.school, class_people(space, params.get('classe', '')))
        else:
            people = staff(request, space, category)
        name = category
    if not space.can_print:
        raise PermissionDenied
    end, blocked = limit(space)
    people = [p for p in describe(people, end) if p.ready]
    if params.get('etat') == 'nouvelles':
        people = [p for p in people if not p.card.printed_at]
    lot = params.get('lot', '1')
    lot = int(lot) if lot.isdecimal() and 0 < len(lot) < 5 else 1
    people = people[max(lot - 1, 0) * LOT:max(lot, 1) * LOT]
    if not people:
        messages.info(request, blocked or 'Aucune carte à imprimer. Créez d’abord les cartes manquantes.')
        return redirect('school_modules:cartes')
    hidden = 'photos' in space.denied
    pdf = document(space.school, people, {} if hidden else rules.load_photos(space.school, people), space.session,
                   sheet=params.get('format') == 'a4')
    AccessCard.objects.filter(pk__in=[p.card.pk for p in people]).update(printed_at=timezone.now())
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="cartes-{name}.pdf"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def entrance(request):
    """Contrôle à l'entrée. La lecture se fait sur l'appareil, l'image de la caméra n'est jamais envoyée."""
    space = workspace(request)
    if not rules.controls(space):
        raise PermissionDenied
    if request.method == 'POST':
        direction = request.POST.get('sens', '')
        if direction not in ('', 'in', 'out'):
            return JsonResponse({'accepted': False, 'reason': 'Sens inconnu'}, status=400)
        found = rules.check_in(space.school, request.POST.get('code', ''), direction, request.user)
        person = found.pop('person', None)
        if person:
            photo = rules.load_photos(space.school, [person], (220, 280)).get(person.key)
            found.update(name=person.name, label=person.label, category=rules.ONE[person.category],
                         photo=data_url(photo))
        if 'at' in found:
            found['at'] = timezone.localtime(found['at']).strftime('%H:%M')
        return JsonResponse(found)
    response = render(request, 'school_modules/cartes/controle.html', {
        'space': space, 'cards_page': rules.manages_students(space)})
    response['Permissions-Policy'] = 'camera=(self), microphone=(), geolocation=()'
    return response
