from datetime import date, datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from django_school_management.financial_documents.models import PayrollEntry
from django_school_management.financial_documents.payroll_rules import compute_all_retentions
from django_school_management.financial_documents.services import payroll_controls, resolve_institute
from .models import SchoolExpense
from .personnel_forms import NON_STAFF, BadgeForm, ClockForm, DayForm, ImportForm, PayrollForm, employees
from .personnel_models import ClockBadge, Payslip, StaffDay, ZKTimeConfig
from .workspace import workspace


def archive_entries(slip):
    return PayrollEntry.objects.filter(
        institute=slip.institute, employee_user=slip.user,
        period_year=slip.month.year, period_month=slip.month.month,
    )


@login_required
@never_cache
def payroll(request):
    space = workspace(request)
    resolve_institute(request, payroll=True, actions=('create',) if request.method == 'POST' else ())
    try:
        month = datetime.strptime(request.GET.get('month', ''), '%Y-%m').date()
    except ValueError:
        month = timezone.localdate().replace(day=1)
    form = PayrollForm(employees(space.school), request.POST if request.method == 'POST' else None,
                       initial={'month': month})
    if form.is_valid():
        slip = form.save(commit=False)
        slip.institute = space.school
        slip.employee_name = slip.user.get_full_name() or slip.user.username
        slip.prepared_by = request.user
        try:
            with transaction.atomic():
                get_object_or_404(employees(space.school).select_for_update(), pk=slip.user_id)
                if archive_entries(slip).exists():
                    raise ValidationError('Bulletin déjà archivé.')
                slip.save()
        except (IntegrityError, ValidationError):
            form.add_error(None, 'Un bulletin existe déjà pour ce salarié et ce mois.')
        else:
            return redirect('school_modules:payslip', pk=slip.pk)
    slips = Payslip.objects.filter(institute=space.school, month=month).order_by('employee_name')
    return render(request, 'school_modules/personnel/payroll.html', {
        'controls': payroll_controls(request),
        'space': space, 'form': form, 'month': month, 'slips': slips, 'net': sum(s.net for s in slips),
        'paid': sum(s.net for s in slips if s.expense_id),
    })


@login_required
@never_cache
@transaction.atomic
def payslip(request, pk):
    space = workspace(request)
    actions = ()
    if request.method == 'POST':
        actions = {'discard': ('delete',), 'pay': ('edit', 'create')}.get(request.POST.get('action'), ('edit',))
    resolve_institute(request, payroll=True, actions=actions)
    slip = get_object_or_404(Payslip.objects.select_for_update(), institute=space.school, pk=pk)
    statutory = compute_all_retentions(slip.base, slip.bonus)
    additional = slip.deductions - sum(statutory.values())
    if request.method == 'POST':
        action = request.POST.get('action')
        reference = request.POST.get('reference', '').strip()
        if action == 'discard' and not slip.approved_at:
            slip.delete()
            return redirect(reverse('school_modules:payroll') + '?month=' + slip.month.strftime('%Y-%m'))
        if action == 'approve' and not slip.approved_at:
            slip.approved_at = timezone.now()
            slip.approved_by = request.user
            slip.save()
            messages.success(request, 'Bulletin validé et verrouillé.')
        elif action == 'pay' and slip.approved_at and not slip.expense_id and 0 < len(reference) <= 80 and (
            request.POST.get('method', 'virement') in dict(PayrollEntry.PAYMENT_METHOD_CHOICES)
        ):
            if archive_entries(slip).exists() or additional < 0:
                messages.error(request, 'Vérifiez le bulletin existant et les retenues dans les documents financiers.')
                return redirect('school_modules:payslip', pk=pk)
            slip.expense = SchoolExpense.objects.create(
                institute=space.school, recorded_by=request.user, category='salaire',
                label=f'Salaire {slip.month:%m/%Y} · bulletin {slip.pk}',
                beneficiary=slip.employee_name[:150], amount=slip.net,
                expense_date=timezone.localdate(), note=reference,
            )
            # The official archive receives the actual payment date and expense only once.
            PayrollEntry.objects.create(
                institute=space.school, employee_user=slip.user, employee_name=slip.employee_name[:180],
                employee_matricule=slip.user.employee_or_student_id or '', employee_email=slip.user.email,
                job_title=slip.user.get_requested_role_display(), employee_address='',
                period_year=slip.month.year, period_month=slip.month.month,
                base_salary=slip.base, primes=slip.bonus, other_deductions=additional,
                payment_reference=reference, payment_date=slip.expense.expense_date,
                payment_method=request.POST.get('method', 'virement'),
                linked_expense=slip.expense, status=PayrollEntry.STATUS_PAID,
                created_by=slip.prepared_by, validated_by=slip.approved_by, validated_at=slip.approved_at,
                observations=slip.note, is_locked=True,
            )
            slip.reference = reference
            slip.save()
            messages.success(request, 'Paiement inscrit dans les dépenses.')
        else:
            messages.error(request, 'Transition impossible ou référence de règlement manquante.')
        return redirect('school_modules:payslip', pk=pk)
    days = StaffDay.objects.filter(institute=space.school, user=slip.user,
                                   date__year=slip.month.year, date__month=slip.month.month)
    return render(request, 'school_modules/personnel/payslip.html', {
        'controls': payroll_controls(request),
        'statutory': statutory, 'additional': additional, 'methods': PayrollEntry.PAYMENT_METHOD_CHOICES,
        'archive': archive_entries(slip).first() if slip.expense_id else None,
        'space': space, 'slip': slip, 'present': days.filter(status='present').count(),
        'absent': days.filter(status='absent').count(), 'leave': days.filter(status='leave').count(),
    })


@login_required
@never_cache
def staff_attendance_view(request):
    space = workspace(request)
    if not space.school or space.role in NON_STAFF:
        raise PermissionDenied
    users = employees(space.school)
    if not space.staff_time:
        users = users.filter(pk=request.user.pk)
    try:
        day = date.fromisoformat(request.GET.get('date', ''))
    except ValueError:
        day = timezone.localdate()
    posted = request.method == 'POST'
    form = DayForm(users, request.POST if posted else None, initial={'date': day})
    if posted and not space.staff_time:
        user = get_object_or_404(users)
        now = timezone.localtime()
        with transaction.atomic():
            record, created = StaffDay.objects.select_for_update().get_or_create(
                institute=space.school, user=user, date=now.date(),
                defaults={'arrival_time': now.time(), 'source': 'Personnel', 'recorded_by': user},
            )
            if not created:
                if record.source == 'Personnel' and not record.departure_time and record.arrival_time < now.time():
                    record.departure_time = now.time()
                    record.save()
                else:
                    messages.error(request, 'Journée déjà renseignée. Contactez la direction pour une correction.')
        return redirect('school_modules:staff_attendance')
    if form.is_valid():
        data = form.cleaned_data
        day = data.pop('date')
        StaffDay.objects.update_or_create(
            institute=space.school, user=data.pop('user'), date=day,
            defaults={**data, 'recorded_by': request.user, 'source': 'Manuel'},
        )
        messages.success(request, 'Journée enregistrée.')
        return redirect(reverse('school_modules:staff_attendance') + '?date=' + day.isoformat())
    records = {r.user_id: r for r in StaffDay.objects.filter(institute=space.school, date=day, user__in=users)}
    return render(request, 'school_modules/staff_attendance.html', {
        'space': space, 'date': day, 'today': timezone.localdate(), 'form': form,
        'rows': [(user, records.get(user.pk)) for user in users],
        'present': sum(r.status == 'present' for r in records.values()),
        'missing': len(users) - len(records),
    })


def preview_logs(school, days, users):
    # Only show the first ten staff-days. No uploaded records are kept between requests.
    sample = list(days)[:10]
    people = users.in_bulk({uid for uid, _ in sample})
    selected = Q()
    for uid, day in sample:
        selected |= Q(user_id=uid, date=day)
    existing = {
        (record.user_id, record.date): record
        for record in StaffDay.objects.filter(selected, institute=school)
    }
    for uid, day in sample:
        record = existing.get((uid, day))
        start, end = attendance_times(days[uid, day], record)
        if not record:
            status = 'Nouvelle journée'
        elif record.source != 'ZKTime':
            status = 'Saisie protégée'
            start, end = record.arrival_time, record.departure_time
        elif (record.arrival_time, record.departure_time) == (start, end):
            status = 'Inchangée'
        else:
            status = 'Mise à jour'
        yield people.get(uid), day, start, end, status


def attendance_times(times, record):
    combined = set(times)
    if record:
        combined.update(t for t in (record.arrival_time, record.departure_time) if t)
    return min(combined), max(combined) if len(combined) > 1 else None


def import_logs(school, days, operator):
    changed = skipped = 0
    for (uid, day), times in sorted(days.items()):
        record, created = StaffDay.objects.select_for_update().get_or_create(
            institute=school, user_id=uid, date=day, defaults={'source': 'ZKTime'},
        )
        if record.source != 'ZKTime':
            skipped += 1
            continue
        arrival, departure = attendance_times(times, record)
        if created or (arrival, departure) != (record.arrival_time, record.departure_time):
            record.arrival_time, record.departure_time = arrival, departure
            record.recorded_by = operator
            record.save()
            changed += 1
    return changed, skipped


@login_required
@never_cache
@transaction.atomic
def zktime(request):
    space = workspace(request)
    if not space.school or not space.staff_time:
        raise PermissionDenied
    school = space.school
    users = employees(school)
    config = ZKTimeConfig.objects.select_for_update().filter(institute=school).first()
    badges = ClockBadge.objects.filter(institute=school, user__in=users)
    action = request.POST.get('action')
    setup = ClockForm(request.POST if action == 'setup' else None, instance=config)
    badge = BadgeForm(users, request.POST if action == 'badge' else None)
    preview = []
    importing = action in ('upload', 'preview')
    upload = ImportForm(request.POST if importing else None, request.FILES if importing else None)
    if setup.is_valid():
        ZKTimeConfig.objects.update_or_create(institute=school, defaults=setup.cleaned_data)
        messages.success(request, 'Pointeuse configurée.')
        return redirect('school_modules:zktime')
    if badge.is_valid():
        try:
            with transaction.atomic():
                ClockBadge.objects.update_or_create(
                    institute=school, user=badge.cleaned_data['user'], defaults={'badge': badge.cleaned_data['badge']},
                )
        except IntegrityError:
            badge.add_error('badge', 'Matricule déjà attribué.')
        else:
            return redirect('school_modules:zktime')
    if upload.is_valid():
        try:
            days = upload.read_logs(config, users)
        except ValidationError as error:
            upload.add_error('file', error)
        else:
            if action == 'preview':
                preview = list(preview_logs(school, days, users))
                messages.info(request, (
                    f'Fichier valide. {sum(map(len, days.values()))} passage(s) distinct(s) pour '
                    f'{len(days)} journée(s) et {len({uid for uid, _ in days})} salarié(s). '
                    'Aucune modification. Sélectionnez à nouveau le fichier pour l’importer.'
                ))
            else:
                changed, skipped = import_logs(school, days, request.user)
                messages.success(request, (
                    f'{changed} journée(s) mise(s) à jour, {len(days) - changed - skipped} inchangée(s), '
                    f'{skipped} saisie(s) manuelle(s) protégée(s).'
                ))
                return redirect('school_modules:zktime')
    return render(request, 'school_modules/personnel/zktime.html', {
        'space': space, 'config': config, 'setup': setup, 'badge': badge, 'upload': upload,
        'preview': preview, 'badges': badges.select_related('user').order_by('badge'),
    })
