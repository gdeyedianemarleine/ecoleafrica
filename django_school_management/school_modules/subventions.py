"""Subvention de l'État pour les élèves affectés : états nominatifs, mandats, versements et écarts.

Ces montants ne passent ni par les factures, ni par la caisse, ni par les relances : ils ne sont dus par aucune famille.
"""
from collections import Counter, defaultdict
from fractions import Fraction

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from django_school_management.academics.models import AcademicSession
from django_school_management.students.models import Student
from .classes_ecole import decouper
from .echeances_commun import FicheForm, ecran, exiger, tableau_pdf
from .fee_rules import LEVELS, billing_students, level_code, student_terms
from .formulaires_models import DemarcheOfficielle
from .models import DailyAttendance
from .planning import selected
from .school_setup import levels_for
from .services import export_tabular_response
from .subventions_models import SubsidyLine, SubsidyMovement, SubsidyRate, SubsidyStatement

LIVE = Q(cancelled_at=None)
GONE = 'Sorti de l’effectif : à reprendre s’il était présent à cette date'
WAIVED = 'Renoncement au statut affecté validé'


def manages(space):
    """La caisse encaisse les familles : la créance sur l'État relève de la direction et de la comptabilité."""
    return bool(space.school and space.finance and space.role != 'caissiere')


def writable(space):
    return space.policy.finance_mode == 'open'


def level_names(school):
    return {**dict(LEVELS), **{level_code(name): name for name in levels_for(school)}}


def level_of(student, names):
    """Niveau sans l'indice de la classe : « CM2 A » et « CM2 B » relèvent du même montant."""
    code = student_terms(student)[0]
    if code in names:
        return code
    profile = getattr(student, 'extended_profile', None)
    return level_code(decouper((profile and profile.niveau_label) or student.admission_student.choosen_department.name)[0])


def money(value):
    return f'{int(value):,}'.replace(',', '\u202f')


def affected(students):
    """Élèves affectés, selon la règle déjà appliquée aux tarifs (dossier annuel ou fiche de l'élève)."""
    return billing_students(students).filter(
        Q(assigned_enrollment=True)
        | Q(extended_profile__isnull=False) & ~Q(extended_profile__statut_affecte='Non Affecté'))


def roster(school, session):
    """Élèves de l'année, y compris ceux sortis depuis : ils pouvaient être présents à la date de l'état."""
    return Student._base_manager.filter(
        admission_student__choosen_department__institute=school, ac_session=session, is_alumni=False)


def covered(statement):
    """Part de l'année déjà réclamée pour chaque élève par les autres états."""
    parts = defaultdict(Fraction)
    for pk, share in SubsidyLine.objects.filter(
            statement__institute=statement.institute, statement__ac_session=statement.ac_session, excluded=False,
            student__isnull=False).exclude(statement=statement).exclude(
            statement__status='cancelled').values_list('student_id', 'statement__share'):
        parts[pk] += Fraction(share)
    return parts


def fill(statement):
    """(Re)composer un état en préparation. Les choix déjà faits par l'école sont conservés."""
    day, names = statement.reference_date, level_names(statement.institute)
    pupils = list(affected(roster(statement.institute, statement.ac_session)).select_related(
        'admission_student__choosen_department', 'extended_profile'))
    kept = {line.student_id: line for line in statement.lines.all()}
    taken = covered(statement)
    absent = set(DailyAttendance.objects.filter(
        institute=statement.institute, day=day, status=DailyAttendance.Status.ABSENT,
    ).values_list('student_id', flat=True))
    waivers = dict(DemarcheOfficielle.objects.filter(
        institute=statement.institute, type=DemarcheOfficielle.Type.RENONCEMENT, statut__in=('depose', 'valide'),
        date__gte=f'{statement.ac_session.year}-07-01').order_by('statut').values_list('student_id', 'statut'))
    lines, skipped = [], 0
    for student in pupils:
        if taken[student.pk] + statement.fraction > 1:
            skipped += 1
            continue
        person, before = student.admission_student, kept.get(student.pk)
        flags = [text for text, true in (
            ('Sans matricule', not student.registration_number),
            ('Absent à l’appel de ce jour', student.pk in absent),
            ('Dossier créé après cette date', timezone.localdate(student.created) > day),
            ('Sorti de l’effectif', student.is_dropped),
            ('Renoncement déposé', waivers.get(student.pk) == 'depose'),
            ('Renoncement validé', waivers.get(student.pk) == 'valide')) if true]
        reason = WAIVED if waivers.get(student.pk) == 'valide' else GONE if student.is_dropped else ''
        code = level_of(student, names)
        lines.append(SubsidyLine(
            statement=statement, student=student, matricule=student.registration_number or '', name=person.name,
            birth_date=person.date_of_birth, classroom=person.choosen_department.name.split(' · ')[0], level=code,
            flag=' · '.join(flags), excluded=before.excluded if before else bool(reason),
            reason=before.reason if before else reason))
    statement.lines.all().delete()
    SubsidyLine.objects.bulk_create(lines)
    return len(lines), skipped


def rates_of(statement):
    return dict(SubsidyRate.objects.filter(
        institute=statement.institute, ac_session=statement.ac_session).values_list('level', 'amount'))


def summary(statement, names):
    """Effectif et montant par niveau. Un état en préparation suit les montants saisis ; un état arrêté est figé."""
    rates = rates_of(statement) if statement.status == 'draft' else {}
    rows = []
    for level, count in Counter(statement.lines.filter(excluded=False).values_list('level', flat=True)).items():
        if statement.status == 'draft':
            unit = statement.due(rates[level]) if level in rates else None
        else:
            unit = statement.lines.filter(level=level, excluded=False).values_list('amount', flat=True)[0]
        rows.append(dict(level=names.get(level, level), code=level, count=count, unit=unit,
                         total=None if unit is None else unit * count))
    order = {code: rank for rank, code in enumerate(names)}
    return sorted(rows, key=lambda row: (order.get(row['code'], 999), row['code']))


def with_totals(statements):
    """Attendu, mandaté, reçu et écart. Un état non arrêté ne compte pas encore comme attendu."""
    statements = list(statements)
    lines = dict(SubsidyLine.objects.filter(statement__in=statements, excluded=False).order_by().values_list(
        'statement').annotate(total=Sum('amount')))
    moves = {(pk, kind): total for pk, kind, total in SubsidyMovement.objects.filter(
        LIVE, statement__in=statements).order_by().values_list('statement', 'kind').annotate(total=Sum('amount'))}
    for item in statements:
        due = item.carried if item.carried is not None else lines.get(item.pk) or 0
        item.expected = due if item.status == 'closed' else 0
        item.mandated = moves.get((item.pk, 'mandate'), 0)
        item.received = moves.get((item.pk, 'payment'), 0)
        item.gap = item.expected - item.received
        item.waiting = max(item.mandated - item.received, 0)
        item.over = max(-item.gap, 0)
    return statements


def balance(statements):
    return {key: sum(getattr(item, key) for item in statements)
            for key in ('expected', 'mandated', 'received', 'gap')}


def received(school):
    """Total reçu de l'État, à présenter à côté des recettes des familles, jamais dedans."""
    return SubsidyMovement.objects.filter(LIVE, kind='payment', statement__institute=school).exclude(
        statement__status='cancelled').aggregate(total=Sum('amount'))['total'] or 0


def payment_rows(school, query=''):
    """État comptable des versements de l'État."""
    data = SubsidyMovement.objects.filter(LIVE, kind='payment', statement__institute=school)
    if query:
        data = data.filter(Q(reference__icontains=query) | Q(statement__label__icontains=query))
    return (['Date', 'Année', 'Période', 'Référence', 'Montant (FCFA)', 'Compte crédité', 'Saisi par'],
            [[m.date, str(m.statement.ac_session), m.statement.label, m.reference, m.amount, m.account,
              str(m.recorded_by or '')] for m in data.select_related('statement__ac_session', 'recorded_by')], 4)


# --- Formulaires -----------------------------------------------------------------------------------


class RatesForm(forms.Form):
    ac_session = forms.ModelChoiceField(AcademicSession.objects.order_by('-year'), label='Année scolaire', empty_label=None)
    amount = forms.IntegerField(label='Montant annuel par élève (FCFA)', min_value=1, max_value=99999999)
    reference = forms.CharField(label='Référence officielle', max_length=200,
                                help_text='Convention, arrêté ou courrier qui fixe ce montant.')
    levels = forms.MultipleChoiceField(label='Niveaux concernés', widget=forms.CheckboxSelectMultiple)

    def __init__(self, *args, levels, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['levels'].choices = levels


class StatementForm(FicheForm):
    passees = ('reference_date',)

    class Meta:
        model = SubsidyStatement
        fields = ['label', 'reference_date', 'share', 'note']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['share'].required = True
        self.fields['note'].label = 'Observation'

    def clean_reference_date(self):
        day = self.cleaned_data['reference_date']
        if day.isoformat() < f'{self.instance.ac_session.year}-08-01':
            raise ValidationError('Cette date précède l’année scolaire en cours.')
        return day

    def clean_label(self):
        return _unique_label(self)


class CarriedForm(FicheForm):
    passees = ('reference_date',)

    class Meta:
        model = SubsidyStatement
        fields = ['ac_session', 'label', 'reference_date', 'carried', 'note']
        labels = {'reference_date': 'Date du document', 'note': 'Référence du document'}

    def __init__(self, *args, session, **kwargs):
        super().__init__(*args, **kwargs)
        years = AcademicSession.objects.order_by('-year')
        self.fields['ac_session'].queryset = years.filter(year__lt=session.year) if session else years
        self.fields['ac_session'].empty_label = None
        self.fields['carried'].required = self.fields['note'].required = True

    def clean_label(self):
        return _unique_label(self)


def _unique_label(form):
    label = ' '.join(form.cleaned_data['label'].split())
    session = form.cleaned_data.get('ac_session') or form.instance.ac_session
    if SubsidyStatement.objects.filter(institute=form.instance.institute, ac_session=session, label=label).exclude(
            status='cancelled').exists():
        raise ValidationError(f'« {label} » existe déjà pour cette année.')
    return label


class MovementForm(FicheForm):
    passees = ('date',)

    class Meta:
        model = SubsidyMovement
        fields = ['kind', 'date', 'amount', 'reference', 'account']

    def clean(self):
        data = super().clean()
        reference = data['reference'] = ' '.join((data.get('reference') or '').split())
        statement = self.instance.statement
        if data.get('date') and data['date'] < statement.reference_date:
            self.add_error('date', f'L’opération ne peut pas précéder le {statement.reference_date:%d/%m/%Y}.')
        if reference and statement.movements.filter(LIVE, kind=data.get('kind'), reference__iexact=reference).exists():
            self.add_error('reference', 'Cette référence est déjà enregistrée pour cette période.')
        return data


class ReasonForm(forms.Form):
    reason = forms.CharField(max_length=200)


# --- Pages -----------------------------------------------------------------------------------------


def _reason(request):
    form = ReasonForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Indiquez un motif de 200 caractères au plus. Rien n’a été modifié.')
        return None
    return form.cleaned_data['reason']


@ecran(manages)
def subventions(request, space):
    school, session, names = space.school, space.session, level_names(space.school)
    counts = Counter(level_of(s, names) for s in affected(space.current_students)) if session else Counter()
    known = set(SubsidyRate.objects.filter(institute=school, ac_session=session).values_list('level', flat=True))
    codes = [*names, *sorted(set(counts) - set(names))]
    opened = {level_code(name) for name in levels_for(school)} | set(counts)
    choices = [(code, names.get(code, code) + (f' · {counts[code]} affecté{"s" if counts[code] > 1 else ""}'
                                               if counts[code] else '')) for code in codes if code in opened]
    missing = [code for code in codes if counts[code] and code not in known]
    action = request.POST.get('action')
    if action:
        exiger(writable(space))
    rates_form = RatesForm(request.POST if action == 'set_rates' else None, levels=choices, initial={
        'ac_session': session, 'levels': missing})
    if action == 'set_rates':
        exiger(space.can_edit)
        if rates_form.is_valid():
            data = rates_form.cleaned_data
            for level in data['levels']:
                SubsidyRate.objects.update_or_create(
                    institute=school, ac_session=data['ac_session'], level=level,
                    defaults=dict(amount=data['amount'], reference=data['reference'], updated_by=request.user))
            messages.success(request, 'Montants enregistrés. Les états déjà arrêtés ne changent pas.')
            return redirect('school_modules:subventions')
    form = None
    if session:
        form = StatementForm(request.POST if action == 'add_statement' else None,
                             instance=SubsidyStatement(institute=school, ac_session=session, created_by=request.user))
    carried_form = CarriedForm(request.POST if action == 'add_carried' else None, session=session,
                               instance=SubsidyStatement(institute=school, created_by=request.user))
    if action in ('add_statement', 'add_carried'):
        exiger(space.can_create)
        chosen = form if action == 'add_statement' else carried_form
        if not chosen:
            raise Http404
        if chosen.is_valid():
            new = chosen.save(commit=False)
            if action == 'add_carried':
                new.status, new.closed_by, new.closed_at = 'closed', request.user, timezone.now()
            new.save()
            if action == 'add_statement':
                _announce(request, *fill(new))
            else:
                messages.success(request, 'Report enregistré. Ajoutez les mandats et les versements reçus.')
            return redirect('school_modules:subvention', new.pk)
    elif action not in (None, 'set_rates'):
        raise PermissionDenied
    statements = with_totals(SubsidyStatement.objects.filter(institute=school).select_related('ac_session'))
    if 'export' in request.GET:
        exiger(space.can_export)
        return export_tabular_response('subvention-etat', [
            'Année', 'Période', 'Date', 'État', 'Attendu (FCFA)', 'Mandaté (FCFA)', 'Reçu (FCFA)', 'Écart (FCFA)',
            'Observation'], [[str(s.ac_session), s.label, s.reference_date, s.get_status_display(), s.expected,
                              s.mandated, s.received, s.gap, s.note] for s in statements], 'Subvention')
    active = [item for item in statements if item.status != 'cancelled']
    order = {code: rank for rank, code in enumerate(codes)}
    rates = sorted(SubsidyRate.objects.filter(institute=school).select_related('ac_session'),
                   key=lambda r: (-r.ac_session.year, order.get(r.level, 999), r.level))
    return render(request, 'school_modules/subventions.html', {
        'space': space, 'statements': statements, 'totals': balance(active), 'form': form, 'carried_form': carried_form,
        'rates_form': rates_form, 'rates': [(r, names.get(r.level, r.level)) for r in rates],
        'missing': [names.get(code, code) for code in missing], 'pupils': sum(counts.values()), 'action': action,
        'can_write': writable(space), 'session': session,
    })


def _announce(request, count, skipped):
    messages.success(request, f'{count} élève{"s" if count > 1 else ""} affecté{"s" if count > 1 else ""} sur cet état. '
                              'Vérifiez la liste, puis arrêtez l’état.')
    if skipped:
        messages.info(request, f'{skipped} élève{"s" if skipped > 1 else ""} non repris : d’autres états couvrent déjà '
                               'leur montant de l’année.')


def _act(request, space, statement, action):
    """Exécuter une action sur un état. Renvoie False si le formulaire doit être réaffiché."""
    draft = statement.status == 'draft'
    if action == 'refresh' and draft:
        exiger(space.can_edit)
        _announce(request, *fill(statement))
    elif action in ('exclude', 'include') and draft:
        exiger(space.can_edit)
        line = selected(statement.lines, request.POST.get('line'))
        if action == 'exclude':
            reason = _reason(request)
            if not reason:
                return True
            line.excluded, line.reason = True, reason
        elif covered(statement)[line.student_id] + statement.fraction > 1:
            messages.error(request, f'D’autres états couvrent déjà le montant de l’année pour {line.name}.')
            return True
        else:
            line.excluded, line.reason = False, ''
        line.save(update_fields=['excluded', 'reason'])
        messages.success(request, f'{line.name} : {"retiré de l’état" if line.excluded else "repris dans l’état"}.')
    elif action == 'close' and draft:
        exiger(space.can_edit)
        rates, names = rates_of(statement), level_names(space.school)
        lines = list(statement.lines.filter(excluded=False))
        bare = sorted({names.get(line.level, line.level) for line in lines if line.level not in rates})
        if not lines:
            messages.error(request, 'Cet état ne contient aucun élève.')
        elif bare:
            messages.error(request, 'Saisissez d’abord le montant officiel pour : ' + ', '.join(bare) + '.')
        else:
            for line in lines:
                line.amount = statement.due(rates[line.level])
            SubsidyLine.objects.bulk_update(lines, ['amount'], batch_size=500)
            statement.status, statement.closed_by, statement.closed_at = 'closed', request.user, timezone.now()
            statement.save()
            messages.success(request, 'État arrêté. La liste et les montants ne changent plus.')
    elif action == 'cancel' and statement.status != 'cancelled':
        exiger(space.can_edit)
        if statement.movements.filter(LIVE).exists():
            messages.error(request, 'Annulez d’abord les mandats et versements de cette période.')
            return True
        reason = _reason(request)
        if reason:
            statement.status, statement.cancel_reason = 'cancelled', reason
            statement.cancelled_by, statement.cancelled_at = request.user, timezone.now()
            statement.save()
            messages.success(request, 'État annulé. Il reste consultable.')
    elif action == 'cancel_movement':
        exiger(space.can_edit)
        move = selected(statement.movements.filter(LIVE), request.POST.get('movement'))
        reason = _reason(request)
        if reason:
            move.cancelled_by, move.cancelled_at, move.cancel_reason = request.user, timezone.now(), reason
            move.save()
            messages.success(request, 'Opération annulée. Elle reste dans l’historique et ne compte plus.')
    elif action == 'note' and statement.status != 'cancelled':
        exiger(space.can_edit)
        statement.note = request.POST.get('note', '').strip()[:250]
        statement.save(update_fields=['note', 'modified'])
        messages.success(request, 'Observation enregistrée.')
    else:
        raise PermissionDenied
    return True


@ecran(manages)
def subvention(request, space, pk):
    statement = selected(SubsidyStatement.objects.filter(institute=space.school).select_related(
        'ac_session', 'closed_by', 'cancelled_by'), str(pk))
    action = request.POST.get('action')
    form = None
    if statement.status == 'closed':
        form = MovementForm(request.POST if action == 'add_movement' else None, instance=SubsidyMovement(
            statement=statement, recorded_by=request.user))
    if action:
        exiger(writable(space))
        if action == 'add_movement':
            exiger(space.can_create and form)
            if form.is_valid():
                form.save()
                messages.success(request, f'{form.instance.get_kind_display()} : {money(form.instance.amount)} FCFA.')
                return redirect('school_modules:subvention', pk)
        else:
            _act(request, space, statement, action)
            return redirect('school_modules:subvention', pk)
    with_totals([statement])
    names = level_names(space.school)
    recap = summary(statement, names) if statement.nominative else []
    units = {row['code']: row['unit'] for row in recap}
    kind = request.GET.get('export')
    if kind:
        exiger(space.can_export and statement.nominative and (kind != 'pdf' or space.can_print))
        return _document(space, statement, recap, units, names, kind)
    lines = Paginator(statement.lines.order_by('excluded', 'classroom', 'name', 'pk'), 50).get_page(request.GET.get('page'))
    for line in lines:
        line.unit, line.level_name = units.get(line.level), names.get(line.level, line.level)
    return render(request, 'school_modules/subvention.html', {
        'space': space, 'statement': statement, 'recap': recap, 'lines': lines, 'form': form,
        'movements': statement.movements.select_related('recorded_by', 'cancelled_by'),
        'headcount': sum(row['count'] for row in recap), 'provisional': sum(row['total'] or 0 for row in recap),
        'unpriced': [row['level'] for row in recap if row['unit'] is None],
        'excluded': statement.lines.filter(excluded=True).count(), 'can_write': writable(space),
        'called': DailyAttendance.objects.filter(institute=space.school, day=statement.reference_date).exists(),
    })


def _document(space, statement, recap, units, names, kind):
    lines = list(statement.lines.filter(excluded=False))
    draft = '' if statement.status == 'closed' else {'draft': 'PROVISOIRE', 'cancelled': 'ANNULÉ'}[statement.status]
    name = f'etat-affectes-{statement.pk}'
    if kind != 'pdf':
        return export_tabular_response(
            name + ('-provisoire' if draft else ''),
            ['Matricule', 'Nom et prénoms', 'Né(e) le', 'Niveau', 'Classe', 'Montant (FCFA)', 'À vérifier'],
            [[x.matricule, x.name, x.birth_date, names.get(x.level, x.level), x.classroom, units.get(x.level), x.flag]
             for x in lines], draft or 'État nominatif')
    total = sum(row['total'] or 0 for row in recap)
    content = tableau_pdf(
        space.school, 'État nominatif des élèves affectés' + (f' ({draft})' if draft else ''), [
            f'Année scolaire {statement.ac_session} · {statement.label}',
            f'Élèves présents au {statement.reference_date:%d/%m/%Y} · Part du montant annuel : '
            f'{statement.get_share_display().lower()}',
            'Document préparé par l’établissement à partir de ses dossiers.'],
        ['N°', 'Matricule', 'Nom et prénoms', 'Né(e) le', 'Classe', 'Montant (FCFA)'],
        [[n, x.matricule or 'Sans', x.name, f'{x.birth_date:%d/%m/%Y}' if x.birth_date else '', x.classroom,
          'À saisir' if units.get(x.level) is None else money(units[x.level])] for n, x in enumerate(lines, 1)],
        [28, 80, 195, 62, 78, 80],
        [*[f'{row["level"]} : {row["count"]} élève(s)'
           + (f' x {money(row["unit"])} = {money(row["total"])} FCFA' if row['unit'] is not None else ', montant à saisir')
           for row in recap], f'Total : {len(lines)} élève(s), {money(total)} FCFA'])
    return HttpResponse(content, content_type='application/pdf', headers={
        'Content-Disposition': f'inline; filename="{name}.pdf"', 'X-Content-Type-Options': 'nosniff'})


def missing_pupils(space):
    """Élèves affectés de l'année absents de tout état en cours."""
    lines = SubsidyLine.objects.filter(student=OuterRef('pk'), statement__institute=space.school,
                                       statement__ac_session=space.session).exclude(statement__status='cancelled')
    return affected(space.current_students).filter(~Exists(lines))
