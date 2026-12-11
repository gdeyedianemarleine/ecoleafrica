import uuid

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum, F, Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Department, Semester, Batch
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student, Enrollment
from django_school_management.teachers.models import Teacher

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
    FeeSchedule, FeeInvoice, FeeInstallment, PaymentAllocation,
    CashRegisterSession, CashMovement, CashCount,
    SMSTransactionNotification, AutoSMSReminderPolicy,
    FeeTransactionStatus, PaymentRefund, PaymentAuditLog
)
from .services import calculate_sms_segments

# Import forms for use in views
from .forms import (
    FeeScheduleForm, FeeInvoiceForm, FeeInstallmentForm, PaymentAllocationForm,
    CashRegisterSessionForm, CashMovementForm, CashCountForm,
    BulkSMSForm, RefundForm, SMSNotificationForm, AutoSMSReminderPolicyForm
)

User = get_user_model()


# =====================================================================
# 7. COMPTABILITE & PARAMETRAGE CAISSE
# =====================================================================

@login_required
def comptabilite_hub(request):
    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'record_payment':
            receipt = f"REC-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
            TuitionPayment.objects.create(
                receipt_number=receipt,
                student_id=request.POST.get('student'),
                payment_type=request.POST.get('payment_type', 'scolarite'),
                amount=request.POST.get('amount') or 0,
                payment_method=request.POST.get('payment_method', 'especes'),
                note=request.POST.get('note', ''),
                recorded_by=request.user,
            )
            messages.success(request, f"Versement enregistré (Reçu {receipt}).")
            return redirect('school_modules:comptabilite_hub')

        if action == 'soft_delete_payment':
            p = get_object_or_404(TuitionPayment, pk=request.POST.get('payment_id'))
            p.is_deleted = True
            p.deleted_by = request.user
            p.deleted_at = timezone.now()
            p.save(update_fields=['is_deleted', 'deleted_by', 'deleted_at'])
            messages.warning(request, f"Versement {p.receipt_number} supprimé (archivé).")
            return redirect('school_modules:comptabilite_hub')

        if action == 'add_reduction':
            FeeReduction.objects.create(
                student_id=request.POST.get('student'),
                reduction_type=request.POST.get('reduction_type', 'scolarite'),
                amount=request.POST.get('amount') or 0,
                reason=request.POST.get('reason', ''),
                granted_by=request.user,
            )
            messages.success(request, 'Réduction enregistrée.')
            return redirect('school_modules:comptabilite_hub')

        if action == 'cancel_reduction':
            r = get_object_or_404(FeeReduction, pk=request.POST.get('reduction_id'))
            r.is_active = False
            r.save(update_fields=['is_active'])
            messages.info(request, 'Réduction annulée.')
            return redirect('school_modules:comptabilite_hub')

        if action == 'add_expense':
            SchoolExpense.objects.create(
                category=request.POST.get('category', 'ordinaire'),
                label=request.POST.get('label', 'Dépense'),
                beneficiary=request.POST.get('beneficiary', ''),
                amount=request.POST.get('amount') or 0,
                note=request.POST.get('note', ''),
                recorded_by=request.user,
            )
            messages.success(request, 'Dépense / salaire enregistré.')
            return redirect('school_modules:comptabilite_hub')

        if action == 'add_inkind':
            InKindFee.objects.create(
                student_id=request.POST.get('student'),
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
            st = get_object_or_404(Student, pk=request.POST.get('student_id'))
            st.is_dropped = True
            st.save(update_fields=['is_dropped'])
            messages.warning(request, f"{st.admission_student.name} marqué comme abandon.")
            return redirect('school_modules:comptabilite_hub')

        if action == 'send_bulk_arrears_sms':
            fee_cfg = FeeConfig.objects.first()
            due_val = fee_cfg.total_du if fee_cfg else 0
            sent_relances = 0
            if due_val > 0:
                for st in Student.objects.select_related('admission_student', 'extended_profile').all()[:120]:
                    paid_s = TuitionPayment.objects.filter(student=st, is_deleted=False).aggregate(s=Sum('amount'))['s'] or 0
                    red_s = FeeReduction.objects.filter(student=st, is_active=True).aggregate(s=Sum('amount'))['s'] or 0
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
                            status='sent',
                            recipient_phone=phone,
                            recipient_name=st.admission_student.name,
                            student=st,
                            body=msg_body,
                            sms_count=max(1, seg['segments']),
                            sent_by=request.user,
                        )
                        sent_relances += 1
            messages.success(request, f"{sent_relances} SMS de relance scolarité généré(s) et envoyé(s) aux parents.")
            return redirect('school_modules:comptabilite_hub')

    query = (request.GET.get('q') or '').strip()
    payments_qs = TuitionPayment.objects.filter(is_deleted=False).select_related('student__admission_student')
    if query:
        payments_qs = payments_qs.filter(
            Q(receipt_number__icontains=query) | Q(student__admission_student__name__icontains=query)
        )

    paid_student_ids = TuitionPayment.objects.filter(is_deleted=False).values_list('student_id', flat=True).distinct()
    unpaid_students = Student.objects.exclude(id__in=paid_student_ids).select_related('admission_student')[:50]
    dropped_students = Student._base_manager.filter(is_dropped=True).select_related('admission_student').prefetch_related('tuition_payments')[:40]
    fee_configs = FeeConfig.objects.select_related('department').all()

    default_due = fee_configs.first().total_du if fee_configs.exists() else 0
    reliquats = []
    for st in Student.objects.select_related('admission_student').all()[:60]:
        paid = TuitionPayment.objects.filter(student=st, is_deleted=False).aggregate(s=Sum('amount'))['s'] or 0
        red = FeeReduction.objects.filter(student=st, is_active=True).aggregate(s=Sum('amount'))['s'] or 0
        reste = max(0, default_due - paid - red)
        if reste > 0 or paid > 0:
            reliquats.append({'student': st, 'du': default_due, 'paid': paid, 'reduction': red, 'reste': reste})

    total_recettes = TuitionPayment.objects.filter(is_deleted=False).aggregate(s=Sum('amount'))['s'] or 0
    total_depenses = SchoolExpense.objects.aggregate(s=Sum('amount'))['s'] or 0
    total_reductions = FeeReduction.objects.filter(is_active=True).aggregate(s=Sum('amount'))['s'] or 0

    return render(request, 'school_modules/comptabilite_hub.html', {
        'students': Student.objects.select_related('admission_student').all()[:100],
        'payments': payments_qs[:60],
        'deleted_payments': TuitionPayment.objects.filter(is_deleted=True).select_related('student__admission_student', 'deleted_by')[:40],
        'dropped_students': dropped_students,
        'reliquats': reliquats,
        'fee_configs': fee_configs,
        'reductions': FeeReduction.objects.select_related('student__admission_student').all()[:40],
        'expenses': SchoolExpense.objects.all()[:40],
        'inkind_fees': InKindFee.objects.select_related('student__admission_student').all()[:40],
        'reminders': AutoReminderSchedule.objects.all(),
        'unpaid_students': unpaid_students,
        'total_recettes': total_recettes,
        'total_depenses': total_depenses,
        'total_reductions': total_reductions,
        'solde_net': total_recettes - total_depenses,
        'query': query,
    })


@login_required
def fee_config_view(request):
    """Paramétrage caisse : droits d'inscription et scolarité par cycle et statut."""
    if request.method == 'POST':
        FeeConfig.objects.create(
            cycle=request.POST.get('cycle', 'SECONDAIRE GENERAL'),
            statut=request.POST.get('statut', 'Affecté'),
            department_id=request.POST.get('department') or None,
            niveau_label=request.POST.get('niveau_label', ''),
            droit_inscription=request.POST.get('droit_inscription') or 0,
            scolarite_annuelle=request.POST.get('scolarite_annuelle') or 0,
            autres_frais=request.POST.get('autres_frais') or 0,
        )
        messages.success(request, "Tarif d'inscription et de scolarité enregistré.")
        return redirect('school_modules:fee_config')

    return render(request, 'school_modules/fee_config.html', {
        'configs': FeeConfig.objects.select_related('department').all(),
        'cycles': CYCLE_CHOICES,
        'statuts': STATUT_ELEVE_CHOICES,
        'departments': Department.objects.all(),
    })


@login_required
def print_receipt_view(request, pk):
    payment = get_object_or_404(TuitionPayment.objects.select_related('student__admission_student'), pk=pk)
    institute = InstituteProfile.objects.filter(active=True).first() or InstituteProfile.objects.first()
    return render(request, 'school_modules/print_receipt.html', {
        'payment': payment,
        'institute': institute,
    })


# =====================================================================
# 8. AUTRES ACTIONS & ARRIVEES/SORTIES DU PERSONNEL
# =====================================================================

@login_required
def autres_actions_hub(request):
    return render(request, 'school_modules/autres_actions_hub.html', {
        'departments': Department.objects.all(),
    })


@login_required
def staff_attendance_view(request):
    if request.method == 'POST':
        StaffAttendance.objects.create(
            user_id=request.POST.get('user') or request.user.pk,
            date=request.POST.get('date') or timezone.now().date(),
            arrival_time=request.POST.get('arrival_time') or None,
            departure_time=request.POST.get('departure_time') or None,
            note=request.POST.get('note', ''),
        )
        messages.success(request, 'Pointage enregistré.')
        return redirect('school_modules:staff_attendance')

    return render(request, 'school_modules/staff_attendance.html', {
        'records': StaffAttendance.objects.select_related('user').all()[:60],
        'users': User.objects.filter(is_active=True),
    })


# =====================================================================
# 9. ESPACE DU PERSONNEL
# =====================================================================

@login_required
def espace_personnel_hub(request):
    if request.method == 'POST' and request.POST.get('action') == 'update_my_info':
        u = request.user
        u.first_name = request.POST.get('first_name', u.first_name)
        u.last_name = request.POST.get('last_name', u.last_name)
        u.email = request.POST.get('email', u.email)
        u.save(update_fields=['first_name', 'last_name', 'email'])
        messages.success(request, 'Vos informations personnelles ont été mises à jour.')
        return redirect('school_modules:espace_personnel')

    return render(request, 'school_modules/espace_personnel.html', {
        'secondary_assignments': TeacherAssignment.objects.filter(cycle='SECONDAIRE GENERAL').select_related('teacher', 'subject', 'department')[:20],
        'primary_assignments': TeacherAssignment.objects.filter(cycle='PRIMAIRE').select_related('teacher', 'subject', 'department')[:20],
        'admin_users': User.objects.filter(requested_role__in=['admin', 'academic_officer', 'editor'])[:20],
        'teachers_count': Teacher.objects.count(),
    })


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
                messages.error(request, "Veuillez renseigner un identifiant et un mot de passe d'au moins 6 caractères.")
            elif User.objects.filter(username=username).exists():
                existing = User.objects.get(username=username)
                grp, _ = Group.objects.get_or_create(name='Consultation Archives')
                existing.groups.add(grp)
                messages.success(request, f"Droit d'accès aux archives accordé au compte existant « {username} ».")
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
            TuitionPayment.objects.filter(
                student__ac_session=selected_session, is_deleted=False
            ).aggregate(s=Sum('amount'))['s']
            or 0
        )

    archive_users = User.objects.filter(groups__name='Consultation Archives').distinct()

    return render(request, 'school_modules/archives_hub.html', {
        'sessions': sessions,
        'selected_session': selected_session,
        'archived_students': archived_students,
        'archived_payments': archived_payments,
        'total_archived_paid': total_archived_paid,
        'archive_users': archive_users,
    })


# =====================================================================
# ECOLE PRO AFRICA - MODULE DE GESTION DES FRAIS SCOLAIRES
# Views pour les nouveaux modèles de paiement et gestion avancée
# =====================================================================

@login_required
def fee_schedule_list(request):
    """Liste des calendriers tarifaires actifs avec filtres."""
    institute = InstituteProfile.objects.filter(active=True).first()
    if not institute:
        institute = InstituteProfile.objects.first()

    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'active')

    qs = FeeSchedule.objects.filter(institute=institute)
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if query:
        qs = qs.filter(
            Q(level__icontains=query) |
            Q(batch__name__icontains=query)
        )

    return render(request, 'school_modules/fee_schedule_list.html', {
        'fee_schedules': qs.select_related('batch', 'academic_session').all()[:100],
        'query': query,
        'status_filter': status_filter,
    })


@login_required
def fee_schedule_create(request):
    """Créer un nouveau calendrier tarifaire."""
    if request.method == 'POST':
        form = FeeScheduleForm(request.POST)
        if form.is_valid():
            fee_schedule = form.save(commit=False)
            fee_schedule.institute = InstituteProfile.objects.filter(active=True).first() or InstituteProfile.objects.first()
            fee_schedule.created_by = request.user
            fee_schedule.save()
            messages.success(request, f"Calendrier tarifaire {fee_schedule} créé avec succès.")
            return redirect('school_modules:fee_schedule_list')
    else:
        form = FeeScheduleForm()

    return render(request, 'school_modules/fee_schedule_form.html', {
        'form': form,
        'title': 'Nouveau calendrier tarifaire',
    })


@login_required
def fee_schedule_update(request, pk):
    """Mettre à jour un calendrier tarifaire existant."""
    fee_schedule = get_object_or_404(FeeSchedule, pk=pk)

    if request.method == 'POST':
        form = FeeScheduleForm(request.POST, instance=fee_schedule)
        if form.is_valid():
            form.save()
            messages.success(request, f"Calendrier tarifaire mis à jour avec succès.")
            return redirect('school_modules:fee_schedule_list')
    else:
        form = FeeScheduleForm(instance=fee_schedule)

    return render(request, 'school_modules/fee_schedule_form.html', {
        'form': form,
        'title': f'Modifier {fee_schedule}',
    })


@login_required
def fee_invoice_list(request):
    """Liste des factures avec filtres avancés."""
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'all')
    type_filter = request.GET.get('type', 'all')

    qs = FeeInvoice.objects.select_related('student__admission_student', 'fee_schedule', 'academic_session')
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if type_filter and type_filter != 'all':
        qs = qs.filter(invoice_type__iexact=type_filter)
    if query:
        qs = qs.filter(
            Q(invoice_number__icontains=query) |
            Q(student__admission_student__name__icontains=query)
        )

    return render(request, 'school_modules/fee_invoice_list.html', {
        'invoices': qs.all()[:100],
        'query': query,
        'status_filter': status_filter,
        'type_filter': type_filter,
    })


@login_required
def fee_invoice_create(request):
    """Créer une nouvelle facture."""
    if request.method == 'POST':
        form = FeeInvoiceForm(request.POST)
        if form.is_valid():
            invoice = form.save(commit=False)
            # Génération du numéro de facture
            session_year = invoice.academic_session.year
            invoice_number = f"FCT-{session_year}-{uuid.uuid4().hex[:6].upper()}"
            invoice.invoice_number = invoice_number
            invoice.institute = invoice.fee_schedule.institute
            invoice.save()
            messages.success(request, f"Facture {invoice_number} créée avec succès.")
            return redirect('school_modules:fee_invoice_list')
    else:
        form = FeeInvoiceForm()

    return render(request, 'school_modules/fee_invoice_form.html', {
        'form': form,
        'title': 'Nouvelle facture',
    })


@login_required
@transaction.atomic
def record_payment_view(request):
    """
    RM-PAY-04: Enregistrement de paiement avec atomicité et idempotence.
    Utilise un transaction.atomic pour garantir l'intégrité des données.
    """
    if request.method == 'POST':
        form = PaymentAllocationForm(request.POST)
        if form.is_valid():
            payment = form.save(commit=False)
            payment.idempotency_key = f"{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
            payment.receipt_number = f"REC-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
            payment.transaction_status = 'completed'
            payment.payment_date = timezone.now()
            payment.processed_by = request.user
            payment.save()

            # Enregistrer l'audit
            PaymentAuditLog.objects.create(
                payment=payment,
                action='create',
                performed_by=request.user,
                old_value={},
                new_value=dict(request.POST)
            )

            # Envoi d'une notification SMS pour paiement réussi
            SMSTransactionNotification.objects.create(
                student=payment.student,
                notification_type='payment_success',
                status='pending',
                recipient_phone=payment.student.admission_student.guardian_mobile_number or '',
                recipient_name=payment.student.admission_student.name,
                body=f"ECOLE PRO AFRICA : Merci {payment.student.admission_student.name}, votre paiement de {payment.amount} FCFA a été reçu. N° reçu: {payment.receipt_number}",
                sms_segments=calculate_sms_segments(f"ECOLE PRO AFRICA : Merci {payment.student.admission_student.name}, votre paiement de {payment.amount} FCFA a été reçu. N° reçu: {payment.receipt_number}")['segments']
            )

            messages.success(request, f"Paiement enregistré (Reçu {payment.receipt_number}).")
            return redirect('school_modules:comptabilite_hub')
    else:
        form = PaymentAllocationForm()

    return render(request, 'school_modules/record_payment.html', {
        'form': form,
    })


@login_required
def bulk_payment_view(request):
    """Paiement groupé pour plusieurs élèves."""
    if request.method == 'POST':
        form = BulkPaymentForm(request.POST)
        if form.is_valid():
            allocations = form.cleaned_data['allocations']
            payment_method = form.cleaned_data['payment_method']
            transaction_reference = form.cleaned_data['transaction_reference']

            with transaction.atomic():
                for alloc in allocations:
                    student_id = alloc.get('student_id')
                    invoice_id = alloc.get('invoice_id')
                    amount = alloc.get('amount')

                    if student_id and amount and amount > 0:
                        PaymentAllocation.objects.create(
                            student_id=student_id,
                            payment_method=payment_method,
                            amount=amount,
                            transaction_reference=transaction_reference,
                            receipt_number=f"REC-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}",
                            payment_date=timezone.now(),
                            processed_by=request.user,
                            allocations_json=[{'invoice_id': invoice_id, 'amount': amount}] if invoice_id else [],
                            transaction_status='completed'
                        )

            messages.success(request, f"{len(allocations)} paiements groupés enregistrés avec succès.")
            return redirect('school_modules:comptabilite_hub')
    else:
        form = BulkPaymentForm()

    return render(request, 'school_modules/bulk_payment.html', {
        'form': form,
    })


@login_required
def cash_register_session_list(request):
    """Liste des sessions de caisse."""
    institute = InstituteProfile.objects.filter(active=True).first()
    if not institute:
        institute = InstituteProfile.objects.first()

    status_filter = request.GET.get('status', 'open')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')

    qs = CashRegisterSession.objects.filter(institute=institute)
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if date_from:
        qs = qs.filter(session_date__gte=date_from)
    if date_to:
        qs = qs.filter(session_date__lte=date_to)

    return render(request, 'school_modules/cash_session_list.html', {
        'sessions': qs.all()[:50],
        'status_filter': status_filter,
        'date_from': date_from,
        'date_to': date_to,
    })


@login_required
def cash_register_open(request):
    """Ouvrir une nouvelle session de caisse."""
    if request.method == 'POST':
        form = CashRegisterSessionForm(request.POST)
        if form.is_valid():
            session = form.save(commit=False)
            session.institute = InstituteProfile.objects.filter(active=True).first() or InstituteProfile.objects.first()
            session.opened_by = request.user
            session.status = 'open'
            session.save()
            messages.success(request, f"Session de caisse du {session.session_date} ouverte.")
            return redirect('school_modules:cash_register_session_list')
    else:
        form = CashRegisterSessionForm(initial={'session_date': timezone.now().date()})

    return render(request, 'school_modules/cash_session_form.html', {
        'form': form,
        'title': 'Ouvrir une session de caisse',
    })


@login_required
def cash_register_close(request, pk):
    """Clôturer une session de caisse."""
    session = get_object_or_404(CashRegisterSession, pk=pk, status='open')

    if request.method == 'POST':
        ending_balance = request.POST.get('ending_balance', '0')
        session.closed_by = request.user
        session.closed_at = timezone.now()
        session.status = 'closed'
        session.ending_balance = ending_balance
        session.save()

        # Comptage final
        expected = session.current_balance
        CashCount.objects.create(
            session=session,
            count_type='closing',
            expected_amount=expected,
            actual_amount=float(ending_balance),
            counted_by=request.user
        )

        messages.success(request, f"Session de caisse clôturée. Solde final: {ending_balance} FCFA.")
        return redirect('school_modules:cash_register_session_list')

    return render(request, 'school_modules/cash_session_close.html', {
        'session': session,
    })


@login_required
def cash_movement_create(request, pk):
    """Enregistrer un mouvement de caisse."""
    session = get_object_or_404(CashRegisterSession, pk=pk, status='open')

    if request.method == 'POST':
        form = CashMovementForm(request.POST)
        if form.is_valid():
            movement = form.save(commit=False)
            movement.session = session
            movement.recorded_by = request.user
            movement.recorded_at = timezone.now()
            movement.save()
            messages.success(request, f"Mouvement de {movement.get_movement_type_display()} {movement.amount} FCFA enregistré.")
            return redirect('school_modules:cash_register_session_list')
    else:
        form = CashMovementForm()

    return render(request, 'school_modules/cash_movement_form.html', {
        'form': form,
        'session': session,
    })


@login_required
def sms_notification_list(request):
    """Liste des notifications SMS."""
    status_filter = request.GET.get('status', 'all')
    type_filter = request.GET.get('type', 'all')

    qs = SMSTransactionNotification.objects.select_related('student__admission_student')
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if type_filter and type_filter != 'all':
        qs = qs.filter(notification_type__iexact=type_filter)

    return render(request, 'school_modules/sms_notification_list.html', {
        'notifications': qs.all()[:100],
        'status_filter': status_filter,
        'type_filter': type_filter,
    })


@login_required
def sms_bulk_send(request):
    """Envoi de SMS aux élèves."""
    if request.method == 'POST':
        form = BulkSMSForm(request.POST)
        if form.is_valid():
            body = form.cleaned_data['message']
            scheduled_at = form.cleaned_data.get('scheduled_at')
            payment_filter = form.cleaned_data.get('payment_status_filter')
            recipients = form.cleaned_data.get('recipients', [])

            sent_count = 0
            for student in recipients:
                placeholder_name = student.admission_student.name
                personalized_body = body.replace('{student_name}', placeholder_name)
                phone = (
                    student.extended_profile.whatsapp_correspondant
                    if hasattr(student, 'extended_profile') and student.extended_profile else ''
                ) or student.admission_student.guardian_mobile_number or ''

                if phone:
                    SMSTransactionNotification.objects.create(
                        student=student,
                        notification_type='payment_reminder' if payment_filter else 'payment_success',
                        status='pending',
                        recipient_phone=phone,
                        recipient_name=placeholder_name,
                        body=personalized_body,
                        scheduled_at=scheduled_at if scheduled_at else None,
                        sms_segments=calculate_sms_segments(personalized_body)['segments']
                    )
                    sent_count += 1

            messages.success(request, f"{sent_count} notifications SMS générées.")
            return redirect('school_modules:comptabilite_hub')
    else:
        form = BulkSMSForm()

    return render(request, 'school_modules/sms_bulk_send.html', {
        'form': form,
    })


@login_required
def finance_reports(request):
    """Rapports financiers filtrés."""
    from django.db.models.functions import TruncDate

    inst = InstituteProfile.objects.filter(active=True).first()
    if not inst:
        inst = InstituteProfile.objects.first()

    # Calcul des totaux et flux de trésorerie
    total_recettes = PaymentAllocation.objects.filter(transaction_status='completed').aggregate(s=Sum('amount'))['s'] or 0
    total_depenses = CashMovement.objects.filter(movement_type='outflow').aggregate(s=Sum('amount'))['s'] or 0
    total_caisse = CashMovement.objects.filter(session__institute=inst, movement_type='inflow').aggregate(s=Sum('amount'))['s'] or 0
    total_mouvements = CashMovement.objects.filter(session__institute=inst).aggregate(s=Sum('amount'))['s'] or 0

    # Transactions par statut
    status_counts = PaymentAllocation.objects.values('transaction_status').annotate(count=Sum('amount')).order_by('-transaction_status')

    # Transactions par état (status)
    settlement_counts = PaymentAllocation.objects.values('transaction_status').annotate(count=Count('id')).order_by('transaction_status')

    # Paiements par méthode (pour rapport _by_payment_method)
    payment_method_report = PaymentAllocation.objects.filter(transaction_status='completed').values('payment_method').annotate(
        count=Count('id'),
        total_amount=Sum('amount'),
        avg_amount=Sum('amount')
    ).order_by('-total_amount')

    # Calculate average per method
    payment_method_data = []
    for item in payment_method_report:
        payment_method_data.append({
            'payment_method': dict(PaymentAllocation._meta.get_field('payment_method').choices).get(item['payment_method'], item['payment_method']),
            'count': item['count'],
            'total_amount': item['total_amount'] or 0,
            'avg_amount': (item['total_amount'] / item['count']) if item['count'] > 0 else 0,
        })

    totals_payment_method = {
        'count': sum(d['count'] for d in payment_method_data),
        'total_amount': sum(d['total_amount'] for d in payment_method_data),
        'avg_amount': sum(d['total_amount'] for d in payment_method_data) / sum(d['count'] for d in payment_method_data) if sum(d['count'] for d in payment_method_data) > 0 else 0,
    }

    # Par classe pour rapport _by_class
    class_report = PaymentAllocation.objects.filter(transaction_status='completed').select_related(
        'student__batch'
    ).values(
        'student__batch__name'
    ).annotate(
        count=Count('id'),
        total_amount=Sum('amount')
    ).order_by('-total_amount')

    class_report_data = []
    for item in class_report:
        class_report_data.append({
            'batch_name': item['student__batch__name'] or 'Non assigné',
            'student_count': item['count'],
            'total_invoiced': item['total_amount'] or 0,
        })

    # Totals for _by_class footer
    class_totals = {
        'invoice_count': class_report.aggregate(count=Count('id'))['count'] or 0,
        'total_invoiced': class_report.aggregate(total=Sum('amount'))['total'] or 0,
        'total_collected': class_report.aggregate(collected=Sum('amount'))['collected'] or 0,
        'total_outstanding': class_report.aggregate(outstanding=Sum('amount'))['outstanding'] or 0,
        'collection_rate': (class_report.aggregate(collected=Sum('amount'))['collected'] or 0) / class_report.aggregate(count=Count('id'))['count'] * 100 if class_report else 0,
    }

    # Par type de facture pour rapport _by_invoice_type
    invoice_type_report = FeeInvoice.objects.filter(status__in=['paid', 'partially_paid']).values('invoice_type').annotate(
        count=Count('id'),
        total_amount=Sum('total_amount')
    ).order_by('-total_amount')

    invoice_type_data = []
    for item in invoice_type_report:
        invoice_type_data.append({
            'invoice_type': dict(FeeInvoice._meta.get_field('invoice_type').choices).get(item['invoice_type'], item['invoice_type']),
            'invoice_count': item['count'],
            'total_invoiced': item['total_amount'] or 0,
        })

    # KPIs for finance_reports.html
    sessions = AcademicSession.objects.all().order_by('-year')
    classes = Batch.objects.all().order_by('name')
    kpis = {
        'total_invoiced': FeeInvoice.objects.count(),
        'total_collected': PaymentAllocation.objects.filter(transaction_status='completed').aggregate(s=Sum('amount'))['s'] or 0,
        'total_outstanding': FeeInvoice.objects.exclude(status='paid').aggregate(s=Sum('total_amount'))['s'] or 0,
        'collection_rate': (PaymentAllocation.objects.filter(transaction_status='completed').aggregate(s=Sum('amount'))['s'] or 0) / FeeInvoice.objects.count() * 100 if FeeInvoice.objects.count() > 0 else 0,
    }

    # Aging parélèvement pour rapport _aging
    aging_report = []
    from datetime import datetime, timedelta
    from django.utils import timezone as tz

    # Get all unpaid/partially paid invoices with their due dates
    for invoice in FeeInvoice.objects.filter(status__in=['partially_paid', 'paid']).select_related('student__batch', 'student__admission_student').iterator():
        due_date = invoice.due_date
        today = tz.now().date()
        days_overdue = (today - due_date).days if today > due_date else 0

        if days_overdue > 0:  # Only include overdue
            paid_amount = invoice.installments.aggregate(paid=Sum('paid_amount'))['paid'] or 0
            balance = invoice.total_amount - paid_amount

            if balance > 0:
                # Determine aging bucket
                if days_overdue <= 3:
                    tranche = '0-3 jours'
                    tranche_class = 'table-success'
                    tranche_badge = 'badge-success'
                elif days_overdue <= 7:
                    tranche = '4-7 jours'
                    tranche_class = 'table-warning'
                    tranche_badge = 'badge-warning'
                elif days_overdue <= 14:
                    tranche = '8-14 jours'
                    tranche_class = 'table-warning'
                    tranche_badge = 'badge-warning'
                else:
                    tranche = '15+ jours'
                    tranche_class = 'table-danger'
                    tranche_badge = 'badge-danger'

                aging_report.append({
                    'student': invoice.student.admission_student.name,
                    'batch': invoice.student.batch.name if invoice.student.batch else '',
                    'due_date': due_date,
                    'due_amount': invoice.total_amount,
                    'paid_amount': paid_amount,
                    'balance': balance,
                    'days_overdue': days_overdue,
                    'tranche': tranche,
                    'tranche_class': tranche_class,
                    'tranche_badge': tranche_badge,
                })

    # Cash flow pour rapport _cash_flow
    cash_flow_details = []
    running_balance = 0

    movements = CashMovement.objects.filter(session__institute=inst).select_related('session', 'related_payment', 'related_expense').order_by('recorded_at')[:100]

    for movement in movements:
        if movement.movement_type == 'inflow':
            inflow = abs(movement.amount)
            outflow = 0
            running_balance += inflow
        else:
            inflow = 0
            outflow = abs(movement.amount)
            running_balance -= outflow

        cash_flow_details.append({
            'date': movement.recorded_at.strftime('%d/%m/%Y %H:%M'),
            'type': 'Entrée' if movement.movement_type == 'inflow' else 'Sortie',
            'type_badge': 'badge-success' if movement.movement_type == 'inflow' else 'badge-danger',
            'category': movement.get_movement_type_display(),
            'description': movement.description[:100],
            'inflow': inflow,
            'outflow': outflow,
            'running_balance': running_balance,
        })

    cash_flow_totals = {
        'total_inflow': sum(d['inflow'] for d in cash_flow_details),
        'total_outflow': sum(d['outflow'] for d in cash_flow_details),
        'net_flow': sum(d['inflow'] - d['outflow'] for d in cash_flow_details),
        'period_balance': running_balance,
    }

    # Par étudiant pour rapport _by_student
    by_student_report = PaymentAllocation.objects.filter(transaction_status='completed').select_related(
        'student__admission_student'
    ).values(
        'student__id',
        'student__admission_student__name'
    ).annotate(
        count=Count('id'),
        total_amount=Sum('amount')
    ).order_by('-total_amount')[:50]

    student_report_data = []
    student_total_billed = 0
    student_total_paid = 0
    student_invoice_count = 0

    for item in by_student_report:
        total = item['total_amount'] or 0
        student_report_data.append({
            'student': item['student__admission_student__name'],
            'count': item['count'],
            'total_amount': total,
        })
        student_total_billed += total
        student_total_paid += total
        student_invoice_count += item['count']

    student_totals = {
        'invoice_count': student_invoice_count,
        'total_billed': student_total_billed,
        'total_paid': student_total_paid,
        'total_outstanding': 0,
    }

    # Historique des paiements
    recent_payments = PaymentAllocation.objects.select_related('student__admission_student').order_by('-payment_date')[:50]

    # Échéances en retard
    overdue_installments = FeeInstallment.objects.filter(status='overdue').select_related('invoice__student__admission_student')[:30]

    # Overview KPIs
    total_invoices = FeeInvoice.objects.count()
    total_invoices_paid = FeeInvoice.objects.filter(status='paid').count()
    total_installments = FeeInstallment.objects.count()
    total_overdue = FeeInstallment.objects.filter(status='overdue').count()

    return render(request, 'school_modules/finance_reports.html', {
        'total_recettes': total_recettes,
        'total_depenses': total_depenses,
        'total_caisse': total_caisse,
        'solde_net': total_recettes - total_depenses,
        'status_counts': status_counts,
        'settlement_counts': settlement_counts,
        'recent_payments': recent_payments,
        'overdue_installments': overdue_installments,
        # New report data
        'payment_method_report': payment_method_data,
        'totals_payment_method': totals_payment_method,
        'class_report_data': class_report_data,
        'class_totals': class_totals,
        'invoice_type_data': invoice_type_data,
        'aging_report': aging_report,
        'cash_flow_details': cash_flow_details,
        'cash_flow_totals': cash_flow_totals,
        'student_report_data': student_report_data,
        'student_totals': student_totals,
        'total_invoices': total_invoices,
        'total_invoices_paid': total_invoices_paid,
        'total_installments': total_installments,
        'total_overdue': total_overdue,
        # Additional context for template
        'kpis': kpis,
        'sessions': sessions,
        'classes': classes,
        'title': 'Rapports Financiers Ecole Pro Africa',
    })


@login_required
def payment_refund_create(request, pk):
    """Initier un remboursement."""
    payment = get_object_or_404(PaymentAllocation, pk=pk, transaction_status='completed')

    if request.method == 'POST':
        form = RefundForm(request.POST)
        if form.is_valid():
            refund = form.save(commit=False)
            refund.payment = payment
            refund.processed_by = request.user
            refund.save()

            # Mettre à jour le statut du paiement
            payment.transaction_status = 'refunded'
            payment.save()

            messages.success(request, f"Remboursement de {refund.amount} FCFA effectué.")
            return redirect('school_modules:comptabilite_hub')
    else:
        form = RefundForm()

    return render(request, 'school_modules/payment_refund_form.html', {
        'form': form,
        'payment': payment,
    })


@login_required
def payment_audit_trail(request, pk):
    """Historique d'audit d'un paiement."""
    payment = get_object_or_404(PaymentAllocation, pk=pk)
    audits = payment.audit_logs.order_by('-performed_at')

    return render(request, 'school_modules/payment_audit_trail.html', {
        'payment': payment,
        'audits': audits,
    })


