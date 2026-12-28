"""Inscriptions aux examens nationaux : suivi élève par élève, jusqu'à la validation.

Le droit versé au Trésor n'est ni une recette ni une créance de l'école. Les frais que l'école encaisse elle-même
restent au guichet de la comptabilité.
"""
from collections import Counter
from types import SimpleNamespace

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Case, CharField, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from .echeances_commun import FicheForm, ecran, exiger
from .echeances_models import OfficialDeadline
from .fee_rules import level_code
from .inscriptions_examens_models import EXAMS, ExamRegistration, ExamStateFee
from .niveaux import YEARS, parse
from .planning import selected
from .services import export_tabular_response
from .technique_models import Filiere

CLASSROOM = 'admission_student__choosen_department'
STATUSES = dict(ExamRegistration.STATUSES)


def manages(space):
    return bool(space.school and space.enrollment)


def exam_of(name, label, tracks):
    """Examen préparé dans une classe, '' si aucun, None si la durée de la formation n'est pas connue."""
    from .views_monecole import _sits_exam

    vocational = next((found for found in map(parse, (name or '', label or '')) if found and found.professional), None)
    if vocational:
        years = tracks.get((vocational.diploma, vocational.serie.casefold())) or YEARS.get(vocational.diploma)
        return None if not years else vocational.diploma if vocational.year == years else ''
    if 'CM2' in (level_code(name or ''), level_code(label or '')) or (name or '').upper().startswith('CM2'):
        return 'CEPE'
    pupil = SimpleNamespace(admission_student=SimpleNamespace(choosen_department=SimpleNamespace(name=name or '')),
                            extended_profile=SimpleNamespace(niveau_label=label or ''))
    return next((exam for exam in ('BEPC', 'BAC') if _sits_exam(pupil, exam)), '')


def exam_groups(space):
    """Critère de recherche des candidats de chaque examen, et classes dont la durée manque."""
    groups, unknown, tracks = {}, set(), {}
    if not space.session:
        return groups, unknown
    classes = list(space.current_students.order_by().values_list(
        CLASSROOM + '_id', CLASSROOM + '__name', 'extended_profile__niveau_label').distinct())
    if any(parse(text or '') for row in classes for text in row[1:]):
        tracks = {(f.diplome, f.sigle.casefold()): f.annees for f in Filiere.objects.filter(institute=space.school)}
    for pk, name, label in classes:
        exam = exam_of(name, label, tracks)
        if exam is None:
            unknown.add(name)
        elif exam:
            rule = Q(**{CLASSROOM + '_id': pk}) & (
                Q(extended_profile__niveau_label__isnull=True) if label is None else Q(extended_profile__niveau_label=label))
            groups[exam] = groups[exam] | rule if exam in groups else rule
    return {exam: groups[exam] for exam, _ in EXAMS if exam in groups}, unknown


def candidates(space, exam, rule):
    """Élèves d'une classe d'examen avec l'état de leur démarche. Sans fiche : à faire."""
    status = ExamRegistration.objects.filter(
        student=OuterRef('pk'), ac_session=space.session, exam=exam, institute=space.school).values('status')
    return space.current_students.filter(rule).annotate(etat=Coalesce(Subquery(status[:1]), Value('todo')))


def progress(space):
    """Par examen : nombre d'élèves dans chaque état, en une seule requête."""
    groups = exam_groups(space)[0]
    counts = {exam: Counter() for exam in groups}
    if not groups:
        return counts
    pupils = space.current_students.annotate(examen=Case(
        *(When(rule, then=Value(exam)) for exam, rule in groups.items()), default=Value(''), output_field=CharField()))
    status = ExamRegistration.objects.filter(
        student=OuterRef('pk'), ac_session=space.session, exam=OuterRef('examen'), institute=space.school).values('status')
    for exam, state in pupils.exclude(examen='').annotate(
            etat=Coalesce(Subquery(status[:1]), Value('todo'))).order_by().values_list('examen', 'etat'):
        counts[exam][state] += 1
    return counts


class RegistrationForm(FicheForm):
    passees = ('online_on', 'paid_on', 'validated_on')

    class Meta:
        model = ExamRegistration
        fields = ['online_on', 'online_number', 'paid_on', 'paid_amount', 'receipt', 'validated_on', 'absent', 'note']

    def clean_receipt(self):
        return ' '.join(self.cleaned_data['receipt'].split())

    def clean(self):
        data = super().clean()
        payment = ('paid_on', 'paid_amount', 'receipt')
        if any(data.get(name) for name in payment):
            for name in payment:
                if not data.get(name) and name not in self.errors:
                    self.add_error(name, 'Date, montant et référence du reçu vont ensemble.')
        if set(payment) & set(self.changed_data):
            # Un reçu modifié doit être vérifié de nouveau.
            self.instance.checked_at = self.instance.checked_by = None
        if data.get('online_number') and not data.get('online_on'):
            self.add_error('online_on', 'Indiquez la date de l’inscription en ligne.')
        if data.get('validated_on') and not (data.get('online_on') and self.instance.checked_at):
            self.add_error('validated_on', 'Une validation suit l’inscription en ligne et la vérification du reçu.')
        if data.get('absent') and not data.get('note'):
            self.add_error('note', 'Indiquez pourquoi cet élève ne se présente pas.')
        return data


class FeeForm(FicheForm):
    class Meta:
        model = ExamStateFee
        fields = ['amount', 'reference']


class DateForm(forms.Form):
    date = forms.DateField()

    def clean_date(self):
        if self.cleaned_data['date'] > timezone.localdate():
            raise ValidationError('Date future.')
        return self.cleaned_data['date']


def _bulk(request, space, exam, pupils, action):
    """Action sur les élèves cochés. Un élève déjà plus avancé, absent ou incomplet est laissé tel quel."""
    keys = [int(key) for key in request.POST.getlist('eleves') if key.isdecimal() and len(key) < 19]
    chosen = list(pupils.filter(pk__in=keys))
    if len(chosen) != len(set(keys)):
        raise Http404
    if not chosen:
        messages.error(request, 'Cochez au moins un élève.')
        return
    known = {r.student_id: r for r in ExamRegistration.objects.select_for_update().filter(
        student__in=chosen, ac_session=space.session, exam=exam)}
    form = DateForm(request.POST)
    if action in ('online', 'validate') and not form.is_valid():
        messages.error(request, 'Indiquez une date passée ou celle du jour.')
        return
    done = 0
    for student in chosen:
        item = known.get(student.pk) or ExamRegistration(
            institute=space.school, student=student, ac_session=space.session, exam=exam)
        if action == 'online' and not item.online_on and not item.absent:
            item.online_on = form.cleaned_data['date']
        elif action == 'check' and item.status == 'paid':
            item.checked_at, item.checked_by = timezone.now(), request.user
        elif action == 'validate' and item.status == 'checked' and item.online_on:
            item.validated_on = form.cleaned_data['date']
        else:
            continue
        item.updated_by = request.user
        item.save()
        done += 1
    text = {'online': 'inscrit(s) en ligne', 'check': 'reçu(s) vérifié(s)', 'validate': 'inscription(s) validée(s)'}[action]
    left = len(chosen) - done
    messages.success(request, f'{done} {text}.')
    if left:
        messages.warning(request, f'{left} élève(s) inchangé(s) : étape déjà faite ou étape précédente manquante.')


@ecran(manages)
def inscriptions_examens(request, space):
    groups, unknown = exam_groups(space)
    base = {'space': space, 'unknown': sorted(unknown), 'session': space.session}
    if not groups:
        if request.method == 'POST':
            raise PermissionDenied
        return render(request, 'school_modules/inscriptions_examens.html', base)
    data = request.POST if request.method == 'POST' else request.GET
    exam = data.get('examen') or next(iter(groups))
    if exam not in groups:
        raise Http404
    pupils = candidates(space, exam, groups[exam])
    fee = ExamStateFee.objects.filter(institute=space.school, ac_session=space.session, exam=exam).first()
    back = reverse('school_modules:inscriptions_examens') + f'?examen={exam}'
    action = request.POST.get('action')
    if action in ('online', 'check', 'validate'):
        exiger(space.can_edit)
        _bulk(request, space, exam, pupils, action)
        return redirect(back)
    if action not in (None, 'set_fee', 'save'):
        raise PermissionDenied
    if action:
        exiger(space.can_edit)
    fee_form = FeeForm(request.POST if action == 'set_fee' else None, prefix='droit', instance=fee or ExamStateFee(
        institute=space.school, ac_session=space.session, exam=exam))
    if action == 'set_fee' and fee_form.is_valid():
        fee_form.instance.updated_by = request.user
        fee_form.save()
        messages.success(request, f'Droit {exam} enregistré.')
        return redirect(back)
    student = form = None
    if data.get('eleve') and space.can_edit:
        student = selected(pupils, data['eleve'])
        item = ExamRegistration.objects.filter(student=student, ac_session=space.session, exam=exam).first()
        form = RegistrationForm(request.POST if action == 'save' else None, instance=item or ExamRegistration(
            institute=space.school, student=student, ac_session=space.session, exam=exam))
        if action == 'save' and form.is_valid():
            form.instance.updated_by = request.user
            form.save()
            messages.success(request, f'{student.admission_student.name} : {form.instance.get_status_display().lower()}.')
            return redirect(back)
    elif action == 'save':
        raise Http404
    counts = Counter(pupils.order_by().values_list('etat', flat=True))
    classes = space.departments.filter(pk__in=pupils.order_by().values(CLASSROOM + '_id'))
    listed = pupils.order_by(CLASSROOM + '__name', 'admission_student__name', 'pk')
    classe = selected(classes, request.GET['classe']) if request.GET.get('classe') else None
    if classe:
        listed = listed.filter(**{CLASSROOM: classe})
    status = request.GET.get('etat', '')
    if status in STATUSES:
        listed = listed.filter(etat=status)
    records = ExamRegistration.objects.filter(institute=space.school, ac_session=space.session, exam=exam)
    if 'export' in request.GET:
        exiger(space.can_export)
        found = {r.student_id: r for r in records}
        blank = ExamRegistration()
        rows = [(s, found.get(s.pk, blank)) for s in listed]
        return export_tabular_response(f'inscriptions-{exam.lower()}', [
            'Matricule', 'Nom et prénoms', 'Classe', 'Situation', 'Inscrit en ligne le', 'Numéro d’inscription',
            'Droit payé le', 'Montant (FCFA)', 'Référence du reçu', 'Reçu vérifié', 'Validé le', 'Observation'],
            [[s.registration_number or '', s.admission_student.name, s.admission_student.choosen_department.name,
              STATUSES[s.etat], r.online_on, r.online_number, r.paid_on, r.paid_amount, r.receipt, bool(r.checked_at),
              r.validated_on, r.note] for s, r in rows], exam)
    page = Paginator(listed, 50).get_page(request.GET.get('page'))
    found = {r.student_id: r for r in records.filter(student__in=[s.pk for s in page])}
    used = Counter(records.exclude(receipt='').values_list('receipt', flat=True))
    for row in page:
        row.fiche = found.get(row.pk)
        row.situation = STATUSES[row.etat]
        row.shared = bool(row.fiche and used[row.fiche.receipt] > 1)
        row.differs = bool(fee and row.fiche and row.fiche.paid_amount and row.fiche.paid_amount != fee.amount)
    params = request.GET.copy()
    for name in ('page', 'eleve'):
        params.pop(name, None)
    return render(request, 'school_modules/inscriptions_examens.html', {
        **base, 'exam': exam, 'exams': list(groups), 'items': page, 'fee': fee, 'fee_form': fee_form, 'back': back,
        'student': student, 'form': form, 'classes': classes, 'classe': classe, 'status': status, 'statuses': STATUSES,
        'counts': [(key, label, counts[key]) for key, label in STATUSES.items()], 'params': params.urlencode(),
        'paid': records.aggregate(total=Sum('paid_amount'))['total'] or 0, 'action': action,
        'due': OfficialDeadline.objects.filter(institute=space.school, kind='examens', done_on=None).first(),
    })
