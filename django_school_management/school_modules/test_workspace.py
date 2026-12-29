from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.institute.models import InstituteProfile
from .models import (
    CashRegisterSession,
    DailyAttendance,
    SchoolPolicy,
    UserModulePermission,
    ClassCapacity,
    DevoirMaison,
    FeeInvoice,
    PaymentAllocation,
    StudentConductAbsence,
    TeacherAssignment,
    TimetableSlot,
    UserSchoolMembership,
)
from .tests import SchoolModulesFixtureMixin


def url(name, *args):
    return reverse('school_modules:' + name, args=args)


class WorkspaceTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.other = InstituteProfile.objects.create(name='Autre école', active=True, school_code='0287')
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.today = timezone.localdate()

    def test_management_menu_respects_account_and_admission_permissions(self):
        for role in ('director', 'fondateur', 'directeur_general'):
            with self.subTest(role=role):
                self.user.requested_role = role
                self.user.save(update_fields=['requested_role'])
                response = self.client.get(reverse('index_view'))
                self.assertContains(response, url('student_directory'))
                self.assertNotContains(response, reverse('students:admitted_student_list'))
                self.assertNotContains(response, reverse('account:create_staff_account'))

    def test_admissions_need_active_enrollment_rights(self):
        page = reverse('students:admitted_student_list')
        self.assertEqual(self.client.get(page).status_code, 200)
        UserSchoolMembership.objects.create(user=self.user, institute=self.institute, role='accountant')
        self.assertEqual(self.client.get(page).status_code, 403)

    def invoice(self, number='FACT-1'):
        return FeeInvoice.objects.create(
            institute=self.institute,
            student=self.student,
            invoice_number=number,
            status='issued',
            issue_date=self.today - timedelta(days=6),
            due_date=self.today - timedelta(days=1),
            invoice_type='tuition',
            total_amount=10000,
        )

    def pay(self, invoice, amount, reference='V1', other=None):
        data = {
            'reference': reference,
            'method': 'especes',
            'form-TOTAL_FORMS': 2 if other else 1,
            'form-INITIAL_FORMS': 0,
            'form-0-invoice': invoice.pk,
            'form-0-amount': amount,
        }
        if other:
            data.update({'form-1-invoice': other.pk, 'form-1-amount': 12000})
        return self.client.post(url('bulk_payment' if other else 'record_payment'), data)

    def test_school_switch_respects_local_role_and_never_assigns_an_unknown_school(self):
        self.invoice()
        self.assertEqual(self.client.get('/dashboard/').context['overdue'], 1)
        UserSchoolMembership.objects.create(institute=self.other, user=self.user, role='teacher')
        session = self.client.session
        session['selected_school_id'] = self.other.pk
        session.save()
        page = self.client.get('/dashboard/')
        self.assertEqual(page.context['total_students'], 0)
        self.assertNotContains(page, 'FACT-1')
        self.assertEqual(self.client.get(url('fee_invoice_list')).status_code, 403)
        self.user.refresh_from_db()
        self.assertEqual(self.user.institute_id, self.institute.pk)

    def test_teacher_assignment_and_student_scope(self):
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get('/dashboard/').context['total_students'], 0)
        self.assertEqual(self.client.get(url('user_access')).status_code, 403)
        self.assertEqual(self.client.get(url('password_activation')).status_code, 403)
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=self.batch)
        self.assertEqual(self.client.get('/dashboard/').context['total_students'], 1)
        self.assertContains(self.client.get(url('teacher_dashboard_ecolemedia')), self.department.name)
        self.assertEqual(self.client.post(url('timetable_hub'), {'action': 'add_slot'}).status_code, 403)
        self.assertEqual(self.client.get(url('record_payment')).status_code, 403)

    def test_attendance_corrects_month_in_place_and_rejects_bad_bulk(self):
        data = dict(
            action='single',
            student=self.student.pk,
            trimestre=1,
            absence_hours=2,
            month_label=self.today.strftime('%Y-%m'),
            conduct_score='15.5',
            appreciation='Bien',
        )
        path = url('conduite_absences')
        self.assertEqual(self.client.post(path, data).status_code, 302)
        self.client.post(path, dict(data, absence_hours=4))
        self.assertEqual(StudentConductAbsence.objects.get().absence_hours, 4)
        self.client.post(path, dict(data, conduct_score=22, absence_hours=50))
        self.client.post(path, {**data, 'action': 'bulk_class', f'abs_{self.student.pk}': 1, 'abs_99999': 5})
        self.assertEqual(StudentConductAbsence.objects.get().absence_hours, 4)
        self.client.post(path, {**data, 'action': 'bulk_class', f'abs_{self.student.pk}': 3})
        record = StudentConductAbsence.objects.get()
        self.assertEqual(record.appreciation, 'Bien')
        self.assertEqual(record.absence_hours, 3)
        self.assertEqual(self.client.get('/dashboard/').context['absences'], 1)

    def test_payment_partial_retry_overpayment_and_report(self):
        invoice = self.invoice()
        self.assertEqual(self.pay(invoice, 4000).status_code, 302)
        self.pay(invoice, 4000)
        self.pay(invoice, 8000, 'V2')
        self.assertEqual(PaymentAllocation.objects.count(), 1)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'partially_paid')
        self.assertEqual(invoice.remaining_balance, 6000)
        self.assertEqual(self.client.get(url('finance_reports')).context['rate'], 40)
        self.assertEqual(self.client.get(url('sms_notification_list')).status_code, 200)
        self.assertEqual(self.pay(invoice, 6000, 'V3').status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')
        self.assertEqual(self.client.get('/dashboard/').context['overdue'], 0)
        self.assertEqual(self.client.get(url('finance_reports')).context['outstanding'], 0)

    def test_receipt_and_refund(self):
        invoice = self.invoice()
        self.pay(invoice, 10000)
        payment = PaymentAllocation.objects.get()
        self.assertContains(self.client.get(url('payment_audit_trail', payment.pk)), payment.receipt_number)
        path = url('payment_refund_create', payment.pk)
        self.client.post(path, {'amount': 9000, 'reason': 'student_error'})
        self.assertEqual(invoice.remaining_balance, 0)
        self.client.post(path, {'amount': 10000, 'reason': 'student_error'})
        self.assertEqual(invoice.remaining_balance, 10000)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'issued')
        self.assertEqual(payment.audit_logs.count(), 2)

    def test_bulk_payment_atomic(self):
        invoice = self.invoice()
        self.pay(invoice, 2000, other=self.invoice('FACT-2'))
        self.assertFalse(PaymentAllocation.objects.exists())
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'issued')

    def test_invoice_creation_without_schedule_and_validation(self):
        path = url('fee_invoice_create')
        data = dict(
            student=self.student.pk,
            issue_date=self.today,
            due_date=self.today,
            total_amount=12000,
            invoice_type='tuition',
            status='issued',
        )
        self.client.post(path, dict(data, total_amount=-1))
        self.client.post(path, dict(data, due_date=self.today - timedelta(days=1)))
        self.client.post(path, dict(data, status='paid'))
        self.assertFalse(FeeInvoice.objects.exists())
        response = self.client.post(path, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(FeeInvoice.objects.get().institute, self.institute)
        self.assertEqual(self.client.get(url('fee_invoice_list')).status_code, 200)

    def test_timetable_conflict_and_adjacent_lesson(self):
        path = url('timetable_hub')
        slot = dict(
            action='add_slot',
            department=self.department.pk,
            subject=self.subject.pk,
            teacher=self.teacher.pk,
            room='B1',
            day_of_week=1,
            start_time='08:00',
            end_time='09:00',
        )
        self.client.post(path, slot)
        self.client.post(path, dict(slot, start_time='08:30', end_time='09:30'))
        self.client.post(path, dict(slot, start_time='11:00', end_time='10:00'))
        self.assertEqual(TimetableSlot.objects.count(), 1)
        self.client.post(path, dict(slot, start_time='09:00', end_time='10:00'))
        self.assertEqual(TimetableSlot.objects.count(), 2)

    def test_cash_reconciliation(self):
        path = url('cash_register_open')
        data = dict(session_date=self.today, starting_balance=20000)
        self.client.post(path, data)
        self.client.post(path, data)
        session = CashRegisterSession.objects.get()
        self.assertEqual(self.client.get(url('cash_register_session_list')).status_code, 200)
        self.client.post(
            url('cash_movement_create', session.pk),
            dict(movement_type='outflow', amount=1500, description='Livres'),
        )
        self.assertEqual(session.current_balance, 18500)
        path = url('cash_register_close', session.pk)
        self.client.post(path, dict(ending_balance=18000))
        self.assertFalse(session.counts.exists())
        self.client.post(path, dict(ending_balance=18000, notes='Écart à vérifier'))
        self.assertEqual(session.counts.get().discrepancy, -500)

    def test_student_sees_only_own_homework_and_no_staff_tools(self):
        DevoirMaison.objects.create(
            department=self.department,
            subject=self.subject,
            due_date=self.today,
            title='Exercices de géométrie',
            instructions='Page 23',
        )
        self.other_user.requested_role = 'student'
        self.other_user.employee_or_student_id = self.student.registration_number
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertContains(self.client.get('/dashboard/'), 'Exercices de géométrie')
        self.assertEqual(self.client.get(url('notes_hub')).status_code, 403)
        self.assertEqual(self.client.get(url('conduite_absences')).status_code, 403)

    def test_capacity_on_enrollment(self):
        ClassCapacity.objects.create(department=self.department, ac_session=self.session, max_students=1)
        response = self.client.post(
            url('inscription_complete'),
            {
                'nom': 'TEST',
                'prenoms': 'Ada',
                'niveau_label': self.department.name,
                'matricule': 'MAT002',
                'telephonewh': '0102030405', 'idsexe': 'F', 'date_naissance': '2012-02-01',
            },
            follow=True,
        )
        self.assertContains(response, 'effectif maximum')
        self.assertEqual(self.batch.students.count(), 1)

    def test_limited_dashboard_hides_denied_links_and_actions(self):
        UserModulePermission.objects.create(user=self.user, allowed_modules=['notes'], can_create=False, can_edit=False)
        page = self.client.get('/dashboard/')
        self.assertContains(page, url('notes_hub'))
        for name in ('fee_invoice_list', 'parametrage_hub', 'user_access', 'inscription_complete',
                     'timetable_hub', 'statistiques_hub', 'impressions_hub', 'espace_personnel'):
            self.assertNotContains(page, url(name))
            self.assertEqual(self.client.get(url(name)).status_code, 403)
        self.assertNotContains(page, 'class="btn btn-light" href="%s"' % url('daily_attendance'))
        for label in ('Encaisser', 'Inscrire un élève'):
            self.assertNotContains(page, label)
        self.assertEqual(self.client.get(reverse('account:create_staff_account')).status_code, 403)

    def test_school_year_shared_by_overview_and_statistics(self):
        from django_school_management.academics.models import AcademicSession
        other_year = AcademicSession.objects.create(year=2032, created_by=self.user)
        self.assertEqual(self.client.get('/dashboard/').context['active_academic_year'], str(self.session))
        self.institute.current_session = other_year
        self.institute.save()
        for page in ('/dashboard/', url('statistiques_hub')):
            self.assertEqual(self.client.get(page).context['total_students'], 0)
        self.assertEqual(self.client.get(url('inscription_hub')).context['total_enrolled'], 0)

    def test_absences_distinct_across_registers(self):
        call = DailyAttendance.objects.create(institute=self.institute, student=self.student,
                                              department=self.department, day=self.today, status='late')
        self.assertEqual(self.client.get('/dashboard/').context['absences'], 0)
        call.status = 'excused'
        call.save()
        self.assertEqual(self.client.get('/dashboard/').context['absences'], 1)
        StudentConductAbsence.objects.create(student=self.student, month_label=self.today.strftime('%Y-%m'), absence_hours=2)
        self.assertEqual(self.client.get('/dashboard/').context['absences'], 1)

    def test_finance_overview_filter_and_closed_period(self):
        UserSchoolMembership.objects.create(user=self.user, institute=self.institute, role='accountant')
        unpaid = self.invoice()
        paid = self.invoice('SOLDÉE')
        paid.status = 'paid'
        paid.save()
        SchoolPolicy.objects.create(institute=self.institute, sector='public', finance_mode='closed')
        page = self.client.get('/dashboard/')
        self.assertEqual(page.context['open_count'], 1)
        self.assertContains(page, '?status=payable')
        self.assertNotContains(page, url('record_payment'))
        self.assertNotContains(page, url('fee_invoice_create'))
        listing = self.client.get(url('fee_invoice_list'), {'status':'payable'})
        self.assertEqual(list(listing.context['invoices']), [unpaid])
        self.assertNotContains(listing, f'href="{url("record_payment")}"')
        self.assertNotContains(listing, f'href="{url("record_payment")}?')
        self.assertNotContains(listing, url('bulk_payment'))
        self.assertNotContains(listing, url('fee_invoice_create'))

    def test_superadmin_filters(self):
        admin = get_user_model().objects.create_superuser(username='operator', email='operator@example.org')
        self.client.force_login(admin)
        self.other_user.approval_status = 'p'
        self.other_user.save()
        response = self.client.get('/platform/accounts/', {'state': 'pending'})
        self.assertEqual(list(response.context['accounts_list']), [self.other_user])
        self.assertNotContains(self.client.get('/platform/'), self.admission_student.name)
