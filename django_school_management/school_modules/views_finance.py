import uuid
from functools import wraps
from datetime import date
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator

from .workspace import workspace
from .billing import PAYABLE, balances, settle
from .forms import InvoiceLine, ReceiptForm, ClosingForm

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum, Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Department, Batch
from django_school_management.students.models import Student

from .models import (
    CYCLE_CHOICES,
    STATUT_ELEVE_CHOICES,
    AutoReminderSchedule,
    FeeConfig,
    FeeReduction,
    InKindFee,
    SMSMessage,
    SchoolExpense,
    StaffAttendance,
    TeacherAssignment,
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
        if action == 'record_payment':
            receipt = f"REC-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
            TuitionPayment.objects.create(
                receipt_number=receipt,
                student=get_object_or_404(request.space.students, pk=request.POST.get('student')),
                payment_type=request.POST.get('payment_type', 'scolarite'),
                amount=amount,
                payment_method=request.POST.get('payment_method', 'especes'),
                note=request.POST.get('note', ''),
                recorded_by=request.user,
            )
            messages.success(request, f"Versement enregistré (Reçu {receipt}).")
            return redirect('school_modules:comptabilite_hub')

        if action == 'soft_delete_payment':
            p = get_object_or_404(
                TuitionPayment.objects.filter(
                    student__admission_student__choosen_department__institute=request.space.school
                ),
                pk=request.POST.get('payment_id'),
            )
            p.is_deleted = True
            p.deleted_by = request.user
            p.deleted_at = timezone.now()
            p.save(update_fields=['is_deleted', 'deleted_by', 'deleted_at'])
            messages.warning(request, f"Versement {p.receipt_number} supprimé (archivé).")
            return redirect('school_modules:comptabilite_hub')

        if action == 'add_reduction':
            FeeReduction.objects.create(
                student=get_object_or_404(request.space.students, pk=request.POST.get('student')),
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
            fee_cfg = FeeConfig.objects.filter(department__institute=request.space.school).first()
            due_val = fee_cfg.total_du if fee_cfg else 0
            sent_relances = 0
            if due_val > 0:
                for st in request.space.students.select_related('admission_student', 'extended_profile').all()[
                    :120
                ]:
                    paid_s = (
                        TuitionPayment.objects.filter(
                            student__admission_student__choosen_department__institute=request.space.school
                        )
                        .filter(student=st, is_deleted=False)
                        .aggregate(s=Sum('amount'))['s']
                        or 0
                    )
                    red_s = (
                        FeeReduction.objects.filter(
                            student__admission_student__choosen_department__institute=request.space.school
                        )
                        .filter(student=st, is_active=True)
                        .aggregate(s=Sum('amount'))['s']
                        or 0
                    )
                    reste_s = max(0, due_val - paid_s - red_s)
                    ext = getattr(st, 'extended_profile', None)
                    phone = (
                        (ext.whatsapp_correspondant if ext else '')
                        or st.guardian_mobile
                        or st.admission_student.guardian_mobile_number
                        or ''
                    ).strip()
                    if reste_s > 0 and phone:
                        msg_body = (
                            f"ECOLE PRO AFRICA : Cher parent de {st.admission_student.name}, "
                            f"le solde restant de scolarite est de {reste_s} FCFA. Merci de regulariser."
                        )
                        seg = calculate_sms_segments(msg_body)
                        SMSMessage.objects.create(
                            direction='outbound',
                            category='relance',
                            status='pending',
                            recipient_phone=phone,
                            recipient_name=st.admission_student.name,
                            student=st,
                            body=msg_body,
                            sms_count=max(1, seg['segments']),
                            sent_by=request.user,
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

    paid_student_ids = (
        TuitionPayment.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
        )
        .filter(is_deleted=False)
        .values_list('student_id', flat=True)
        .distinct()
    )
    unpaid_students = request.space.students.exclude(id__in=paid_student_ids).select_related(
        'admission_student'
    )[:50]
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

    default_due = fee_configs.first().total_du if fee_configs.exists() else 0
    reliquats = []
    for st in request.space.students.select_related('admission_student').all()[:60]:
        paid = (
            TuitionPayment.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            )
            .filter(student=st, is_deleted=False)
            .aggregate(s=Sum('amount'))['s']
            or 0
        )
        red = (
            FeeReduction.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            )
            .filter(student=st, is_active=True)
            .aggregate(s=Sum('amount'))['s']
            or 0
        )
        reste = max(0, default_due - paid - red)
        if reste > 0 or paid > 0:
            reliquats.append({'student': st, 'du': default_due, 'paid': paid, 'reduction': red, 'reste': reste})

    total_recettes = (
        TuitionPayment.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
        )
        .filter(is_deleted=False)
        .aggregate(s=Sum('amount'))['s']
        or 0
    )
    total_depenses = (
        SchoolExpense.objects.filter(recorded_by__institute=request.space.school).aggregate(s=Sum('amount'))[
            's'
        ]
        or 0
    )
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
            'expenses': SchoolExpense.objects.filter(recorded_by__institute=request.space.school)[:40],
            'inkind_fees': InKindFee.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            )
            .select_related('student__admission_student')
            .all()[:40],
            'reminders': AutoReminderSchedule.objects.filter(created_by__institute=request.space.school),
            'unpaid_students': unpaid_students,
            'total_recettes': total_recettes,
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
        FeeConfig.objects.create(
            cycle=request.POST.get('cycle', 'SECONDAIRE GENERAL'),
            statut=request.POST.get('statut', 'Affecté'),
            department=get_object_or_404(
                Department, institute=request.space.school, pk=request.POST.get('department')
            ),
            niveau_label=request.POST.get('niveau_label', ''),
            droit_inscription=request.POST.get('droit_inscription') or 0,
            scolarite_annuelle=request.POST.get('scolarite_annuelle') or 0,
            autres_frais=request.POST.get('autres_frais') or 0,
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
def print_receipt_view(request, pk):
    payment = get_object_or_404(
        TuitionPayment.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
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
            'departments': workspace(request).departments,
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
    return render(
        request,
        'school_modules/espace_personnel.html',
        {
            'secondary_assignments': TeacherAssignment.objects.filter(
                teacher__in=space.teachers, cycle='SECONDAIRE GENERAL'
            ).select_related('teacher', 'subject', 'department')[:20],
            'primary_assignments': TeacherAssignment.objects.filter(
                teacher__in=space.teachers, cycle='PRIMAIRE'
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
    """Liste des calendriers tarifaires actifs avec filtres."""
    institute = request.space.school

    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'active')

    qs = FeeSchedule.objects.filter(institute=institute)
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if query:
        qs = qs.filter(Q(level__icontains=query) | Q(batch__department__name__icontains=query))

    return render(
        request,
        'school_modules/fee_schedule_list.html',
        {
            'fee_schedules': qs.select_related('batch', 'academic_session').all()[:100],
            'query': query,
            'status_filter': status_filter,
        },
    )


@finance_required
def fee_schedule_create(request):
    """Créer un nouveau calendrier tarifaire."""
    if request.method == 'POST':
        form = FeeScheduleForm(request.POST, institute=request.space.school)
        if form.is_valid():
            fee_schedule = form.save(commit=False)
            fee_schedule.institute = request.space.school
            fee_schedule.created_by = request.user
            fee_schedule.save()
            messages.success(request, f"Calendrier tarifaire {fee_schedule} créé avec succès.")
            return redirect('school_modules:fee_schedule_list')
    else:
        form = FeeScheduleForm(institute=request.space.school)

    return render(
        request,
        'school_modules/fee_schedule_form.html',
        {
            'form': form,
            'title': 'Nouveau calendrier tarifaire',
        },
    )


@finance_required
def fee_schedule_update(request, pk):
    """Mettre à jour un calendrier tarifaire existant."""
    fee_schedule = get_object_or_404(FeeSchedule, institute=request.space.school, pk=pk)

    if request.method == 'POST':
        form = FeeScheduleForm(request.POST, institute=request.space.school, instance=fee_schedule)
        if form.is_valid():
            form.save()
            messages.success(request, "Calendrier tarifaire mis à jour avec succès.")
            return redirect('school_modules:fee_schedule_list')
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
def fee_invoice_list(request):
    """Liste des factures avec filtres avancés."""
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'all')
    type_filter = request.GET.get('type', 'all')

    qs = request.space.invoices.order_by('-issue_date', '-pk')
    if status_filter == 'overdue':
        qs = qs.filter(status__in=PAYABLE, due_date__lt=timezone.localdate())
    elif status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if type_filter and type_filter != 'all':
        qs = qs.filter(invoice_type__iexact=type_filter)
    if query:
        qs = qs.filter(
            Q(invoice_number__icontains=query) | Q(student__admission_student__name__icontains=query)
        )

    page = Paginator(qs, 40).get_page(request.GET.get('page'))
    return render(
        request,
        'school_modules/fee_invoice_list.html',
        {
            'invoices': balances(page.object_list),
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
def fee_invoice_create(request):
    """Créer une nouvelle facture."""
    if request.method == 'POST':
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
def record_payment_view(request):
    return _payment(request, bulk=False)


@finance_required
def bulk_payment_view(request):
    return _payment(request, bulk=True)


def _payment(request, bulk):
    invoices = request.space.invoices.filter(status__in=PAYABLE).order_by('due_date', 'pk')
    selected = request.GET.get('invoice', '')
    initial = []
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
    if data is not None and form.is_valid() and lines.is_valid():
        try:
            receipts = settle(request.space, form.cleaned_data, [line for line in lines.cleaned_data if line])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "Versement enregistré · " + ", ".join(receipts))
            return redirect('school_modules:fee_invoice_list')
    return render(
        request,
        'school_modules/record_payment.html',
        {'form': form, 'lines': lines, 'bulk': bulk, 'available': invoices.exists()},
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
    form.fields['related_expense'].queryset = SchoolExpense.objects.filter(
        recorded_by__institute=request.space.school
    )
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
                if payment_filter == 'overdue':
                    invoices = invoices.filter(due_date__lt=timezone.localdate())
                elif payment_filter == 'pending':
                    invoices = invoices.filter(due_date__gte=timezone.localdate())
                recipients = recipients.filter(pk__in=invoices.values('student_id'))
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
    from decimal import Decimal

    space = request.space
    classes = Batch.objects.filter(department__institute=space.school).select_related('department', 'year')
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
        'aging': 'Retards',
        'by_payment_method': 'Encaissements par mode',
        'cash_flow': 'Mouvements de caisse',
    }
    mode = request.GET.get('report_type', 'overview')
    rows = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    total = paid = Decimal(0)
    for invoice in balances(qs):
        student = invoice.student
        days = (timezone.localdate() - invoice.due_date).days
        if mode == 'aging' and (days <= 0 or not invoice.remaining_balance):
            continue
        label = f"{student.admission_student.name} · {student.registration_number or student.pk}"
        if mode == 'by_student':
            key = label
        elif mode == 'by_class':
            key = str(student.batch) if student.batch else "Sans classe"
        elif mode == 'by_invoice_type':
            key = invoice.get_invoice_type_display()
        elif mode == 'aging':
            key = f"{label} · {invoice.invoice_number} · {days} j"
        else:
            key = f"{invoice.invoice_number} · {label}"
        rows[key][0] += 1
        rows[key][1] += invoice.total_amount
        rows[key][2] += invoice.paid_amount
        total += invoice.total_amount
        paid += invoice.paid_amount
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
            payment.transaction_status = 'refunded'
            payment.save()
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
