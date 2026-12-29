"""Écoles primaires et préscolaires : compositions, moyenne annuelle, CEPE et bilans sans note."""
from collections import defaultdict
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from django_school_management.students.models import EnrollmentDocument, Student
from .bulletins import ranks, rounded
from .models import AnnualAcademicResult
from .planning import selected
from .primaire_models import (
    PASSAGE, PERIODS, CepeFile, Composition, CompositionMark, CompositionSubject, PrimarySubject,
)
from .school_setup import CYCLES
from .teaching_rules import current_principals
from .workspace import workspace

PRESCHOOL, PRIMARY = CYCLES['Préscolaire'], CYCLES['Primaire']
LEVELS = [*PRESCHOOL, *PRIMARY]

# Disciplines du régime pédagogique 2026-2027, circulaire n°3033/MENAET/DPFC du 11/09/2026.
# Les séances de soutien, de remédiation et d'autonomie ne sont pas des matières distinctes.
# La circulaire ne fixe aucun barème de composition : l'école le renseigne.
_CE = {
    'Français': ('Lecture', 'Vocabulaire', 'Orthographe', 'Grammaire', 'Conjugaison', 'Expression orale',
                 'Expression écrite', 'Dictée', 'Écriture', 'Poésie'),
    'Maths et sciences': ('Mathématiques', 'Sciences et technologie'),
    'Autres': ('AEC / EDHC', 'EPS', 'Chant', 'Histoire-Géographie', 'Activités coopératives'),
}
PROGRAMME = {
    'CP': {
        'Français': ('Lecture', 'Expression orale', 'Expression écrite', 'Poésie', 'Écriture', 'Dictée'),
        'Mathématiques': ('Mathématiques',),
        'Autres': ('EDHC', 'AEC', 'EPS', 'Chant', 'Activités coopératives'),
    },
    'CE': _CE,
    'CM': {
        'Français': tuple(name for name in _CE['Français'] if name != 'Écriture'),
        'Maths et sciences': _CE['Maths et sciences'],
        'Autres': ('EDHC', 'AEC', 'EPS', 'Chant', 'Histoire-Géographie', 'Activités coopératives'),
    },
}
# Format des épreuves du CEPE publié par la DPFC (« Format enseignement primaire », structure de 2014-2015).
CEPE_SCALE = (('Exploitation de texte', 50), ('Expression écrite', 20), ('Mathématiques', 50),
              ('Éveil au milieu : histoire-géographie 10, EDHC 10, sciences 30', 50))
PASS_MARK = 5  # MGA sur 10, circulaire n°3027/MENAET/DPFC du 11/09/2026
CELLS = 900  # Django refuse les formulaires de plus de 1 000 champs.


def is_lead(space):
    """Direction des études comprise ; un enseignant ne voit que ses classes."""
    return bool(space.can_grade and space.role != 'teacher')


def _roster(space):
    return space.limit(Student.objects.filter(
        admission_student__choosen_department__institute=space.school, ac_session=space.session,
        is_dropped=False, is_alumni=False,
    ))


def _find_classes(space):
    from .views_stats_inscription import _division

    if not space.school or not space.session or not space.can_grade:
        return {}
    found = {}
    department = 'admission_student__choosen_department'
    for pk, name, label, index in _roster(space).order_by().values_list(
            department, department + '__name', 'extended_profile__niveau_label',
            'extended_profile__classe_indice').distinct():
        level, division = _division(name, SimpleNamespace(niveau_label=label or '', classe_indice=index or ''))
        if level not in LEVELS:
            continue
        # Une division déjà nommée « CM2 A » ne se subdivise pas.
        shared = ' '.join(name.split(' · ')[0].split()).casefold() == level.casefold()
        index = (index or '') if shared else ''
        key = f'{pk}:{index}'
        found[key] = SimpleNamespace(key=key, department_id=pk, index=index, shared=shared, level=level,
                                     label=division, preschool=level in PRESCHOOL, teacher='')
    mine = set(space.teachers.values_list('pk', flat=True)) if space.role == 'teacher' else None
    assigned = set()
    if mine is not None:
        for dept, batch_dept in space.assignments.filter(
                Q(batch=None) | Q(batch__year=space.session)).values_list('department_id', 'batch__department_id'):
            assigned.add(dept or batch_dept)
    principals = {(d, i): (pk, name) for d, i, pk, name in current_principals(space.school).values_list(
        'department_id', 'classe_indice', 'teacher_id', 'teacher__name')}
    for key, item in list(found.items()):
        master = principals.get((item.department_id, item.index)) or principals.get((item.department_id, ''))
        item.teacher = master[1] if master else ''
        # Le maître désigné saisit seul sa classe. Sans désignation, l'affectation suffit.
        if mine is not None and not (master[0] in mine if master else item.department_id in assigned):
            del found[key]
    return dict(sorted(found.items(), key=lambda pair: (LEVELS.index(pair[1].level), pair[1].label)))


def classes(space):
    """Classes de l'année ayant des élèves, limitées à celles que l'utilisateur peut suivre."""
    if not hasattr(space, '_primary_classes'):
        space._primary_classes = _find_classes(space)
    return space._primary_classes


def pupils(space, item):
    students = _roster(space).filter(admission_student__choosen_department_id=item.department_id)
    if item.shared:
        rule = Q(extended_profile__classe_indice=item.index)
        students = students.filter(rule if item.index else rule | Q(extended_profile=None))
    return list(students.select_related('admission_student__choosen_department', 'ac_session', 'extended_profile')
                .order_by('admission_student__name', 'pk'))


def _space(request, lead=False):
    space = workspace(request)
    if not space.school or not space.can_grade or (lead and not is_lead(space)):
        raise PermissionDenied
    return space


def _pick(space, key, levels=LEVELS):
    """Classe demandée, ou la seule possible."""
    options = [item for item in classes(space).values() if item.level in levels]
    if key:
        item = next((item for item in options if item.key == key), None)
        if not item:
            raise Http404
        return options, item
    return options, options[0] if len(options) == 1 else None


def _composition(space, pk):
    composition = selected(Composition.objects.filter(institute=space.school, ac_session=space.session), str(pk))
    item = classes(space).get(f'{composition.department_id}:{composition.class_index}')
    if not item:
        raise Http404
    return composition, item


def scores(compositions, student_ids):
    """Total et moyenne sur 10 par (composition, élève). Une case vide rend le résultat incomplet."""
    subjects, owner = defaultdict(dict), {}
    for pk, composition, scale in CompositionSubject.objects.filter(
            composition__in=compositions, scale__isnull=False).values_list('pk', 'composition_id', 'scale'):
        subjects[composition][pk] = scale
        owner[pk] = composition
    marks = defaultdict(dict)
    for subject, student, score in CompositionMark.objects.filter(
            subject__in=owner, student__in=student_ids).values_list('subject_id', 'student_id', 'score'):
        marks[owner[subject], student][subject] = score
    result = {}
    for composition in compositions:
        for student in student_ids:
            entered = marks[composition.pk, student]
            line = dict(state='absent', total=None, scale=None, average=None)
            if entered and len(entered) < len(subjects[composition.pk]):
                line['state'] = 'incomplet'
            elif entered:
                counted = {pk: score for pk, score in entered.items() if score is not None}
                scale = sum(subjects[composition.pk][pk] for pk in counted)
                line['state'] = 'complet' if scale else 'dispense'
                if scale:
                    total = sum(counted.values(), Decimal(0))
                    line.update(total=total, scale=scale, average=rounded(total * 10 / scale))
            result[composition.pk, student] = line
    return result


def class_results(composition):
    """Moyenne, rang et moyenne de classe parmi les élèves actifs ayant composé."""
    ids = list(Student.objects.filter(composition_marks__subject__composition=composition, is_dropped=False,
                                      is_alumni=False).order_by().values_list('pk', flat=True).distinct())
    lines = scores([composition], ids)
    averages = {pk: lines[composition.pk, pk]['average'] for pk in ids
                if lines[composition.pk, pk]['average'] is not None}
    order = ranks(averages)
    mean = rounded(sum(averages.values()) / len(averages)) if averages else None
    return {pk: dict(lines[composition.pk, pk], rank=order.get(pk), ranked=len(order), mean=mean) for pk in ids}


EMPTY = dict(state='absent', total=None, scale=None, average=None, rank=None, ranked=0, mean=None)


def _back(name, **params):
    return redirect(reverse('school_modules:' + name) + '?' + urlencode(params))


@login_required
@never_cache
def compositions(request):
    space = _space(request)
    options, item = _pick(space, request.POST.get('classe') or request.GET.get('classe'))
    periods = [p for p in PERIODS if not (item and item.preschool and p[0] == PASSAGE)]
    if request.method == 'POST':
        if not item or request.POST.get('action') != 'create':
            raise Http404
        try:
            period = forms.TypedChoiceField(choices=periods, coerce=int).clean(request.POST.get('period', ''))
            held_on = forms.DateField(input_formats=['%Y-%m-%d']).clean(request.POST.get('held_on', ''))
            if held_on.year not in (space.session.year, space.session.year + 1):
                raise ValidationError('La date doit appartenir à l’année scolaire en cours.')
            subjects = PrimarySubject.objects.filter(institute=space.school, level=item.level)
            subjects = list(subjects if item.preschool else subjects.filter(scale__isnull=False))
            if not subjects:
                raise ValidationError(
                    f'Aucun domaine n’est défini en {item.level}. La direction doit d’abord les renseigner.'
                    if item.preschool else
                    f'Aucune matière n’a de barème en {item.level}. La direction doit d’abord le renseigner.')
            with transaction.atomic():
                composition, created = Composition.objects.get_or_create(
                    institute=space.school, ac_session=space.session, department_id=item.department_id,
                    class_index=item.index, period=period,
                    defaults=dict(level=item.level, held_on=held_on, recorded_by=request.user))
                if not created:
                    raise ValidationError('Cette classe a déjà une saisie pour cette période. Ouvrez-la dans la liste.')
                CompositionSubject.objects.bulk_create([CompositionSubject(
                    composition=composition, domain=s.domain, name=s.name, scale=None if item.preschool else s.scale,
                    position=n) for n, s in enumerate(subjects)])
        except ValidationError as error:
            messages.error(request, error.messages[0])
            return _back('primaire_compositions', classe=item.key)
        return redirect('school_modules:primaire_composition', composition.pk)
    rows = []
    if item:
        size = len(pupils(space, item))
        found = Composition.objects.filter(
            institute=space.school, ac_session=space.session, department_id=item.department_id, class_index=item.index)
        entered = dict(CompositionMark.objects.filter(subject__composition__in=found, student__is_dropped=False)
                       .order_by().values_list('subject__composition').annotate(n=Count('student', distinct=True)))
        rows = [dict(composition=c, entered=entered.get(c.pk, 0)) for c in found]
        used = {c.period for c in found}
        periods = [p for p in periods if p[0] not in used]
        return render(request, 'school_modules/primaire/compositions.html', dict(
            space=space, options=options, item=item, rows=rows, size=size, periods=periods,
            today=timezone.localdate().isoformat(), lead=is_lead(space)))
    return render(request, 'school_modules/primaire/compositions.html', dict(
        space=space, options=options, lead=is_lead(space)))


def _clean_mark(raw, subject, preschool):
    """Valeurs à enregistrer. « D » : élève dispensé, matière retirée de son total."""
    if preschool:
        if len(raw) > 300:
            raise ValidationError('L’appréciation est limitée à 300 caractères.')
        return dict(score=None, comment=raw)
    if raw.upper() == 'D':
        return dict(score=None, comment='')
    try:
        score = forms.DecimalField(min_value=0, max_value=subject.scale, max_digits=5, decimal_places=2).clean(
            raw.replace(',', '.'))
    except ValidationError:
        raise ValidationError(f'{subject.name} : saisissez une note de 0 à {subject.scale}, ou D pour dispensé.')
    return dict(score=score, comment='')


def _display(mark, preschool):
    if not mark:
        return ''
    if preschool:
        return mark.comment
    return 'D' if mark.score is None else f'{mark.score.normalize():f}'.replace('.', ',')


@login_required
@never_cache
def composition(request, pk):
    space = _space(request)
    composition, item = _composition(space, pk)
    action = request.POST.get('action')
    if request.method == 'POST' and action != 'save':
        return _change_state(request, space, composition, item, action)
    students = pupils(space, item)
    subjects = list(composition.subjects.all())
    columns = subjects
    choice = request.POST.get('matiere') or request.GET.get('matiere')
    if choice:
        columns = [s for s in subjects if str(s.pk) == choice]
        if not columns:
            raise Http404
    elif len(students) * len(subjects) > CELLS:
        columns = subjects[:1]
    writable = space.can_edit and not composition.published_at
    error, typed = '', {}
    if request.method == 'POST':
        if not space.can_edit:
            raise PermissionDenied
        try:
            with transaction.atomic():
                locked = Composition.objects.select_for_update().get(pk=composition.pk)
                if request.POST.get('revision') != locked.modified.isoformat() or locked.published_at:
                    raise ValidationError('Cette saisie a changé entre-temps. Vérifiez les valeurs avant de réessayer.')
                saved = _save_grid(request, students, columns, composition.preschool, typed)
                locked.save()
            messages.success(request, f'{saved} valeur(s) enregistrée(s).' if saved else 'Aucune modification à enregistrer.')
            address = reverse('school_modules:primaire_composition', args=[composition.pk])
            return redirect(address + (f'?matiere={choice}' if choice else ''))
        except ValidationError as failure:
            error = ' '.join(failure.messages[:3])
            composition.refresh_from_db()
    marks = {(m.subject_id, m.student_id): m for m in CompositionMark.objects.filter(
        subject__in=columns, student__in=students)}
    results = {} if composition.preschool else class_results(composition)
    rows = []
    for student in students:
        cells = []
        for subject in columns:
            name = f'note_{student.pk}_{subject.pk}'
            cells.append(dict(name=name, subject=subject, bad=name in typed.get('errors', ()),
                              value=typed.get(name, _display(marks.get((subject.pk, student.pk)), composition.preschool))))
        rows.append(dict(student=student, cells=cells, result=results.get(student.pk, EMPTY)))
    return render(request, 'school_modules/primaire/composition.html', dict(
        space=space, item=item, composition=composition, subjects=subjects, columns=columns, rows=rows, error=error,
        partial=len(columns) < len(subjects), choice=choice or (str(columns[0].pk) if len(columns) < len(subjects) else ''),
        writable=writable, lead=is_lead(space), revision=composition.modified.isoformat(),
        mean=next((r['mean'] for r in results.values()), None), total_scale=sum(s.scale or 0 for s in subjects),
        incomplete=sum(row['result']['state'] == 'incomplet' for row in rows), can_print=space.impressions,
        empty=writable and not CompositionMark.objects.filter(subject__composition=composition).exists()),
        status=400 if error else 200)


def _save_grid(request, students, columns, preschool, typed):
    names = {f'note_{student.pk}_{subject.pk}': (student, subject) for student in students for subject in columns}
    posted = {key: ' '.join(value.replace('\0', '').split()) for key, value in request.POST.items()
              if key.startswith('note_')}
    if posted.keys() - names.keys():
        raise PermissionDenied
    marks = {(m.student_id, m.subject_id): m for m in CompositionMark.objects.filter(
        subject__in=columns, student__in=students)}
    typed.update(posted, errors=set())
    problems, saved = [], 0
    for name, raw in posted.items():
        student, subject = names[name]
        mark = marks.get((student.pk, subject.pk))
        if raw == _display(mark, preschool):
            continue
        if not raw:
            mark.delete()
            saved += 1
            continue
        try:
            values = _clean_mark(raw, subject, preschool)
        except ValidationError as error:
            typed['errors'].add(name)
            problems.append(f'{student.admission_student.name} · {error.messages[0]}')
            continue
        CompositionMark.objects.update_or_create(
            student=student, subject=subject, defaults=dict(values, recorded_by=request.user))
        saved += 1
    if problems:
        raise ValidationError([*problems[:2], 'Rien n’a été enregistré : corrigez les cases signalées.'])
    return saved


@transaction.atomic
def _change_state(request, space, composition, item, action):
    """Publication aux familles et suppression d'une saisie vide."""
    composition = Composition.objects.select_for_update().get(pk=composition.pk)
    marks = CompositionMark.objects.filter(subject__composition=composition)
    if action == 'delete':
        if composition.published_at or marks.exists():
            messages.error(request, 'Seule une saisie vide et non publiée peut être supprimée.')
        else:
            composition.delete()
            messages.success(request, 'Saisie supprimée.')
            return _back('primaire_compositions', classe=item.key)
    elif action in ('publish', 'withdraw'):
        if not is_lead(space):
            raise PermissionDenied
        if action == 'publish' and not marks.exists():
            messages.error(request, 'Aucune valeur saisie : rien à publier.')
        else:
            composition.published_at = timezone.now() if action == 'publish' else None
            composition.save()
            messages.success(request, 'Publié dans l’espace des familles. La saisie est verrouillée.'
                             if action == 'publish' else 'Publication retirée. La saisie est de nouveau ouverte.')
    else:
        raise Http404
    return redirect('school_modules:primaire_composition', composition.pk)


@login_required
@never_cache
def subjects(request):
    """Matières et barèmes par niveau, renseignés par la direction."""
    space = _space(request, lead=True)
    levels = [level for level in LEVELS if level in {item.level for item in classes(space).values()}]
    level = request.POST.get('niveau') or request.GET.get('niveau') or (levels[0] if levels else '')
    if level and level not in levels:
        raise Http404
    preschool = level in PRESCHOOL
    existing = PrimarySubject.objects.filter(institute=space.school, level=level)
    if request.method == 'POST':
        if not level:
            raise Http404
        try:
            with transaction.atomic():
                message = _save_subjects(request, space, level, preschool, existing)
            messages.success(request, message)
        except ValidationError as error:
            messages.error(request, error.messages[0])
        return _back('primaire_matieres', niveau=level)
    rows = list(existing)
    sources = [] if rows else list(PrimarySubject.objects.filter(institute=space.school).exclude(level=level).filter(
        level__in=PRESCHOOL if preschool else PRIMARY).order_by().values_list('level', flat=True).distinct())
    return render(request, 'school_modules/primaire/matieres.html', dict(
        space=space, levels=levels, level=level, preschool=preschool, rows=rows,
        sources=sorted(sources, key=LEVELS.index), total=sum(s.scale or 0 for s in rows)))


def _save_subjects(request, space, level, preschool, existing):
    action = request.POST.get('action')
    if action in ('load', 'copy'):
        if existing.exists():
            raise ValidationError('Ce niveau a déjà des matières.')
        if action == 'load':
            if preschool:
                raise ValidationError('Aucune liste officielle n’est disponible : renseignez les domaines de l’école.')
            lines = [(domain, name, None) for domain, names in PROGRAMME[level[:2]].items() for name in names]
        else:
            source = request.POST.get('source', '')
            if source not in (PRESCHOOL if preschool else PRIMARY):
                raise ValidationError('Choisissez le niveau à copier.')
            lines = list(PrimarySubject.objects.filter(institute=space.school, level=source)
                         .values_list('domain', 'name', 'scale'))
        PrimarySubject.objects.bulk_create([PrimarySubject(
            institute=space.school, level=level, domain=domain, name=name, scale=scale, position=n)
            for n, (domain, name, scale) in enumerate(lines)])
        return f'{len(lines)} ligne(s) ajoutée(s) en {level}.'
    scale_field = forms.IntegerField(min_value=1, max_value=200, required=False)

    def scale(raw, name):
        try:
            return None if preschool else scale_field.clean(raw)
        except ValidationError:
            raise ValidationError(f'{name} : le barème est un nombre entier de 1 à 200, ou vide.')

    if action == 'add':
        name = ' '.join(request.POST.get('name', '').split())
        domain = ' '.join(request.POST.get('domain', '').split())
        if not 0 < len(name) <= 80 or len(domain) > 60:
            raise ValidationError('Indiquez un nom de 80 caractères au plus et un domaine de 60 au plus.')
        if existing.filter(name__iexact=name).exists():
            raise ValidationError(f'« {name} » existe déjà en {level}.')
        last = existing.last()
        PrimarySubject.objects.create(institute=space.school, level=level, name=name, domain=domain,
                                      scale=scale(request.POST.get('scale', ''), name),
                                      position=last.position + 1 if last else 0)
        return f'« {name} » ajouté en {level}.'
    if action == 'save':
        for subject in existing.select_for_update():
            key = f'scale_{subject.pk}'
            if key in request.POST:
                subject.scale = scale(request.POST[key], subject.name)
                subject.save()
        return 'Barèmes enregistrés. Ils s’appliquent aux prochaines compositions.'
    if action and action.startswith('delete_'):
        subject = selected(existing, action.removeprefix('delete_'))
        subject.delete()
        return f'« {subject.name} » retiré. Les compositions déjà créées sont conservées.'
    raise Http404


def annual(space, item, students):
    """Moyenne générale annuelle sur 10 (circulaire n°3027) et bilan déjà validé."""
    ids = [student.pk for student in students]
    # Un élève qui a changé de classe conserve ses compositions précédentes.
    found = list(Composition.objects.filter(institute=space.school, ac_session=space.session).filter(
        Q(department_id=item.department_id, class_index=item.index) | Q(subjects__marks__student__in=ids),
    ).exclude(level__in=PRESCHOOL).distinct())
    lines = scores(found, ids)
    own = [c for c in found if c.department_id == item.department_id and c.class_index == item.index]
    records = {r.student_id: r for r in AnnualAcademicResult.objects.filter(
        institute=space.school, academic_session=space.session, student__in=ids)}
    rows = []
    for student in students:
        taken = [(c, lines[c.pk, student.pk]) for c in found]
        monthly = [line['average'] for c, line in taken if c.period != PASSAGE and line['average'] is not None]
        passage = next((line['average'] for c, line in taken if c.period == PASSAGE and line['average'] is not None), None)
        mean = sum(monthly) / len(monthly) if monthly else None
        reason, mga = '', None
        if any(line['state'] == 'incomplet' for _, line in taken):
            reason = 'Notes incomplètes'
        elif mean is None:
            reason = 'Aucune composition mensuelle'
        elif passage is None:
            reason = 'Composition de passage manquante'
        else:
            mga = rounded((mean + 2 * passage) / 3)
        record = records.get(student.pk)
        rows.append(dict(
            student=student, cells=[lines[c.pk, student.pk] for c in own], reason=reason, mga=mga,
            monthly=rounded(mean) if mean is not None else None, count=len(monthly), passage=passage, record=record,
            taken=[(c, line) for c, line in taken if line['state'] != 'absent' or c in own],
            # Le bilan annuel commun est tenu sur 20.
            official=record.mga / 2 if record and record.is_published and record.mga is not None else None))
    order = ranks({row['student'].pk: row['mga'] for row in rows if row['mga'] is not None})
    for row in rows:
        row.update(rank=order.get(row['student'].pk), ranked=len(order),
                   changed=row['official'] is not None and row['mga'] is not None and row['official'] != row['mga'])
    return own, rows


DECISIONS = {AnnualAcademicResult.DECISION_ADMIS: 'Passage en classe supérieure',
             AnnualAcademicResult.DECISION_REDOUBLANT: 'Redoublement'}


@login_required
@never_cache
def year(request):
    space = _space(request)
    options, item = _pick(space, request.POST.get('classe') or request.GET.get('classe'), PRIMARY)
    context = dict(space=space, options=options, item=item, lead=is_lead(space), decisions=DECISIONS.items(),
                   can_print=space.impressions)
    if item:
        students = pupils(space, item)
        if request.method == 'POST':
            if not is_lead(space):
                raise PermissionDenied
            _validate_year(request, space, item, students)
            return _back('primaire_annee', classe=item.key)
        columns, rows = annual(space, item, students)
        context.update(columns=columns, rows=rows)
    return render(request, 'school_modules/primaire/annee.html', context)


@transaction.atomic
def _validate_year(request, space, item, students):
    """Écrire le bilan annuel lu par la réinscription : MGA ≥ 5/10 passe, sinon le conseil des maîtres décide."""
    # Verrou commun à la classe : deux validations simultanées ne se croisent pas.
    list(Student._base_manager.select_for_update().filter(pk__in=[s.pk for s in students]).values_list('pk'))
    _, rows = annual(space, item, students)
    reason = request.POST.get('motif', '').strip()[:500]
    saved = waiting = kept = 0
    for row in rows:
        if row['mga'] is None:
            continue
        decision = AnnualAcademicResult.DECISION_ADMIS
        if row['mga'] < PASS_MARK:
            decision = request.POST.get(f"decision_{row['student'].pk}", '')
            if decision not in DECISIONS:
                waiting += 1
                continue
        record = row['record'] or AnnualAcademicResult(
            institute=space.school, student=row['student'], academic_session=space.session)
        mga = row['mga'] * 2
        published = bool(record.pk and record.is_published)
        if published and record.mga == mga and record.council_decision == decision:
            # Le rang suit les notes complétées depuis pour le reste de la classe.
            if (record.annual_rank, record.class_size) != (row['rank'], len(rows)):
                record.annual_rank, record.class_size = row['rank'], len(rows)
                record.save(update_fields=['annual_rank', 'class_size'])
            continue
        # Exclusion ou autre décision enregistrée ailleurs, et bilan publié sans motif de correction.
        if published and (record.council_decision not in DECISIONS or not reason):
            kept += 1
            continue
        if published:
            record.version += 1
            record.correction_reason = reason
        record.validation_status = record.STATUS_CORRECTED if published else record.STATUS_VALIDATED
        record.department_id, record.level_code, record.classe_label = item.department_id, item.level, item.label[:60]
        record.mga, record.annual_rank, record.class_size = mga, row['rank'], len(rows)
        record.council_decision, record.council_closed = decision, True
        record.validated_by, record.validated_at = request.user, timezone.now()
        record.save()
        saved += 1
    messages.success(request, f'{saved} résultat(s) annuel(s) validé(s).')
    if waiting:
        messages.warning(request, f'{waiting} élève(s) sous 5/10 attendent l’avis du conseil des maîtres.')
    if kept:
        messages.warning(request, f'{kept} résultat(s) déjà publié(s) conservé(s). '
                                  'Indiquez un motif de correction pour les modifier.')


def _cepe_rows(space, students):
    records = {r.student_id: r for r in CepeFile.objects.filter(ac_session=space.session, student__in=students)}
    documents = defaultdict(set)
    for student, kind in EnrollmentDocument.objects.filter(
            enrollment__institute=space.school, enrollment__student__in=students,
            document_type__in=('birth_certificate', 'id_photo')).values_list('enrollment__student_id', 'document_type'):
        documents[student].add(kind)
    rows = []
    for student in students:
        record = records.get(student.pk) or CepeFile(student=student)
        stored = documents[student.pk]
        certificate_file = 'birth_certificate' in stored
        photo_file = bool(student.admission_student.photo) or 'id_photo' in stored
        missing = [label for label, present in (
            ('matricule', student.registration_number),
            ('extrait de naissance', certificate_file or record.birth_certificate),
            ('photo', photo_file or record.photo)) if not present]
        rows.append(dict(student=student, record=record, certificate_file=certificate_file, photo_file=photo_file,
                         missing=missing))
    return rows


@login_required
@never_cache
def cepe(request):
    """Dossiers de candidature des élèves de CM2."""
    space = _space(request)
    options, item = _pick(space, request.POST.get('classe') or request.GET.get('classe'), ['CM2'])
    rows = _cepe_rows(space, pupils(space, item)) if item else []
    if request.method == 'POST':
        if not item or not space.can_edit:
            raise PermissionDenied
        with transaction.atomic():
            for row in rows:
                pk, record = row['student'].pk, row['record']
                if f'note_{pk}' not in request.POST:
                    continue  # Élève arrivé après l'affichage de la page.
                CepeFile.objects.update_or_create(student=row['student'], ac_session=space.session, defaults=dict(
                    institute=space.school, updated_by=request.user, note=request.POST[f'note_{pk}'].strip()[:200],
                    birth_certificate=record.birth_certificate if row['certificate_file'] else f'extrait_{pk}' in request.POST,
                    photo=record.photo if row['photo_file'] else f'photo_{pk}' in request.POST))
        messages.success(request, 'Dossiers enregistrés.')
        return _back('primaire_cepe', classe=item.key)
    return render(request, 'school_modules/primaire/cepe.html', dict(
        space=space, options=options, item=item, rows=rows, complete=sum(not row['missing'] for row in rows),
        scale=CEPE_SCALE, scale_total=sum(points for _, points in CEPE_SCALE)))


def _pdf(content, name):
    response = HttpResponse(content, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{name}.pdf"'
    return response


def _printable(space, students, key):
    if not space.impressions:
        raise PermissionDenied
    if key:
        students = [student for student in students if str(student.pk) == key]
        if not students:
            raise Http404
    return students


@login_required
@never_cache
def composition_pdf(request, pk):
    from .primaire_pdf import composition_document

    space = _space(request)
    composition, item = _composition(space, pk)
    students = _printable(space, pupils(space, item), request.GET.get('eleve'))
    results = {} if composition.preschool else class_results(composition)
    marks = defaultdict(dict)
    for mark in CompositionMark.objects.filter(subject__composition=composition, student__in=students):
        marks[mark.student_id][mark.subject_id] = mark
    cards = [dict(student=student, marks=marks[student.pk], result=results.get(student.pk, EMPTY))
             for student in students if marks[student.pk]]
    if not cards:
        messages.error(request, 'Aucune valeur saisie pour cette sélection.')
        return redirect('school_modules:primaire_composition', composition.pk)
    return _pdf(composition_document(space, item, composition, cards), f'composition-{composition.pk}')


@login_required
@never_cache
def booklet_pdf(request, classe):
    from .primaire_pdf import booklet_document

    space = _space(request)
    _, item = _pick(space, classe, PRIMARY)
    students = pupils(space, item)
    chosen = {student.pk for student in _printable(space, students, request.GET.get('eleve'))}
    _, rows = annual(space, item, students)
    return _pdf(booklet_document(space, item, [row for row in rows if row['student'].pk in chosen]),
                f'livret-{item.department_id}')


def published_for(school, student):
    """Compositions et bilans publiés d'un élève, pour l'espace des familles."""
    found = []
    for composition in Composition.objects.filter(
            institute=school, ac_session_id=student.ac_session_id, published_at__isnull=False,
            subjects__marks__student=student).distinct().prefetch_related('subjects'):
        marks = {m.subject_id: m for m in CompositionMark.objects.filter(
            subject__composition=composition, student=student)}
        found.append(dict(
            composition=composition, result=EMPTY if composition.preschool else class_results(composition).get(student.pk, EMPTY),
            lines=[(subject, _display(marks.get(subject.pk), composition.preschool)) for subject in composition.subjects.all()]))
    return found
