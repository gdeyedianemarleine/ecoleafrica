"""Conseils de classe : préparation, distinctions, procès-verbal, signature et réouverture tracées."""
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from django_school_management.academics.models import AcademicSession
from django_school_management.institute.models import InstituteProfile
from .bulletins import annual_cards, cards_for, class_label, school_roster
from .conseil_models import ClassCouncil, CouncilEvent, CouncilSettings
from .disciplines import compact, identify
from .models import TRIMESTRE_CHOICES
from .planning import for_class, school_assignments
from .rapports_officiels import MODEL_NOTE, class_groups, ratio, report_space
from .teaching_rules import current_principals

DISTINCTIONS = {'tableau_honneur': 'Tableau d’honneur', 'encouragements': 'Encouragements',
                'felicitations': 'Félicitations'}
# Circulaire n°0333 du 02/09/2025 : pas de distinction si la note de conduite est inférieure ou égale à 10.
CONDUCT_LIMIT = Decimal(10)
LANGUAGES = {110, 111}  # Allemand, Espagnol : attendues seulement des élèves qui les ont choisies


class ThresholdForm(forms.ModelForm):
    class Meta:
        model = CouncilSettings
        fields = tuple(DISTINCTIONS)
        widgets = {key: forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': 0, 'max': 20})
                   for key in DISTINCTIONS}


class CouncilForm(forms.ModelForm):
    class Meta:
        model = ClassCouncil
        fields = ('held_on', 'president', 'secretary', 'present', 'absent', 'observations', 'decisions')
        widgets = {
            'held_on': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d'),
            **{key: forms.TextInput(attrs={'class': 'form-control'}) for key in ('president', 'secretary')},
            **{key: forms.Textarea(attrs={'class': 'form-control', 'rows': 4})
               for key in ('present', 'absent', 'observations', 'decisions')},
        }
        help_texts = {'present': 'Une personne par ligne, avec sa fonction.'}

    def clean_held_on(self):
        day = self.cleaned_data['held_on']
        if day and day > timezone.localdate():
            raise ValidationError('La date du conseil ne peut pas être dans le futur.')
        if day and not self.instance.ac_session.year <= day.year <= self.instance.ac_session.year + 1:
            raise ValidationError('Cette date n’appartient pas à l’année scolaire du conseil.')
        return day


def thresholds(school):
    row = CouncilSettings.objects.filter(institute=school).first()
    return {key: getattr(row, key) if row else None for key in DISTINCTIONS}


def refusal(card, key, limits):
    """Motif qui interdit une distinction, ou texte vide."""
    if card['average'] is None:
        return 'élève non classé'
    if card['conduct_score'] is None:
        return 'note de conduite manquante'
    if card['conduct_score'] <= CONDUCT_LIMIT:
        return 'conduite inférieure ou égale à 10 (circulaire n°0333 du 02/09/2025)'
    if limits[key] is not None and card['average'] < limits[key]:
        return 'moyenne inférieure au seuil de l’école'
    return ''


def proposal(card, limits):
    """Distinction au seuil le plus élevé parmi ceux que l'élève atteint."""
    open_to = [key for key, limit in limits.items() if limit is not None and not refusal(card, key, limits)]
    return max(open_to, key=lambda key: limits[key], default='')


def honoured(space, cards, term):
    """Élèves du tableau d'honneur à imprimer : décision signée du conseil, sinon seuil de l'école."""
    first = cards[0]['student']
    council = ClassCouncil.objects.filter(
        institute=space.school, ac_session_id=first.ac_session_id, term=term, section=first.section,
        department_id=first.admission_student.choosen_department_id, signed_at__isnull=False).first()
    if council:
        kept = {p['id'] for p in council.minutes['pupils'] if p['distinction']}
        return [card for card in cards if card['student'].pk in kept]
    limits = thresholds(space.school)
    if limits['tableau_honneur'] is None:
        raise ValidationError('Réglez d’abord le seuil du tableau d’honneur dans Rapports de l’établissement, '
                              'Conseils de classe.')
    return [card for card in cards if not refusal(card, 'tableau_honneur', limits)]


def missing_marks(space, students, cards):
    """Matières enseignées dans la classe, ou déjà notées, dans lesquelles il manque des notes."""
    department = students[0].admission_student.choosen_department
    subjects = {a.subject_id: a.subject.name for a in for_class(school_assignments(space.school), department).filter(
        Q(semester=None) | Q(semester__number=cards['term']))}
    marked = {}
    for card in cards['items']:
        marked[card['student'].pk] = {r.subject_id for r in card['results']}
        subjects.update({r.subject_id: r.subject.name for r in card['results']})
    rows = []
    for pk, name in sorted(subjects.items(), key=lambda item: item[1].casefold()):
        entry = identify(name)
        if entry and entry.name == 'Conduite':
            continue
        expected = students
        if entry and entry.code in LANGUAGES:
            expected = [s for s in students
                        if compact(getattr(getattr(s, 'extended_profile', None), 'lv2', '')) == compact(entry.name)]
        absent = [s.admission_student.name for s in expected if pk not in marked[s.pk]]
        if absent:
            rows.append(dict(subject=name, count=len(absent), all=len(absent) == len(expected), names=absent))
    return rows


def number(value):
    return None if value is None else f'{Decimal(value):.2f}'.replace('.', ',')


def summarize(cards):
    marks = [c['average'] for c in cards if c['average'] is not None]
    high, low = sum(m >= 10 for m in marks), sum(m < Decimal('8.5') for m in marks)
    return dict(size=len(cards), ranked=len(marks), unranked=len(cards) - len(marks), high=high,
                middle=len(marks) - high - low, low=low, rate=number(ratio(high, len(marks))),
                mean=number(cards[0]['mean']), best=number(max(marks, default=None)), worst=number(min(marks, default=None)),
                hours=sum(c['absence_hours'] or 0 for c in cards))


def prepare(space, students, council):
    """Tout ce que le conseil examine, calculé avec les fonctions des bulletins."""
    term = council.term
    terms = [cards_for(space, students, n) for n in range(1, term + 1)]
    cards, limits = terms[-1], thresholds(space.school)
    annual = {c['student'].pk: c for c in annual_cards(space, students, terms)} if term == 3 else {}
    before = {c['student'].pk: c['average'] for c in terms[-2]} if term > 1 else {}
    pupils = []
    for card in cards:
        student = card['student']
        saved = council.pupils.get(str(student.pk), {})
        year = annual.get(student.pk)
        pupils.append(dict(
            id=student.pk, name=student.admission_student.name, matricule=student.registration_number or '',
            rank=card['rank'], average=card['average'], previous=before.get(student.pk), conduct=card['conduct_score'],
            hours=card['absence_hours'], annual=year and year['average'], decision=year['decision'] if year else '',
            proposed=proposal(card, limits), distinction=saved.get('distinction', ''), remark=saved.get('remark', ''),
            blocked=refusal(card, 'tableau_honneur', dict.fromkeys(DISTINCTIONS)),
            weak=[f'{r.subject.name} ({number(r.score_20)})' for r in card['results'] if r.score_20 < 10], card=card))
    return dict(cards=cards, limits=limits, pupils=pupils, summary=summarize(cards),
                missing=missing_marks(space, students, dict(term=term, items=cards)),
                no_conduct=[p['name'] for p in pupils if p['conduct'] is None],
                struggling=sorted((p for p in pupils if p['average'] is not None and p['average'] < 10),
                                  key=lambda p: p['average']))


def freeze(council, data):
    """Contenu du procès-verbal, lisible sans relire les notes."""
    pupils = sorted(data['pupils'], key=lambda p: (p['rank'] is None, p['rank'] or 0, p['name'].casefold()))
    return dict(
        school=council.institute.name, classroom=class_label(council.department.name, council.section),
        year=str(council.ac_session), term=council.term, period=council.get_term_display(),
        held_on=council.held_on.strftime('%d/%m/%Y') if council.held_on else '',
        **{key: getattr(council, key) for key in ('president', 'secretary', 'present', 'absent', 'observations', 'decisions')},
        summary=data['summary'], no_conduct=len(data['no_conduct']),
        missing=[dict(subject=m['subject'], count=m['count']) for m in data['missing']],
        pupils=[dict(id=p['id'], name=p['name'], matricule=p['matricule'], rank=p['rank'], average=number(p['average']),
                     conduct=number(p['conduct']), hours=p['hours'], annual=number(p['annual']), decision=p['decision'],
                     distinction=DISTINCTIONS.get(p['distinction'], ''), remark=p['remark']) for p in pupils])


def council_years(space, params):
    """Années des élèves, complétées par celles qui ont un procès-verbal et que l'agent peut consulter."""
    years, year, students = school_roster(space, params)
    if 'archives' not in space.denied:
        known = {item.pk for item in years}
        for item in AcademicSession.objects.filter(classcouncil__institute=space.school).exclude(pk__in=known).distinct():
            if not space.permissions or str(item) in (space.permissions.archive_sessions or []):
                years.append(item)
        years.sort(key=lambda item: -item.year)
        year = year or next((item.pk for item in years if str(item.pk) == params.get('year')), None)
    return years, year, students


def councils_of(space, params):
    """Procès-verbaux de l'école dans les années ouvertes à l'agent."""
    years, _, _ = council_years(space, params)
    return ClassCouncil.objects.filter(institute=space.school, ac_session__in=years).select_related(
        'department', 'ac_session', 'institute', 'signed_by')


@login_required
@never_cache
def conseils_classe(request):
    space = report_space(request)
    may_set = space.management and space.can_edit
    form = ThresholdForm(request.POST if request.method == 'POST' else None,
                         instance=CouncilSettings.objects.filter(institute=space.school).first()
                         or CouncilSettings(institute=space.school))
    for item in form.fields.values():
        item.disabled = not may_set
    if request.method == 'POST':
        if not may_set:
            raise PermissionDenied
        if form.is_valid():
            row = form.save(commit=False)
            row.updated_by = request.user
            row.save()
            messages.success(request, 'Seuils des distinctions enregistrés.')
            return redirect('school_modules:conseils_classe')
    years, year, students = council_years(space, request.GET)
    rows = {}
    for group in class_groups(students):
        rows[group.key] = dict(name=group.name, size=len(group.students), key=group.key, councils={})
    for council in councils_of(space, request.GET).filter(ac_session_id=year):
        key = f'{council.department_id}:{council.section}'
        row = rows.setdefault(key, dict(name=class_label(council.department.name, council.section), size=0, key=key, councils={}))
        row['councils'][council.term] = council
    for row in rows.values():
        row['terms'] = [(n, label, row['councils'].get(n)) for n, label in TRIMESTRE_CHOICES]
    return render(request, 'school_modules/rapports/conseils.html', dict(
        space=space, form=form, may_set=may_set, years=years, year=year, rows=list(rows.values()),
        terms=TRIMESTRE_CHOICES, model_note=MODEL_NOTE, closed=past(space, year)))


PAST = 'Cette année scolaire est terminée : ses conseils de classe se consultent sans modification.'


def past(space, session_id):
    """Les élèves réinscrits ont quitté la classe : rouvrir un ancien conseil fausserait ses moyennes."""
    return bool(space.session and AcademicSession.objects.filter(
        pk=session_id, year__lt=space.session.year).exists())


def find_class(space, params):
    """Classe et trimestre demandés, retrouvés parmi les élèves que l'agent peut voir."""
    _, year, students = school_roster(space, params)
    group = next((g for g in class_groups(students) if g.key == params.get('classe')), None)
    if not year or not group or params.get('trimestre') not in ('1', '2', '3'):
        raise Http404
    department, section = group.key.split(':', 1)
    lookup = dict(institute=space.school, ac_session_id=year, department_id=int(department), section=section,
                  term=int(params['trimestre']))
    return group, lookup


def suggested_people(space, group):
    """Professeurs et professeur principal de la classe, à confirmer par l'agent."""
    department = group.students[0].admission_student.choosen_department
    people = {}
    for item in for_class(school_assignments(space.school), department):
        people.setdefault(item.teacher.name, []).append(item.subject.name)
    chiefs = set(current_principals(space.school).filter(
        department=department, classe_indice__in=['', group.students[0].section]).values_list('teacher__name', flat=True))
    return '\n'.join(f'{name}, {", ".join(dict.fromkeys(subjects))}' + (' (professeur principal)' if name in chiefs else '')
                     for name, subjects in people.items())


def read_pupils(post, data):
    """Distinctions et observations saisies. Une distinction interdite bloque l'enregistrement."""
    values, errors = {}, []
    for pupil in data['pupils']:
        key, remark = post.get(f'd_{pupil["id"]}', ''), post.get(f'o_{pupil["id"]}', '').strip()
        pupil['distinction'], pupil['remark'] = key if key in DISTINCTIONS else '', remark[:300]
        if key and key not in DISTINCTIONS:
            errors.append(f'{pupil["name"]} : distinction inconnue.')
        elif key and (reason := refusal(pupil['card'], key, data['limits'])):
            errors.append(f'{pupil["name"]} : {DISTINCTIONS[key]} impossible, {reason}.')
        if len(remark) > 300:
            errors.append(f'{pupil["name"]} : observation limitée à 300 caractères.')
        if key or remark:
            values[str(pupil['id'])] = dict(distinction=pupil['distinction'], remark=pupil['remark'])
    return values, errors


def signing_errors(council, data):
    errors = [f'Renseignez « {council._meta.get_field(key).verbose_name} » avant de signer.'
              for key in ('held_on', 'president', 'secretary', 'present') if not getattr(council, key)]
    if not data['summary']['ranked']:
        errors.append('Aucune moyenne n’est calculée pour cette classe : le procès-verbal ne peut pas être signé.')
    return errors


def full_name(user):
    return user.get_full_name() or user.username


@login_required
@never_cache
def conseil_classe(request):
    space = report_space(request)
    if not request.GET.get('classe'):
        return redirect('school_modules:conseils_classe')
    group, lookup = find_class(space, request.GET)
    may_sign = space.can_edit and space.allows('notes', 'validate')
    with transaction.atomic():
        if request.method == 'POST':
            if not space.can_edit:
                raise PermissionDenied
            # Verrou commun : deux agents ne peuvent ni créer deux fiches, ni écrire après la signature.
            InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
        council = ClassCouncil.objects.filter(**lookup).first() or ClassCouncil(
            **lookup, present=suggested_people(space, group), secretary=full_name(request.user))
        if council.signed_at:
            if request.method == 'POST':
                messages.error(request, 'Ce procès-verbal est signé et verrouillé. Rouvrez-le avant toute modification.')
            return redirect('school_modules:conseil_pv', council.pk)
        if past(space, lookup['ac_session_id']):
            messages.error(request, PAST)
            return redirect(f'{reverse("school_modules:conseils_classe")}?year={lookup["ac_session_id"]}')
        try:
            data = prepare(space, group.students, council)
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return redirect('school_modules:conseils_classe')
        form = CouncilForm(request.POST if request.method == 'POST' else None, instance=council)
        errors = []
        if request.method == 'POST':
            signing = request.POST.get('action') == 'sign'
            if signing and not may_sign:
                raise PermissionDenied
            values, errors = read_pupils(request.POST, data)
            if form.is_valid() and not errors:
                council = form.save(commit=False)
                council.pupils, council.updated_by = values, request.user
                errors = signing_errors(council, data) if signing else []
                if not errors:
                    if signing:
                        council.minutes = freeze(council, data)
                        council.signed_at, council.signed_by = timezone.now(), request.user
                    council.save()
                    if signing:
                        CouncilEvent.objects.create(council=council, action='signed', user=request.user,
                                                    author=full_name(request.user), minutes=council.minutes)
                        messages.success(request, 'Procès-verbal signé et verrouillé.')
                        return redirect('school_modules:conseil_pv', council.pk)
                    messages.success(request, 'Conseil de classe enregistré.')
                    return redirect(f'{reverse("school_modules:conseil_classe")}?{request.GET.urlencode()}')
    return render(request, 'school_modules/rapports/conseil.html', dict(
        space=space, group=group, council=council, form=form, errors=errors, may_sign=may_sign, **data,
        distinctions=DISTINCTIONS.items(), no_limits=not any(v is not None for v in data['limits'].values()),
        model_note=MODEL_NOTE), status=400 if errors or form.errors else 200)


def class_of(space, council):
    _, _, students = school_roster(space, {'year': str(council.ac_session_id)})
    return next((g for g in class_groups(students) if g.key == f'{council.department_id}:{council.section}'), None)


@login_required
@never_cache
def conseil_pv(request, pk):
    """Procès-verbal imprimable. Signé : la copie figée. Sinon : un projet signalé comme tel."""
    space = report_space(request)
    council = get_object_or_404(councils_of(space, request.GET), pk=pk)
    if request.method == 'POST':
        if not space.management or not space.can_edit:
            raise PermissionDenied
        if past(space, council.ac_session_id):
            messages.error(request, PAST)
            return redirect('school_modules:conseil_pv', pk)
        reason = request.POST.get('reason', '').strip()[:300]
        if not reason:
            messages.error(request, 'Indiquez le motif de la réouverture.')
            return redirect('school_modules:conseil_pv', pk)
        if not class_of(space, council):
            messages.error(request, 'Cette classe n’a plus d’élève pour cette année : le procès-verbal reste signé.')
            return redirect('school_modules:conseil_pv', pk)
        with transaction.atomic():
            council = ClassCouncil.objects.select_for_update().get(pk=council.pk)
            if council.signed_at:
                council.signed_at = council.signed_by = council.minutes = None
                council.save()
                CouncilEvent.objects.create(council=council, action='reopened', user=request.user,
                                            author=full_name(request.user), reason=reason)
                messages.success(request, 'Procès-verbal rouvert. La version signée reste dans l’historique.')
        return redirect('school_modules:conseil_pv', pk)
    events = list(council.events.all())
    minutes = council.minutes
    old = request.GET.get('version', '')
    if old:
        event = next((e for e in events if str(e.pk) == old and e.minutes), None)
        if not event:
            raise Http404
        minutes = event.minutes
    if not minutes:
        group = class_of(space, council)
        if not group:
            raise Http404
        try:
            minutes = freeze(council, prepare(space, group.students, council))
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return redirect('school_modules:conseils_classe')
    signature = next((e for e in reversed(events) if e.action == 'signed'
                      and (str(e.pk) == old if old else council.signed_at)), None)
    return render(request, 'school_modules/rapports/pv.html', dict(
        space=space, council=council, pv=minutes, events=events, signature=signature, old=bool(old),
        may_reopen=not past(space, council.ac_session_id) and space.management and space.can_edit and council.signed_at and not old, model_note=MODEL_NOTE,
        distinctions=[(label, [p for p in minutes['pupils'] if p['distinction'] == label]) for label in DISTINCTIONS.values()]))
