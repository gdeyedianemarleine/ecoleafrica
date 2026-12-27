"""Catalogues, barèmes, variables, configuration collective, import et réglages."""
import json
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from django_school_management.school_modules.personnel_forms import employees

from ..forms import AccountForm, GridForm, RightForm, RubricForm, ScaleForm, SettingsForm, VariableForm
from ..models import (
    AccountMapping, MonthlyVariable, PayrollImport, PayrollRight, PayrollSettings, RegulatoryScale, Rubric, SalaryGrid,
    StaffFile,
)
from ..reference_ci import REQUIRED
from ..rights import SALARY_VIEW, allow, capabilities
from ..services import excel, exports, ledger, salaries, setup, variables
from ..services.audit import log, snapshot
from ..services.runs import eligible
from .common import attempt, back, day_of, form_errors, month_of, page


def edit(request, form, title, target, action, **context):
    """Création ou modification d’un élément de catalogue, avec trace d’audit."""
    before = snapshot(type(form.instance).objects.filter(pk=form.instance.pk).first()) if form.instance.pk else {}
    if request.method == 'POST' and form.is_valid():
        if hasattr(form.instance, 'created_by_id') and not form.instance.pk:
            form.instance.created_by = request.user
        saved = form.save()
        log(request.school, request.user, action.lower(), saved, before=before, request=request)
        messages.success(request, 'Enregistré.')
        return redirect(target)
    return page(request, 'form', form=form, title=title, action=action, cancel=target, **context)


# Grilles et rubriques

@allow('salary', 'salary_approve', 'compute')
@require_GET
def grids(request):
    return page(request, 'grids', grids=SalaryGrid.objects.filter(institute=request.school))


@allow('salary')
def grid_edit(request, pk=None):
    grid = get_object_or_404(SalaryGrid, institute=request.school, pk=pk) if pk else None
    if grid and grid.salaryprofile_set.exists():
        messages.info(request, 'Cette grille est déjà attribuée. Une modification ne change pas les salaires existants.')
    return edit(request, GridForm(request.POST or None, instance=grid, school=request.school),
                grid.name if grid else 'Nouvelle grille salariale', 'payroll:grids', 'Enregistrer la grille')


@allow('compute', 'salary', 'salary_approve')
@require_GET
def rubrics(request):
    items = Rubric.objects.filter(institute=request.school).select_related('replaces').annotate(
        users=Count('assignments', filter=Q(assignments__status='approved')))
    return page(request, 'rubrics', rubrics=items)


@allow('compute')
def rubric_edit(request, pk=None):
    item = get_object_or_404(Rubric, institute=request.school, pk=pk) if pk else None
    return edit(request, RubricForm(request.POST or None, instance=item, school=request.school),
                item.label if item else 'Nouvelle rubrique', 'payroll:rubrics', 'Enregistrer la rubrique')


# Barèmes

@allow('scales', 'compute', 'approve')
@require_GET
def scales(request):
    today = timezone.localdate()
    chosen = setup.applicable_scales(request.school, today)
    items = list(RegulatoryScale.objects.filter(institute=request.school).select_related('validated_by'))
    for s in items:
        s.current = code_ok = chosen.get(s.code) == s
        s.pretty = json.dumps(s.parameters, ensure_ascii=False, indent=1)
        s.expired = not code_ok and s.valid_to and s.valid_to < today
    return page(request, 'scales', scales=items, missing=[v for k, v in REQUIRED.items() if k not in chosen])


@allow('scales')
def scale_edit(request, pk=None):
    source = get_object_or_404(RegulatoryScale, institute=request.school, pk=pk) if pk else None
    if source and source.status != 'proposed':
        source = RegulatoryScale(**{f: getattr(source, f) for f in (
            'code', 'label', 'kind', 'parameters', 'beneficiary', 'source')}, valid_from=timezone.localdate())
    form = ScaleForm(request.POST or None, instance=source, school=request.school)
    if not form.instance.pk and request.method == 'POST' and form.is_valid():
        form.instance.version = setup.next_version(request.school, form.cleaned_data['code'])
    return edit(request, form, 'Barème réglementaire', 'payroll:scales', 'Enregistrer le barème',
                notice='Le barème reste « À valider » jusqu’à l’avis d’un professionnel compétent en Côte d’Ivoire.')


@allow('scales')
@require_POST
def scale_validate(request, pk):
    scale = get_object_or_404(RegulatoryScale, institute=request.school, pk=pk)
    attempt(request, f'{scale.label} : version {scale.version} validée.', setup.validate_scale, scale, request.user,
            request.POST.get('name', ''), request.POST.get('reference', ''))
    return redirect('payroll:scales')


@allow('compute', 'scales', 'staff')
@require_POST
def initialize(request):
    count = setup.initialize(request.school, request.user, request)
    messages.success(request, f'{count} éléments ajoutés. Les barèmes restent à valider.' if count else 'Rien à ajouter.')
    return redirect('payroll:home')


# Variables du mois

def variable_kinds(caps):
    return [k for k, _ in MonthlyVariable.KINDS if MonthlyVariable(kind=k).capability in caps]


@allow('hours', 'staff', 'compute')
def monthly(request):
    period, caps = month_of(request), capabilities(request)
    # Le comptable peut saisir toutes les variables, mais chaque nature garde son valideur.
    own = variable_kinds(caps)
    kinds = [k for k, _ in MonthlyVariable.KINDS] if 'compute' in caps else own
    form = VariableForm(request.POST or None, school=request.school, period=period,
                        kinds=kinds if 'compute' in caps else [k for k in own if k != 'overtime'])
    if 'compute' not in caps:
        # Les tarifs sont des données salariales : le directeur des études valide des quantités.
        form.fields.pop('rate')
    if request.method == 'POST' and form.is_valid():
        if attempt(request, 'Élément enregistré, à valider.',
                   lambda request: variables.record(form.instance, request.user, request)):
            return back(request, 'payroll:monthly', mois=f'{period:%Y-%m}')
    items = MonthlyVariable.objects.filter(institute=request.school, period=period, kind__in=kinds).select_related(
        'staff', 'created_by', 'validated_by').order_by('staff__last_name', 'kind')
    items = list(items)
    for item in items:
        item.mine = item.status == 'draft' and item.kind in own
    return page(request, 'monthly', period=period, form=form, items=items, waiting=sum(i.mine for i in items),
                show_rate='compute' in caps)


@allow('hours', 'staff', 'compute')
@require_POST
def monthly_collect(request):
    period = month_of(request)
    count = variables.collect(request.school, period, request.user, request)
    messages.success(request, f'{count} élément(s) repris des présences et de l’emploi du temps, à valider.' if count else
                     'Aucun nouvel élément dans les présences ou l’emploi du temps.')
    return back(request, 'payroll:monthly', mois=f'{period:%Y-%m}')


@allow('hours', 'staff', 'compute')
@require_POST
def monthly_decide(request):
    period, approved = month_of(request), request.POST.get('decision') == 'approve'
    ids = [i for i in request.POST.getlist('item') if i.isdigit()]
    items = MonthlyVariable.objects.filter(institute=request.school, period=period, pk__in=ids)
    count = variables.decide(items, request.user, capabilities(request), approved, request)
    messages.success(request, f'{count} élément(s) {"validé(s)" if approved else "refusé(s)"}.')
    return back(request, 'payroll:monthly', mois=f'{period:%Y-%m}')


# Configuration collective

@allow(*SALARY_VIEW)
@require_GET
def collective(request):
    period = month_of(request)
    return page(request, 'collective', period=period, rows=salaries.grid_rows(request.school, period),
                grids=SalaryGrid.objects.filter(institute=request.school, active=True),
                rubrics=Rubric.objects.filter(institute=request.school, active=True))


@allow('salary')
@require_POST
def collective_save(request):
    try:
        data = json.loads(request.body)
        rows, commit = data['rows'], bool(data.get('commit'))
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows) or len(rows) > 5000:
            raise ValueError
        effective = timezone.datetime.fromisoformat(data['effective_from']).date()
        result = salaries.apply_grid(request.school, request.user, rows, effective, str(data.get('reason') or '')[:250],
                                     commit=commit, request=request)
    except ValidationError as error:
        return JsonResponse({'error': ' '.join(error.messages)}, status=400)
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'Données illisibles. Rechargez la page.'}, status=400)
    if commit:
        messages.success(request, f'{result["changes"]} modification(s) enregistrée(s), à approuver.')
    return JsonResponse(result)


def decimal_of(request, name, blank=None):
    raw = request.POST.get(name, '').replace(' ', '').replace(',', '.')
    if not raw:
        return blank
    try:
        value = Decimal(raw)
        if not value.is_finite() or not 0 <= value < 10**9:
            raise InvalidOperation
        return value
    except InvalidOperation:
        raise ValidationError('Montant ou pourcentage incorrect.') from None


@allow('salary')
@require_POST
def collective_action(request):
    """Augmentation, grille ou rubrique appliquée aux salariés cochés."""
    ids = [i for i in request.POST.getlist('staff') if i.isdigit()]
    people = list(StaffFile.objects.filter(institute=request.school, pk__in=ids).exclude(status='left'))
    action, reason = request.POST.get('action'), request.POST.get('reason', '').strip()[:250]

    def run(request):
        if not people or not reason:
            raise ValidationError('Sélectionnez au moins un salarié et indiquez le motif.')
        start = day_of(request, 'effective_from')
        if start.day != 1:
            raise ValidationError('La date d’effet collective doit être le premier jour d’un mois.')
        if action == 'raise':
            percent, amount = decimal_of(request, 'percent', Decimal(0)), decimal_of(request, 'amount', Decimal(0))
            if not percent and not amount:
                raise ValidationError('Indiquez un pourcentage ou un montant.')
            salaries.bulk_raise(request.school, request.user, people, percent, amount, start, reason, request)
        elif action == 'grid':
            grid = get_object_or_404(SalaryGrid, institute=request.school, pk=request.POST.get('grid') or 0, active=True)
            salaries.assign_grid(grid, people, request.user, start, reason, request)
        elif action == 'rubric':
            rubric = get_object_or_404(Rubric, institute=request.school, pk=request.POST.get('rubric') or 0, active=True)
            end = day_of(request, 'end') if request.POST.get('end') else None
            salaries.assign_rubric(rubric, people, request.user, decimal_of(request, 'amount'), start, end, reason, request)
        else:
            raise Http404

    attempt(request, f'Modification proposée pour {len(people)} salarié(s). Elle reste à approuver.', run)
    return redirect('payroll:collective')


@allow(*SALARY_VIEW, export=True)
@require_GET
def collective_export(request):
    period = month_of(request)
    columns = [('Matricule', 'matricule'), ('Nom', 'name'), ('Fonction', 'function'), ('Contrat', 'contract'),
               ('Salaire de base', 'base_salary'), ('Taux horaire', 'hourly_rate'), ('Transport', 'transport'),
               ('Logement', 'housing'), ('Ancienneté', 'seniority'), ('Autres primes', 'other'), ('Avantages', 'benefits'),
               ('Profil fiscal', 'tax_profile'), ('Profil social', 'social_profile'), ('Avances', 'advances'),
               ('Autres retenues', 'withheld'), ('Brut estimé', 'gross'), ('Net estimé', 'net'), ('Statut', 'state')]
    states = {'ready': 'Prêt', 'pending': 'À approuver', 'blocked': 'À compléter'}
    rows = [[states[r[k]] if k == 'state' else r[k] for _, k in columns] for r in salaries.grid_rows(request.school, period)]
    log(request.school, request.user, 'export des salaires', after={'lignes': len(rows)}, request=request)
    return exports.workbook_response([('Configuration', [c[0] for c in columns], rows)], f'salaires-{period:%Y-%m}')


# Import Excel

@allow('salary')
def imports(request):
    if request.method == 'POST':
        upload = request.FILES.get('file')
        if not upload:
            messages.error(request, 'Choisissez un fichier.')
        else:
            try:
                return redirect('payroll:import_detail', excel.preview(request.school, request.user, upload).pk)
            except ValidationError as error:
                messages.error(request, ' '.join(error.messages))
        return redirect('payroll:imports')
    return page(request, 'imports', imports=PayrollImport.objects.filter(institute=request.school).order_by('-pk')[:20])


@allow('salary', export=True)
@require_GET
def import_template(request):
    return exports.attach(excel.template(request.school), 'modele-paie.xlsx', exports.XLSX)


@allow('salary')
def import_detail(request, pk):
    item = get_object_or_404(PayrollImport, institute=request.school, pk=pk)
    if request.method == 'POST':
        attempt(request, 'Import enregistré. Les salaires, primes et retenues restent à approuver.', excel.apply, item, request.user)
        return redirect('payroll:import_detail', pk)
    return page(request, 'import_detail', item=item)


# Réglages, comptes et habilitations

@allow('rights', 'accounting')
def preferences(request):
    caps = capabilities(request)
    current = PayrollSettings.of(request.school)
    form = SettingsForm(request.POST if 'save_settings' in request.POST else None, instance=current, school=request.school)
    if 'rights' not in caps:
        for field in form.fields.values():
            field.disabled = True
    if request.method == 'POST':
        if 'save_settings' in request.POST:
            if 'rights' not in caps:
                raise PermissionDenied
            before = snapshot(PayrollSettings.objects.get(pk=current.pk))
            if form.is_valid():
                form.save()
                log(request.school, request.user, 'réglages de paie', current, before=before, request=request)
                messages.success(request, 'Réglages enregistrés.')
                return redirect('payroll:preferences')
        else:
            if 'accounting' not in caps:
                raise PermissionDenied
            forms_ = [AccountForm({'account': request.POST.get(f'account_{m.pk}', m.account)}, instance=m, school=request.school)
                      for m in AccountMapping.objects.filter(institute=request.school)]
            if not all([f.is_valid() for f in forms_]):
                messages.error(request, 'Un compte ne contient que des chiffres.')
            else:
                changed = [f for f in forms_ if f.has_changed()]
                for f in changed:
                    before = snapshot(AccountMapping.objects.get(pk=f.instance.pk))
                    f.save()
                    log(request.school, request.user, 'compte comptable', f.instance, before=before, request=request)
                if 'validate' in request.POST:
                    ledger.validate_accounts(request.school, request.user, request)
                    messages.success(request, 'Plan de comptes validé.')
                else:
                    if changed:
                        PayrollSettings.objects.filter(pk=current.pk).update(accounts_validated_at=None, accounts_validated_by=None)
                    messages.success(request, 'Comptes enregistrés, à valider.')
            return redirect('payroll:preferences')
    return page(request, 'preferences', form=form, settings=current,
                accounts=AccountMapping.objects.filter(institute=request.school))


@allow('rights')
def rights(request):
    users = get_user_model().objects.filter(pk__in=employees(request.school))
    form = RightForm(request.POST or None, school=request.school, users=users)
    if request.method == 'POST' and form.is_valid():
        user, capability, value = (form.cleaned_data[k] for k in ('user', 'capability', 'granted'))
        if user == request.user:
            messages.error(request, 'Une autre personne habilitée doit modifier vos propres droits.')
        else:
            old = PayrollRight.objects.filter(institute=request.school, user=user, capability=capability).first()
            before = snapshot(old)
            item, _ = PayrollRight.objects.update_or_create(
                institute=request.school, user=user, capability=capability, defaults={'granted': value})
            log(request.school, request.user, 'habilitation', item, before=before, request=request)
            messages.success(request, 'Habilitation enregistrée.')
        return redirect('payroll:rights')
    return page(request, 'rights', form=form, items=PayrollRight.objects.filter(institute=request.school).select_related('user'))


@allow('rights')
@require_POST
def right_reset(request, pk):
    item = get_object_or_404(PayrollRight, institute=request.school, pk=pk)
    if item.user_id == request.user.pk:
        raise PermissionDenied
    log(request.school, request.user, 'retour aux droits du rôle', before=snapshot(item), request=request)
    item.delete()
    return redirect('payroll:rights')
