import uuid
from functools import wraps
from datetime import date
from decimal import Decimal
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator

from .workspace import workspace
from .fee_rules import TUITION_ERROR, billing_students, level_code, preview, student_terms
from .billing import PAYABLE, balances, payment_parts, settle
from .forms import InvoiceLine, ReceiptForm, ClosingForm

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum, Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_safe

from django_school_management.academics.models import AcademicSession, Department, Batch
from django_school_management.students.models import Student

from .models import (
    CYCLE_CHOICES,
    STATUT_ELEVE_CHOICES,
    AutoReminderSchedule,
    FeeConfig,
    FeeInvoice,
    FeeReduction,
    InKindFee,
    SMSMessage,
    SchoolExpense,
    StaffAttendance,
    TuitionPayment,
    # ECOLE PRO AFRICA - Nouveaux modèles
    FeeSchedule,
    PaymentAllocation,
    CashRegisterSession,
    CashMovement,
    CashCount,
    SMSTransactionNotification,
    PaymentAuditLog,
)
from .services import calculate_sms_segments

# Import forms for use in views
from .forms import (
    FeeScheduleForm,
    FeeInvoiceForm,
    CashRegisterSessionForm,
    CashMovementForm,
    BulkSMSForm,
    RefundForm,
)

User = get_user_model()


# =====================================================================
# 7. COMPTABILITE & PARAMETRAGE CAISSE
# =====================================================================


def finance_required(view):
    @login_required
    @wraps(view)
    def checked(request, *args, **kwargs):
        request.space = workspace(request)
        if not request.space.finance:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return checked


def school_expenses(school):
    return SchoolExpense.objects.filter(Q(institute=school) | Q(institute=None, recorded_by__institute=school))


def legacy_balances(space):
    # Ne jamais utiliser le tarif d’une autre classe ou d’une autre affectation.
    prices = {}
    for config in FeeConfig.objects.filter(department__institute=space.school).order_by('modified'):
        level = level_code(config.niveau_label) if config.niveau_label else ''
        assigned = config.statut == 'Affecté'
        key = (config.department_id, config.ac_session_id, level, assigned)
        prices[key] = {
            'inscription': config.droit_inscription,
            'autres': config.autres_frais,
            'scolarite': 0 if assigned else config.scolarite_annuelle,
        }

    def amounts_by_type(queryset, field):
        rows = queryset.filter(student__in=space.students).order_by().values(
            'student_id', field
        ).annotate(total=Sum('amount'))
        return {(row['student_id'], row[field]): row['total'] for row in rows}

    payments = amounts_by_type(TuitionPayment.objects.filter(is_deleted=False), 'payment_type')
    reductions = amounts_by_type(FeeReduction.objects.filter(is_active=True), 'reduction_type')
    for student in billing_students(space.students):
        level, status = student_terms(student)
        department = student.admission_student.choosen_department_id
        keys = ((department, year, lvl, status == 'assigned')
                for year in (student.ac_session_id, None) for lvl in (level, ''))
        fees = next((prices[key] for key in keys if key in prices), {})
        if not fees:
            continue
        # Un versement de scolarité ne solde pas automatiquement des droits d’inscription.
        paid = reduction = 0
        for kind, due in fees.items():
            discount = min(due, reductions.get((student.pk, kind), 0))
            reduction += discount
            paid += min(due - discount, payments.get((student.pk, kind), 0))
        total = sum(fees.values())
        yield dict(student=student, du=total, paid=paid, reduction=reduction, reste=total-paid-reduction)


@finance_required
def comptabilite_hub(request):
    if request.method == 'POST':
        action = request.POST.get('action')

        if action in ('record_payment', 'add_reduction', 'add_expense'):
            try:
                amount = forms.IntegerField(min_value=1, max_value=9999999999).clean(request.POST.get('amount'))
            except ValidationError:
                messages.error(request, "Indiquez un montant entier et positif en FCFA.")
                return redirect('school_modules:comptabilite_hub')
        if action in ('record_payment', 'add_reduction'):
            student = get_object_or_404(request.space.students, pk=request.POST.get('student'))
            if action == 'record_payment':
                kind = request.POST.get('payment_type', 'scolarite')
                choices = TuitionPayment.PAYMENT_TYPE_CHOICES
            else:
                kind = request.POST.get('reduction_type', 'scolarite')
                choices = FeeReduction.REDUCTION_TYPE_CHOICES
            if kind not in dict(choices) or (kind == 'scolarite' and student_terms(student)[1] == 'assigned'):
                messages.error(request, TUITION_ERROR if kind == 'scolarite' else 'Poste inconnu.')
                return redirect('school_modules:comptabilite_hub')
        if action == 'record_payment':
            receipt = f"REC-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
            TuitionPayment.objects.create(
                receipt_number=receipt,
                student=student,
                payment_type=request.POST.get('payment_type', 'scolarite'),
                amount=amount,
                payment_method=request.POST.get('payment_method', 'especes'),
                note=request.POST.get('note', ''),
                recorded_by=request.user,
            )
            messages.success(request, f"Versement enregistré (Reçu {receipt}).")
            return redirect('school_modules:comptabilite_hub')

        if action == 'soft_delete_payment':
            from django_school_management.financial_documents.services import cancel_receipts

            p = get_object_or_404(
                TuitionPayment.objects.filter(
                    student__admission_student__choosen_department__institute=request.space.school
                ),
                pk=request.POST.get('payment_id'),
            )
            p.is_deleted = True
            p.deleted_by = request.user
            p.deleted_at = timezone.now()
            with transaction.atomic():
                p.save(update_fields=['is_deleted', 'deleted_by', 'deleted_at'])
                cancel_receipts(p, request.space.school, request)
            messages.warning(request, f"Versement {p.receipt_number} supprimé (archivé).")
            return redirect('school_modules:comptabilite_hub')

        if action == 'add_reduction':
            FeeReduction.objects.create(
                student=student,
                reduction_type=request.POST.get('reduction_type', 'scolarite'),
                amount=amount,
                reason=request.POST.get('reason', ''),
                granted_by=request.user,
            )
            messages.success(request, 'Réduction enregistrée.')
            return redirect('school_modules:comptabilite_hub')

        if action == 'cancel_reduction':
            r = get_object_or_404(
                FeeReduction.objects.filter(
                    student__admission_student__choosen_department__institute=request.space.school
                ),
                pk=request.POST.get('reduction_id'),
            )
            r.is_active = False
            r.save(update_fields=['is_active'])
            messages.info(request, 'Réduction annulée.')
            return redirect('school_modules:comptabilite_hub')

        if action == 'add_expense':
            SchoolExpense.objects.create(
                institute=request.space.school,
                category=request.POST.get('category', 'ordinaire'),
                label=request.POST.get('label', 'Dépense'),
                beneficiary=request.POST.get('beneficiary', ''),
                amount=amount,
                note=request.POST.get('note', ''),
                recorded_by=request.user,
            )
            messages.success(request, 'Dépense / salaire enregistré.')
            return redirect('school_modules:comptabilite_hub')

        if action == 'add_inkind':
            InKindFee.objects.create(
                student=get_object_or_404(request.space.students, pk=request.POST.get('student')),
                item_name=request.POST.get('item_name', 'Rame de papier'),
                quantity=int(request.POST.get('quantity') or 1),
                note=request.POST.get('note', ''),
            )
            messages.success(request, 'Frais en nature enregistré.')
            return redirect('school_modules:comptabilite_hub')

        if action == 'add_reminder':
            AutoReminderSchedule.objects.create(
                title=request.POST.get('title', 'Relance mensuelle'),
                day_of_month=int(request.POST.get('day_of_month') or 25),
                message_template=request.POST.get('message_template', ''),
                created_by=request.user,
            )
            messages.success(request, 'Relance automatique programmée.')
            return redirect('school_modules:comptabilite_hub')

        if action == 'mark_dropped':
            st = get_object_or_404(request.space.students, pk=request.POST.get('student_id'))
            st.is_dropped = True
            st.save(update_fields=['is_dropped'])
            messages.warning(request, f"{st.admission_student.name} marqué comme abandon.")
            return redirect('school_modules:comptabilite_hub')

        if action == 'send_bulk_arrears_sms':
            sent_relances = 0
            for row in legacy_balances(request.space):
                st, amount = row['student'], row['reste']
                if amount <= 0:
                    continue
                profile = getattr(st, 'extended_profile', None)
                phone = (getattr(profile, 'whatsapp_correspondant', '') or st.guardian_mobile
                         or st.admission_student.guardian_mobile_number or '').strip()
                if phone:
                    body = f"{request.space.school.name} · {st.admission_student.name} · Solde restant de {amount:.0f} FCFA."
                    SMSMessage.objects.create(
                        institute=request.space.school, direction='outbound', category='relance', status='pending', recipient_phone=phone,
                        recipient_name=st.admission_student.name, student=st, body=body,
                        sms_count=max(1, calculate_sms_segments(body)['segments']), sent_by=request.user,
                    )
                    sent_relances += 1
            messages.success(request, f"{sent_relances} SMS de relance en attente.")
            return redirect('school_modules:comptabilite_hub')

    query = (request.GET.get('q') or '').strip()
    payments_qs = (
        TuitionPayment.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
        )
        .filter(is_deleted=False)
        .select_related('student__admission_student')
    )
    if query:
        payments_qs = payments_qs.filter(
            Q(receipt_number__icontains=query) | Q(student__admission_student__name__icontains=query)
        )

    dropped_students = (
        Student._base_manager.filter(
            admission_student__choosen_department__institute=request.space.school, is_dropped=True
        )
        .select_related('admission_student')
        .prefetch_related('tuition_payments')[:40]
    )
    fee_configs = (
        FeeConfig.objects.filter(department__institute=request.space.school).select_related('department').all()
    )

    reliquats = list(legacy_balances(request.space))
    unpaid_students = [row['student'] for row in reliquats if row['reste'] and not row['paid']]

    total_recettes = (
        TuitionPayment.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
        )
        .filter(is_deleted=False)
        .aggregate(s=Sum('amount'))['s']
        or 0
    )
    paid_invoices = PaymentAllocation.objects.filter(
        student__admission_student__choosen_department__institute=request.space.school,
        transaction_status='completed',
    ).aggregate(total=Sum('amount'))['total'] or 0
    total_recettes += paid_invoices
    total_depenses = school_expenses(request.space.school).aggregate(s=Sum('amount'))['s'] or 0
    total_reductions = (
        FeeReduction.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
        )
        .filter(is_active=True)
        .aggregate(s=Sum('amount'))['s']
        or 0
    )

    return render(
        request,
        'school_modules/comptabilite_hub.html',
        {
            'students': request.space.students.select_related('admission_student').all()[:100],
            'payments': payments_qs[:60],
            'deleted_payments': TuitionPayment.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            )
            .filter(is_deleted=True)
            .select_related('student__admission_student', 'deleted_by')[:40],
            'dropped_students': dropped_students,
            'reliquats': reliquats,
            'fee_configs': fee_configs,
            'reductions': FeeReduction.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            )
            .select_related('student__admission_student')
            .all()[:40],
            'expenses': school_expenses(request.space.school)[:40],
            'inkind_fees': InKindFee.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            )
            .select_related('student__admission_student')
            .all()[:40],
            'reminders': AutoReminderSchedule.objects.filter(created_by__institute=request.space.school),
            'unpaid_students': unpaid_students,
            'total_recettes': total_recettes,
            'paid_invoices': paid_invoices,
            'total_depenses': total_depenses,
            'total_reductions': total_reductions,
            'solde_net': total_recettes - total_depenses,
            'query': query,
        },
    )


@finance_required
def fee_config_view(request):
    """Paramétrage caisse : droits d'inscription et scolarité par cycle et statut."""
    if request.method == 'POST':
        if not request.POST.get('department'):
            messages.error(request, "Choisissez une classe pour ce tarif.")
            return redirect('school_modules:fee_config')
        try:
            amounts = {
                key: forms.IntegerField(min_value=0, max_value=9999999999).clean(request.POST.get(key) or 0)
                for key in ('droit_inscription', 'scolarite_annuelle', 'autres_frais')
            }
            if request.POST.get('statut') not in dict(STATUT_ELEVE_CHOICES):
                raise ValidationError("Choisissez le statut d’affectation.")
            if request.POST['statut'] == 'Affecté' and amounts['scolarite_annuelle']:
                raise ValidationError(TUITION_ERROR)
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return redirect('school_modules:fee_config')
        FeeConfig.objects.create(
            cycle=request.POST.get('cycle', 'SECONDAIRE GENERAL'),
            statut=request.POST.get('statut', 'Affecté'),
            department=get_object_or_404(
                Department, institute=request.space.school, pk=request.POST.get('department')
            ),
            niveau_label=request.POST.get('niveau_label', ''),
            **amounts,
        )
        messages.success(request, "Tarif d'inscription et de scolarité enregistré.")
        return redirect('school_modules:fee_config')

    return render(
        request,
        'school_modules/fee_config.html',
        {
            'configs': FeeConfig.objects.filter(department__institute=request.space.school)
            .select_related('department')
            .all(),
            'cycles': CYCLE_CHOICES,
            'statuts': STATUT_ELEVE_CHOICES,
            'departments': Department.objects.filter(institute=request.space.school),
        },
    )


@finance_required
@never_cache
def print_receipt_view(request, pk):
    payment = get_object_or_404(
        TuitionPayment.objects.filter(
            is_deleted=False, student__admission_student__choosen_department__institute=request.space.school
        ).select_related('student__admission_student'),
        pk=pk,
    )
    institute = request.space.school
    return render(
        request,
        'school_modules/print_receipt.html',
        {
            'payment': payment,
            'institute': institute,
        },
    )


# =====================================================================
# 8. AUTRES ACTIONS & ARRIVEES/SORTIES DU PERSONNEL
# =====================================================================


@login_required
def autres_actions_hub(request):
    return render(
        request,
        'school_modules/autres_actions_hub.html',
        {
            'departments': workspace(request).populated_departments(),
        },
    )


@login_required
def staff_attendance_view(request):
    space = workspace(request)
    if not space.school or space.role in ('student', 'parent'):
        raise PermissionDenied
    users = User.objects.filter(institute=space.school, is_active=True, is_superuser=False)
    if not space.management:
        users = users.filter(pk=request.user.pk)
    if request.method == 'POST':
        StaffAttendance.objects.create(
            user=get_object_or_404(users, pk=request.POST.get('user') or request.user.pk),
            date=request.POST.get('date') or timezone.now().date(),
            arrival_time=request.POST.get('arrival_time') or None,
            departure_time=request.POST.get('departure_time') or None,
            note=request.POST.get('note', ''),
        )
        messages.success(request, 'Pointage enregistré.')
        return redirect('school_modules:staff_attendance')

    return render(
        request,
        'school_modules/staff_attendance.html',
        {
            'records': StaffAttendance.objects.filter(user__in=users).select_related('user')[:60],
            'users': users,
        },
    )


# =====================================================================
# 9. ESPACE DU PERSONNEL
# =====================================================================


@login_required
def espace_personnel_hub(request):
    space = workspace(request)
    if not space.school:
        raise PermissionDenied
    if request.method == 'POST' and request.POST.get('action') == 'update_my_info':
        u = request.user
        u.first_name = request.POST.get('first_name', u.first_name)
        u.last_name = request.POST.get('last_name', u.last_name)
        try:
            email = forms.EmailField().clean(request.POST.get('email', u.email))
            if User.objects.filter(email__iexact=email).exclude(pk=u.pk).exists():
                raise ValidationError('Adresse déjà attribuée.')
        except ValidationError:
            messages.error(request, "Adresse e-mail non valide ou déjà utilisée.")
            return redirect('school_modules:espace_personnel')
        u.email = email
        u.save(update_fields=['first_name', 'last_name', 'email'])
        messages.success(request, 'Vos informations personnelles ont été mises à jour.')
        return redirect('school_modules:espace_personnel')

    if not space.management:
        return render(request, 'school_modules/espace_personnel.html')
    from .planning import planning_assignments
    assignments = planning_assignments(space)
    return render(
        request,
        'school_modules/espace_personnel.html',
        {
            'secondary_assignments': assignments.filter(
                cycle='SECONDAIRE GENERAL'
            ).select_related('teacher', 'subject', 'department')[:20],
            'primary_assignments': assignments.filter(
                cycle='PRIMAIRE'
            ).select_related('teacher', 'subject', 'department')[:20],
            'admin_users': User.objects.filter(
                institute=space.school,
                is_superuser=False,
                requested_role__in=['admin', 'academic_officer', 'editor'],
            )[:20],
            'teachers_count': space.teachers.count(),
        },
    )


# =====================================================================
# 12. ARCHIVES
# =====================================================================


@login_required
def archives_hub(request):
    from django.contrib.auth.models import Group

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_archive_session':
            year_val = request.POST.get('year')
            if year_val and str(year_val).isdigit():
                sess, created = AcademicSession.objects.get_or_create(
                    year=int(year_val),
                    defaults={'created_by': request.user},
                )
                if created:
                    messages.success(request, f"Session d'archive {sess} créée.")
                else:
                    messages.info(request, f"La session {sess} existe déjà.")
            return redirect('school_modules:archives_hub')

        if action == 'add_archive_login':
            username = (request.POST.get('username') or '').strip()
            password = (request.POST.get('password') or '').strip()
            email = (request.POST.get('email') or '').strip()
            full_name = (request.POST.get('full_name') or '').strip()
            if not username or len(password) < 6:
                messages.error(
                    request, "Veuillez renseigner un identifiant et un mot de passe d'au moins 6 caractères."
                )
            elif User.objects.filter(username=username).exists():
                existing = User.objects.get(username=username)
                grp, _ = Group.objects.get_or_create(name='Consultation Archives')
                existing.groups.add(grp)
                messages.success(
                    request, f"Droit d'accès aux archives accordé au compte existant « {username} »."
                )
            else:
                parts = full_name.split(' ', 1)
                new_u = User.objects.create_user(
                    username=username,
                    email=email or f"{username}@archives.ecole.local",
                    password=password,
                    first_name=parts[0][:30] if parts else '',
                    last_name=parts[1][:30] if len(parts) > 1 else '',
                    requested_role='academic_officer',
                    approval_status='a',
                    is_active=True,
                )
                grp, _ = Group.objects.get_or_create(name='Consultation Archives')
                new_u.groups.add(grp)
                messages.success(request, f"Nouveau login d'accès aux archives « {username} » créé et activé.")
            return redirect('school_modules:archives_hub')

    sessions = AcademicSession.objects.all().order_by('-year')
    selected_session_id = request.GET.get('session')
    selected_session = None
    archived_students = []
    archived_payments = []
    total_archived_paid = 0

    if selected_session_id:
        selected_session = get_object_or_404(AcademicSession, pk=selected_session_id)
    elif sessions.exists():
        selected_session = sessions.first()

    if selected_session:
        archived_students = list(
            Student._base_manager.filter(ac_session=selected_session).select_related(
                'admission_student__choosen_department', 'semester', 'extended_profile'
            )[:120]
        )
        archived_payments = list(
            TuitionPayment.objects.filter(
                student__ac_session=selected_session, is_deleted=False
            ).select_related('student__admission_student')[:80]
        )
        total_archived_paid = (
            TuitionPayment.objects.filter(student__ac_session=selected_session, is_deleted=False).aggregate(
                s=Sum('amount')
            )['s']
            or 0
        )

    archive_users = User.objects.filter(groups__name='Consultation Archives').distinct()

    return render(
        request,
        'school_modules/archives_hub.html',
        {
            'sessions': sessions,
            'selected_session': selected_session,
            'archived_students': archived_students,
            'archived_payments': archived_payments,
            'total_archived_paid': total_archived_paid,
            'archive_users': archive_users,
        },
    )


# =====================================================================
# ECOLE PRO AFRICA - MODULE DE GESTION DES FRAIS SCOLAIRES
# Views pour les nouveaux modèles de paiement et gestion avancée
# =====================================================================


@finance_required
def fee_schedule_list(request):
    """Afficher la couverture par niveau et affectation pour l’année choisie."""
    from .fee_rules import LEVELS

    space = request.space
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'active')
    year = request.GET.get('annee', '')
    years = AcademicSession.objects.order_by('-year')
    session = space.session or years.first()
    if year:
        session = get_object_or_404(years, pk=int(year) if year.isdecimal() and len(year) <= 18 else 0)
    base = FeeSchedule.objects.filter(institute=space.school, academic_session=session)
    today = timezone.localdate()
    active = base.filter(status='active', batch=None, valid_from__lte=today).filter(
        Q(valid_to=None) | Q(valid_to__gte=today)
    )
    prices = {}
    for rate in active:
        prices.setdefault((rate.level, rate.assignment_status), []).append(rate)
    matrix = []
    for key, label in LEVELS:
        if key not in ('6eme', '5eme', '4eme', '3eme', '2ndeA', '2ndeC', '1ereA', '1ereC', '1ereD',
                       'TleA', 'TleC', 'TleD'):
            continue
        cells = []
        for status, name in FeeSchedule.ASSIGNMENT_STATUS_CHOICES:
            entries = prices.get((key, status), [])
            cells.append((status, name, entries))
        matrix.append((key, label, cells))

    assignment = request.GET.get('affectation', '')
    qs = base.select_related('batch__department', 'batch__year', 'academic_session')
    if assignment:
        qs = qs.filter(assignment_status=assignment)
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if query:
        qs = qs.filter(Q(level__icontains=level_code(query)) | Q(batch__department__name__icontains=query))
    page = Paginator(qs.order_by('level', 'assignment_status', '-valid_from', 'pk'), 15).get_page(request.GET.get('page'))
    return render(request, 'school_modules/fee_schedule_list.html', {
        'page_obj': page, 'assignment': assignment, 'statuses': FeeSchedule.ASSIGNMENT_STATUS_CHOICES,
        'fee_schedules': page.object_list, 'query': query, 'status_filter': status_filter,
        'years': years, 'session': session, 'matrix': matrix,
        'create_rate': space.can_create and space.policy.finance_mode != 'closed',
        'edit_rate': space.can_edit and space.policy.finance_mode != 'closed',
    })


def _lock_rate_school(request):
    from django_school_management.institute.models import InstituteProfile

    if request.POST.get('ecole', str(request.space.school.pk)) != str(request.space.school.pk):
        raise PermissionDenied
    InstituteProfile.objects.select_for_update().get(pk=request.space.school.pk)


@finance_required
@transaction.atomic
def fee_schedule_create(request):
    """Créer un nouveau calendrier tarifaire."""
    if request.method == 'POST':
        _lock_rate_school(request)
        form = FeeScheduleForm(request.POST, institute=request.space.school)
        if form.is_valid():
            fee_schedule = form.save(commit=False)
            fee_schedule.institute = request.space.school
            fee_schedule.created_by = request.user
            fee_schedule.save()
            messages.success(request, f"Calendrier tarifaire {fee_schedule} créé avec succès.")
            from django.urls import reverse
            return redirect(reverse('school_modules:fee_schedule_list') +
                            f'?annee={fee_schedule.academic_session_id}&status=all#grilles')
    else:
        initial = {'academic_session': request.space.session}
        for key in ('assignment_status', 'level'):
            if request.GET.get(key):
                initial[key] = request.GET[key]
        year = request.GET.get('annee', '')
        if year.isdecimal() and len(year) <= 18:
            initial['academic_session'] = get_object_or_404(AcademicSession, pk=year)
        form = FeeScheduleForm(institute=request.space.school, initial=initial)

    return render(
        request,
        'school_modules/fee_schedule_form.html',
        {
            'form': form,
            'title': 'Nouveau tarif scolaire',
        },
    )


@finance_required
@transaction.atomic
def fee_schedule_update(request, pk):
    """Mettre à jour un calendrier tarifaire existant."""
    queryset = FeeSchedule.objects.filter(institute=request.space.school)
    if request.method == 'POST':
        _lock_rate_school(request)
        queryset = queryset.select_for_update()
    fee_schedule = get_object_or_404(queryset, pk=pk)

    if request.method == 'POST':
        form = FeeScheduleForm(request.POST, institute=request.space.school, instance=fee_schedule)
        if form.is_valid():
            form.save()
            messages.success(request, "Calendrier tarifaire mis à jour avec succès.")
            from django.urls import reverse
            return redirect(reverse('school_modules:fee_schedule_list') +
                            f'?annee={fee_schedule.academic_session_id}&status=all#grilles')
    else:
        form = FeeScheduleForm(institute=request.space.school, instance=fee_schedule)

    return render(
        request,
        'school_modules/fee_schedule_form.html',
        {
            'form': form,
            'title': f'Modifier {fee_schedule}',
        },
    )


@finance_required
@transaction.atomic
def fee_schedule_issue(request, pk):
    submitting = request.method == 'POST'
    schedules = FeeSchedule.objects.filter(institute=request.space.school)
    schedule = get_object_or_404(schedules.select_for_update() if submitting else schedules, pk=pk)
    today = timezone.localdate()
    try:
        rows, token = preview(request.space, schedule, lock=submitting)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect('school_modules:fee_schedule_list')
    count = sum(len(lines) for _, lines, _ in rows)
    if submitting:
        try:
            due = forms.DateField().clean(request.POST.get('due_date'))
            if due < today:
                raise ValidationError("L’échéance ne peut pas précéder l’émission.")
            if token != request.POST.get('preview') or not count:
                raise ValidationError("La liste a changé. Vérifiez l’aperçu avant de confirmer.")
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
        else:
            FeeInvoice.objects.bulk_create([
                FeeInvoice(
                    institute=request.space.school, student=student, fee_schedule=schedule,
                    issue_date=today, due_date=due, status='issued', created_by=request.user,
                    invoice_type=kind, total_amount=amount,
                    invoice_number=f'FCT-{today.year}-{uuid.uuid4().hex[:14].upper()}',
                )
                for student, lines, _ in rows for kind, _, amount in lines
            ], batch_size=250)
            messages.success(request, f"{count} facture(s) émise(s).")
            return redirect('school_modules:fee_invoice_list')
    return render(request, 'school_modules/fee_schedule_issue.html', {
        'schedule': schedule, 'rows': rows, 'count': count, 'preview': token,
        'total': sum(total for _, _, total in rows), 'today': today,
    })


@finance_required
@require_safe
@never_cache
def payment_history(request):
    """Journal en lecture seule, séparant les versements directs des règlements sur facture."""
    from .cashier import matching_students
    from .planning import selected
    space = request.space
    params = request.GET
    legacy = params.get('source') == 'direct'
    model = TuitionPayment if legacy else PaymentAllocation
    query = params.get('q', '').strip()[:100]
    method = params.get('mode', '')
    status = '' if legacy else params.get('statut', '')
    students = space.students
    pupil = selected(students, params['student']) if params.get('student') else None
    if pupil:
        students = students.filter(pk=pupil.pk)
    entries = model.objects.filter(student__in=students)
    if legacy:
        entries = entries.filter(is_deleted=False)
    elif status:
        entries = entries.filter(transaction_status=status)
    if method:
        entries = entries.filter(payment_method=method)
    if query:
        match = Q(receipt_number__icontains=query) | Q(student_id__in=matching_students(students, query))
        if not legacy:
            match |= Q(transaction_reference__icontains=query)
        entries = entries.filter(match)
    entries = entries.select_related('student__admission_student__choosen_department').order_by('-payment_date', '-pk')
    page = Paginator(entries, 25).get_page(params.get('page'))
    return render(request, 'school_modules/payment_history.html', {
        'page_obj': page, 'legacy': legacy, 'query': query, 'pupil': pupil, 'space': space,
        'method': method, 'methods': model.PAYMENT_METHOD_CHOICES,
        'status': status, 'statuses': PaymentAllocation.TRANSACTION_STATUS_CHOICES,
    })


@finance_required
@never_cache
def fee_invoice_list(request):
    """Liste des factures avec filtres avancés."""
    from .cashier import matching_students
    from .planning import selected
    departments = request.space.populated_departments(request.space.students)
    department = selected(departments, request.GET['classe']) if request.GET.get('classe') else None
    rate = selected(FeeSchedule.objects.filter(institute=request.space.school), request.GET['tarif']) if request.GET.get('tarif') else None
    students = request.space.students
    if department:
        students = students.filter(admission_student__choosen_department=department)
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'all')
    type_filter = request.GET.get('type', 'all')

    qs = request.space.invoices.filter(student__in=students).order_by('-issue_date', '-pk')
    if rate:
        qs = qs.filter(fee_schedule=rate)
    if status_filter in ('payable', 'overdue'):
        qs = qs.filter(status__in=PAYABLE)
    elif status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if type_filter and type_filter != 'all':
        qs = qs.filter(invoice_type__iexact=type_filter)
    perms = request.space.permissions
    can_print = not perms or perms.can_print
    matches = []
    if query:
        ids = matching_students(students, query[:100])
        qs = qs.filter(Q(invoice_number__icontains=query) | Q(student_id__in=ids))
        if can_print:
            matches = list(students.filter(pk__in=ids[:16]).order_by('admission_student__name', 'pk'))

    if status_filter == 'overdue':
        qs = [inv for inv in balances(qs) if inv.overdue_amount]
    page = Paginator(qs, 40).get_page(request.GET.get('page'))
    return render(
        request,
        'school_modules/fee_invoice_list.html',
        {
            'departments': departments, 'department': department, 'rate': rate,
            'invoices': page.object_list if status_filter == 'overdue' else balances(page.object_list),
            'statement_students': matches[:15],
            'more_students': len(matches) > 15,
            'can_print_statement': can_print,
            'receipts': PaymentAllocation.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            ).select_related('student__admission_student')[:10],
            'page_obj': page,
            'query': query,
            'status_filter': status_filter,
            'type_filter': type_filter,
        },
    )


@finance_required
@require_safe
@never_cache
def student_statement(request, pk):
    """Relevé toutes années, limité aux factures de l’établissement sélectionné."""
    space = request.space
    if space.permissions and not space.permissions.can_print:
        raise PermissionDenied
    student = get_object_or_404(
        billing_students(space.students).select_related('ac_session'), pk=pk
    )
    today = timezone.localdate()
    invoices = balances(space.invoices.filter(
        student=student, status__in=(*PAYABLE, 'paid')
    ).order_by('due_date', 'pk'))
    numbers = {str(invoice.pk): invoice.invoice_number for invoice in invoices}
    # Chaque ligne correspond à la part du reçu attribuée à une facture de ce relevé.
    entries = []
    payments = PaymentAllocation.objects.filter(
        student=student, transaction_status__in=['completed', 'refunded']
    ).order_by('payment_date', 'pk')
    reconciliation = 0
    for payment in payments:
        parts = payment_parts(payment, numbers)
        if not parts:
            if payment.transaction_status == 'completed':
                reconciliation += 1
            continue
        for key, amount in parts.items():
            entries.append((payment, numbers[key], amount))

    direct = list(TuitionPayment.objects.filter(
        student=student, is_deleted=False
    ).order_by('payment_date', 'pk'))
    level, assignment = student_terms(student)
    return render(request, 'school_modules/student_statement.html', {
        'school': space.school,
        'student': student,
        'level': dict(FeeSchedule.LEVEL_CHOICES).get(level, student.admission_student.choosen_department.name),
        'assignment': dict(FeeSchedule.ASSIGNMENT_STATUS_CHOICES)[assignment],
        'today': today,
        'invoices': invoices,
        'entries': entries,
        'reconciliation': reconciliation,
        'billed': sum(invoice.total_amount for invoice in invoices),
        'paid': sum(invoice.paid_amount for invoice in invoices),
        'balance': sum(invoice.remaining_balance for invoice in invoices),
        'overdue': sum(invoice.overdue_amount for invoice in invoices),
        'direct': direct,
        'direct_total': sum(payment.amount for payment in direct),
    })


@finance_required
@transaction.atomic
def fee_invoice_create(request):
    """Créer une nouvelle facture."""
    if request.method == 'POST':
        student_id = request.POST.get('student', '')
        if student_id.isdecimal() and len(student_id) < 19:
            request.space.students.select_related(None).select_for_update().filter(pk=student_id).first()
        form = FeeInvoiceForm(request.POST, space=request.space)
        if form.is_valid():
            invoice = form.save(commit=False)
            # Génération du numéro de facture
            session_year = invoice.issue_date.year
            invoice_number = f"FCT-{session_year}-{uuid.uuid4().hex[:6].upper()}"
            invoice.invoice_number = invoice_number
            invoice.institute = request.space.school
            invoice.created_by = request.user
            invoice.save()
            messages.success(request, f"Facture {invoice_number} créée avec succès.")
            return redirect('school_modules:fee_invoice_list')
    else:
        form = FeeInvoiceForm(
            space=request.space, initial={'issue_date': timezone.localdate(), 'status': 'issued'}
        )

    return render(
        request,
        'school_modules/fee_invoice_form.html',
        {
            'form': form,
            'title': 'Nouvelle facture',
        },
    )


@finance_required
@never_cache
def record_payment_view(request):
    return _payment(request, bulk=False)


@finance_required
def bulk_payment_view(request):
    return _payment(request, bulk=True)


def _payment(request, bulk):
    invoices = request.space.invoices.filter(status__in=PAYABLE).order_by('due_date', 'pk')
    from .cashier import account, find_student, issue
    from django.urls import reverse

    selected = request.GET.get('invoice', '')
    initial = []
    student, context = None, {}
    if not bulk:
        student, context = find_student(request, invoices)
        if student:
            destination = reverse('school_modules:record_payment') + f'?student={student.pk}'
            context = account(request.space, student, selected)
            invoices = invoices.filter(pk__in=[bill.pk for bill in context['bills']])
            if request.method == 'POST':
                if request.POST.get('pupil') != str(student.pk) or not request.space.can_collect:
                    raise PermissionDenied
                if context['reconcile']:
                    messages.error(request, 'Rapprochez les versements avant tout encaissement.')
                    return redirect(destination)
                if request.POST.get('action') == 'issue_fees':
                    try:
                        created = issue(request, student)
                    except ValidationError as error:
                        messages.error(request, ' '.join(error.messages))
                    else:
                        messages.success(request, f'{len(created)} facture(s) émise(s). Vous pouvez encaisser.')
                    return redirect(destination)
        elif request.method == 'GET':
            return render(request, 'school_modules/record_payment.html', context)
        elif request.POST.get('action') or 'pupil' in request.POST:
            raise PermissionDenied
    if selected.isdecimal() and len(selected) < 19:
        invoice = get_object_or_404(invoices, pk=selected)
        initial = [{'invoice': invoice, 'amount': int(invoice.remaining_balance)}]
    size = 5 if bulk else 1
    lines_form = forms.formset_factory(
        InvoiceLine,
        extra=size,
        min_num=1,
        validate_min=True,
        max_num=size,
        validate_max=True,
        absolute_max=size,
    )
    data = request.POST if request.method == 'POST' else None
    form = ReceiptForm(data)
    lines = lines_form(data, initial=initial, form_kwargs={'invoices': invoices})
    if student:
        lookup = {bill.pk: bill for bill in context['bills']}
        for line in lines:
            line.fields['invoice'].label_from_instance = lambda obj: (
                f'{lookup[obj.pk].label} · {obj.invoice_number} · {lookup[obj.pk].remaining_balance:.0f} FCFA'
            )
    if data is not None and form.is_valid() and lines.is_valid():
        try:
            receipts = settle(request.space, form.cleaned_data, [line for line in lines.cleaned_data if line])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "Versement enregistré · " + ", ".join(receipts))
            if student:
                return redirect(destination)
            return redirect('school_modules:fee_invoice_list')
    return render(
        request,
        'school_modules/record_payment.html',
        {**context, 'form': form, 'lines': lines, 'bulk': bulk, 'available': invoices.exists()},
    )


@finance_required
def cash_register_session_list(request):
    """Liste des sessions de caisse."""
    institute = request.space.school

    status_filter = request.GET.get('status', 'open')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')

    qs = CashRegisterSession.objects.filter(institute=institute)
    if status_filter == 'discrepancy':
        qs = qs.filter(status='closed', counts__count_type='closing').exclude(counts__discrepancy=0).distinct()
    elif status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if request.GET.get('operator', '').isdigit():
        qs = qs.filter(opened_by_id=request.GET['operator'])
    try:
        if date_from:
            qs = qs.filter(session_date__gte=date.fromisoformat(date_from))
        if date_to:
            qs = qs.filter(session_date__lte=date.fromisoformat(date_to))
    except ValueError:
        messages.error(request, "Vérifiez les dates.")
    page = Paginator(qs.select_related('opened_by'), 30).get_page(request.GET.get('page'))
    for session in page:
        if session.status == 'closed':
            session.discrepancy = session.ending_balance - session.current_balance

    return render(
        request,
        'school_modules/cash_session_list.html',
        {
            'page_obj': page,
            'operators': User.objects.filter(institute=institute),
            'status_filter': status_filter,
            'date_from': date_from,
            'date_to': date_to,
        },
    )


@finance_required
@transaction.atomic
def cash_register_open(request):
    """Ouvrir une nouvelle session de caisse."""
    if request.method == 'POST':
        User.objects.select_for_update().get(pk=request.user.pk)
        if CashRegisterSession.objects.filter(
            institute=request.space.school, opened_by=request.user, status='open'
        ).exists():
            messages.error(request, "Clôturez votre caisse ouverte avant d’en ouvrir une autre.")
            return redirect('school_modules:cash_register_session_list')
        form = CashRegisterSessionForm(request.POST)
        if form.is_valid():
            session = form.save(commit=False)
            session.institute = request.space.school
            session.opened_by = request.user
            session.status = 'open'
            session.save()
            messages.success(request, f"Session de caisse du {session.session_date} ouverte.")
            return redirect('school_modules:cash_register_session_list')
    else:
        form = CashRegisterSessionForm(initial={'session_date': timezone.now().date()})

    return render(
        request,
        'school_modules/cash_session_form.html',
        {
            'form': form,
            'title': 'Ouvrir une session de caisse',
        },
    )


@finance_required
@transaction.atomic
def cash_register_close(request, pk):
    session = get_object_or_404(
        CashRegisterSession.objects.select_for_update(), institute=request.space.school, pk=pk, status='open'
    )
    expected = session.current_balance
    form = ClosingForm(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        balance = form.cleaned_data['ending_balance']
        notes = form.cleaned_data['notes']
        if balance != expected and not notes:
            form.add_error('notes', "Justifiez l’écart entre le solde attendu et le comptage.")
        else:
            session.closed_by = request.user
            session.closed_at = timezone.now()
            session.status = 'closed'
            session.ending_balance = balance
            session.save()
            CashCount.objects.create(
                session=session,
                count_type='closing',
                expected_amount=expected,
                actual_amount=balance,
                counted_by=request.user,
                notes=notes,
            )
            messages.success(request, "Caisse clôturée et comptage enregistré.")
            return redirect('school_modules:cash_register_session_list')
    return render(
        request,
        'school_modules/cash_session_close.html',
        {'session': session, 'form': form, 'expected': expected},
    )


@finance_required
@transaction.atomic
def cash_movement_create(request, pk):
    """Enregistrer un mouvement de caisse."""
    session = get_object_or_404(
        CashRegisterSession.objects.select_for_update(), institute=request.space.school, pk=pk, status='open'
    )

    form = CashMovementForm(request.POST if request.method == 'POST' else None)
    form.fields['related_payment'].queryset = PaymentAllocation.objects.filter(
        student__in=request.space.students
    )
    form.fields['related_expense'].queryset = school_expenses(request.space.school)
    if request.method == 'POST':
        if form.is_valid():
            movement = form.save(commit=False)
            movement.session = session
            movement.recorded_by = request.user
            movement.recorded_at = timezone.now()
            movement.save()
            messages.success(
                request,
                f"Mouvement de {movement.get_movement_type_display()} {movement.amount} FCFA enregistré.",
            )
            return redirect('school_modules:cash_register_session_list')

    return render(
        request,
        'school_modules/cash_movement_form.html',
        {
            'form': form,
            'session': session,
        },
    )


@finance_required
def sms_notification_list(request):
    """Liste des notifications SMS."""
    status_filter = request.GET.get('status', 'all')
    type_filter = request.GET.get('notification_type', 'all')

    qs = SMSTransactionNotification.objects.filter(student__in=request.space.students).select_related(
        'student__admission_student'
    )
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if type_filter and type_filter != 'all':
        qs = qs.filter(notification_type__iexact=type_filter)

    return render(
        request,
        'school_modules/sms_notification_list.html',
        {
            'page_obj': Paginator(qs.order_by('-created'), 40).get_page(request.GET.get('page')),
            'statuses': SMSTransactionNotification.STATUS_CHOICES,
            'status_filter': status_filter,
            'type_filter': type_filter,
        },
    )


@finance_required
def sms_bulk_send(request):
    """Envoi de SMS aux élèves."""
    form = BulkSMSForm(request.POST if request.method == 'POST' else None)
    form.fields['recipients'].queryset = request.space.students
    if request.method == 'POST':
        if form.is_valid():
            body = form.cleaned_data['message']
            scheduled_at = form.cleaned_data.get('scheduled_at')
            payment_filter = form.cleaned_data.get('payment_status_filter')
            recipients = form.cleaned_data.get('recipients', [])

            if payment_filter:
                invoices = request.space.invoices.filter(status__in=PAYABLE)
                invoices = [inv for inv in balances(invoices.filter(student__in=recipients)) if not inv.reconciliation]
                overdue = {inv.student_id for inv in invoices if inv.overdue_amount}
                unpaid = {inv.student_id for inv in invoices if inv.first_amount}
                targets = {'overdue': overdue, 'pending': unpaid - overdue, 'unsettled': unpaid}[payment_filter]
                recipients = recipients.filter(pk__in=targets)
            sent_count = 0
            for student in recipients:
                placeholder_name = student.admission_student.name
                personalized_body = body.replace('{student_name}', placeholder_name)
                phone = (
                    (
                        student.extended_profile.whatsapp_correspondant
                        if hasattr(student, 'extended_profile') and student.extended_profile
                        else ''
                    )
                    or student.admission_student.guardian_mobile_number
                    or ''
                )

                if phone:
                    SMSTransactionNotification.objects.create(
                        student=student,
                        notification_type='payment_reminder' if payment_filter else 'payment_success',
                        status='pending',
                        recipient_phone=phone,
                        recipient_name=placeholder_name,
                        body=personalized_body,
                        scheduled_at=scheduled_at if scheduled_at else None,
                        sms_segments=calculate_sms_segments(personalized_body)['segments'],
                    )
                    sent_count += 1

            messages.success(request, f"{sent_count} SMS mis en attente.")
            return redirect('school_modules:sms_notification_list')

    return render(
        request,
        'school_modules/sms_bulk_send.html',
        {
            'form': form,
        },
    )


@finance_required
def finance_reports(request):
    """Factures émises sur la période et règlements rapprochés à ce jour."""
    from collections import defaultdict

    space = request.space
    # Les archives restent consultables. Seuls les choix de classe dépendent de l’effectif.
    roster = space.students
    selected_year = request.GET.get('session', '')
    if selected_year.isdecimal() and len(selected_year) < 19:
        roster = roster.filter(ac_session_id=selected_year)
    classes = Batch.objects.filter(
        department__institute=space.school, pk__in=roster.order_by().values('batch_id'),
    ).select_related('department', 'year')
    sessions = AcademicSession.objects.order_by('-year')
    qs = space.invoices.filter(status__in=(*PAYABLE, 'paid'))
    payments = PaymentAllocation.objects.filter(
        student__admission_student__choosen_department__institute=space.school, transaction_status='completed'
    )
    movements = CashMovement.objects.filter(session__institute=space.school)
    for key, field in [('session', 'student__ac_session_id'), ('class', 'student__batch_id')]:
        value = request.GET.get(key, '')
        if value.isdecimal() and len(value) < 19:
            qs = qs.filter(**{field: value})
            payments = payments.filter(**{field: value})
    for key, lookup in [('date_from', 'gte'), ('date_to', 'lte')]:
        if request.GET.get(key):
            try:
                value = date.fromisoformat(request.GET[key])
            except ValueError:
                messages.error(request, "Date de rapport invalide.")
                continue
            qs = qs.filter(**{'issue_date__' + lookup: value})
            payments = payments.filter(**{'payment_date__date__' + lookup: value})
            movements = movements.filter(**{'session__session_date__' + lookup: value})

    choices = {
        'overview': 'Factures',
        'by_student': 'Par élève',
        'by_class': 'Par classe',
        'by_invoice_type': 'Par type de frais',
        'by_status': 'Par affectation',
        'by_level': 'Par niveau',
        'aging': 'Retards',
        'by_payment_method': 'Encaissements par mode',
        'cash_flow': 'Mouvements de caisse',
    }
    mode = request.GET.get('report_type', 'overview')
    rows = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    total = paid = Decimal(0)
    for invoice in balances(qs):
        student = invoice.student
        if mode == 'aging' and not invoice.overdue_amount:
            continue
        label = f"{student.admission_student.name} · {student.registration_number or student.pk}"
        if mode == 'by_student':
            key = label
        elif mode == 'by_class':
            key = str(student.batch) if student.batch else "Sans classe"
        elif mode == 'by_status':
            key = invoice.fee_schedule.get_assignment_status_display() if invoice.fee_schedule else 'Sans tarif'
        elif mode == 'by_level':
            key = invoice.fee_schedule.get_level_display() if invoice.fee_schedule else 'Sans tarif'
        elif mode == 'by_invoice_type':
            key = invoice.get_invoice_type_display()
        elif mode == 'aging':
            days = (timezone.localdate() - invoice.first_due).days
            key = f"{label} · {invoice.invoice_number} · {days} j"
        else:
            key = f"{invoice.invoice_number} · {label}"
        rows[key][0] += 1
        billed = invoice.past_billed if mode == 'aging' else invoice.total_amount
        received = billed - invoice.overdue_amount if mode == 'aging' else invoice.paid_amount
        rows[key][1] += billed
        rows[key][2] += received
        total += billed
        paid += received
    details = [(key, n, billed, received, billed - received) for key, (n, billed, received) in rows.items()]
    methods = payments.values('payment_method').annotate(n=Count('pk'), total=Sum('amount')).order_by('-total')
    return render(
        request,
        'school_modules/finance_reports.html',
        {
            'sessions': sessions,
            'classes': classes,
            'choices': choices,
            'mode': mode,
            'details': details,
            'billed': total,
            'received': paid,
            'outstanding': total - paid,
            'rate': paid * 100 / total if total else 0,
            'methods': [
                (
                    dict(PaymentAllocation.PAYMENT_METHOD_CHOICES).get(row['payment_method']),
                    row['n'],
                    row['total'],
                )
                for row in methods
            ],
            'movements': movements,
        },
    )


@finance_required
@transaction.atomic
def payment_refund_create(request, pk):
    """Initier un remboursement."""
    if not request.space.management:
        raise PermissionDenied
    payment = get_object_or_404(
        PaymentAllocation.objects.select_for_update(),
        student__in=request.space.students,
        pk=pk,
        transaction_status='completed',
    )

    if request.method == 'POST':
        form = RefundForm(request.POST)
        if form.is_valid():
            refund = form.save(commit=False)
            if refund.amount != payment.amount:
                form.add_error('amount', "Seul un remboursement intégral est possible.")
                return render(
                    request, 'school_modules/payment_refund_form.html', {'payment': payment, 'form': form}
                )
            refund.payment = payment
            refund.processed_by = request.user
            refund.save()

            # Mettre à jour le statut du paiement
            from django_school_management.financial_documents.services import cancel_receipts

            payment.transaction_status = 'refunded'
            payment.save()
            cancel_receipts(payment, request.space.school, request)
            ids = [line['invoice_id'] for line in payment.allocations_json if line.get('invoice_id')]
            for invoice in request.space.invoices.select_related(None).select_for_update().filter(pk__in=ids):
                invoice.status = 'partially_paid' if invoice.paid_amount else 'issued'
                invoice.save(update_fields=['status', 'modified'])
            PaymentAuditLog.objects.create(
                payment=payment,
                performed_by=request.user,
                action='refund',
                new_value={'amount': str(refund.amount)},
            )

            messages.success(request, f"Remboursement de {refund.amount} FCFA enregistré.")
            return redirect('school_modules:payment_audit_trail', pk=pk)
    else:
        form = RefundForm(initial={'amount': payment.amount})

    return render(
        request,
        'school_modules/payment_refund_form.html',
        {
            'form': form,
            'payment': payment,
        },
    )


@finance_required
@require_GET
@never_cache
@transaction.atomic
def payment_receipt_pdf(request, pk):
    from django_school_management.financial_documents.views import receipt_response

    payment = get_object_or_404(
        PaymentAllocation, student__admission_student__choosen_department__institute=request.space.school,
        pk=pk, transaction_status='completed',
    )
    return receipt_response(request, payment)


@finance_required
@transaction.atomic
def payment_audit_trail(request, pk):
    """Historique d'audit d'un paiement."""
    payment = get_object_or_404(
        PaymentAllocation.objects.select_for_update(), student__in=request.space.students, pk=pk
    )
    audits = payment.audit_logs.order_by('-performed_at')

    return render(
        request,
        'school_modules/payment_audit_trail.html',
        {
            'payment': payment,
            'audits': audits,
        },
    )
