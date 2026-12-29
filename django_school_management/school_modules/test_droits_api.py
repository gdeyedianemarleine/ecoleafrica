"""L'API et les anciennes pages suivent les droits des écrans, rôle par rôle."""
import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from django_school_management.students.models import Enrollment, Student

from .models import (
    CashMovement, CashRegisterSession, FeeConfig, FeeInvoice, FeeReduction, InKindFee, LoginAuditLog, PageVisit,
    PromotionRuleConfig, SchoolExpense, SchoolInvitation, TuitionPayment, UserSchoolMembership,
)
from .personnel_models import Payslip
from .test_modules_ecole import SchoolCase

User = get_user_model()
API = '/api/v1/'


class RightsCase(SchoolCase):
    def call(self, method, path, data=None, expected=None):
        answer = getattr(self.client, method)(API + path, *([json.dumps(data or {}), 'application/json'] if method != 'get' else []))
        if expected:
            self.assertEqual(answer.status_code, expected, answer.content[:300])
        return answer

    def be(self, role):
        user = User.objects.filter(username='r_' + role).first() or self.agent('r_' + role, role)
        self.client.force_login(user)
        return user


class MoneyApiTests(RightsCase):
    def salaries(self):
        day = timezone.localdate().replace(day=1)
        return [SchoolExpense.objects.create(institute=self.institute, category='salaire', label=f'Salaire {name}',
                                             beneficiary=name, amount=amount, expense_date=day)
                for name, amount in (('Yao', 210111), ('Aya', 150222))]

    def test_individual_salary_needs_the_payroll_right(self):
        first, _ = self.salaries()
        self.be('caissiere')
        rows = self.call('get', 'modules/expenses/', expected=200).json()['results']
        self.assertEqual([(row['id'], float(row['amount']), row['beneficiary']) for row in rows], [(None, 360333, '')])
        text = self.call('get', 'modules/expenses/?category=salaire&ordering=amount').content.decode()
        for secret in ('Yao', '210111', '150222'):
            self.assertNotIn(secret, text)
        self.call('get', f'modules/expenses/{first.pk}/', expected=404)
        self.be('comptable')
        self.assertContains(self.call('get', f'modules/expenses/{first.pk}/'), '210111')

    def test_a_salary_is_never_entered_as_an_expense(self):
        first, _ = self.salaries()
        for role in ('caissiere', 'comptable', 'admin'):
            self.be(role)
            self.call('post', 'modules/expenses/', {'label': 'Prime', 'amount': 900, 'category': 'salaire'}, 400)
        self.call('patch', f'modules/expenses/{first.pk}/', {'amount': 1}, 403)
        self.assertEqual(SchoolExpense.objects.filter(category='salaire').count(), 2)

    def test_only_the_direction_rewrites_an_expense(self):
        expense = SchoolExpense.objects.create(institute=self.institute, label='Craie', amount=500)
        path = f'modules/expenses/{expense.pk}/'
        for role in ('caissiere', 'comptable', 'econome'):
            self.be(role)
            self.call('patch', path, {'amount': 1}, 403)
        self.be('director')
        self.call('patch', path, {'category': 'salaire'}, 400)
        self.call('patch', path, {'amount': 600}, 200)
        till = CashRegisterSession.objects.create(institute=self.institute, opened_by=self.user, session_date=timezone.localdate())
        CashMovement.objects.create(session=till, movement_type='outflow', amount=600, related_expense=expense, recorded_by=self.user)
        self.call('patch', path, {'amount': 1}, 403)

    def test_the_cashier_does_not_undo_a_payment(self):
        payment = TuitionPayment.objects.create(student=self.student, amount=5000, receipt_number='REC-X', payment_type='autres')
        self.be('caissiere')
        self.call('delete', f'modules/tuition-payments/{payment.pk}/', expected=403)
        self.call('post', f'modules/tuition-payments/{payment.pk}/soft_delete/', expected=403)
        payment.refresh_from_db()
        self.assertFalse(payment.is_deleted)
        self.be('comptable')
        self.call('delete', f'modules/tuition-payments/{payment.pk}/', expected=204)

    def test_a_direct_payment_does_not_bypass_an_open_invoice(self):
        invoice = FeeInvoice.objects.create(
            institute=self.institute, student=self.student, invoice_number='F-1', invoice_type='tuition', total_amount=9000,
            status='issued', issue_date=timezone.localdate(), due_date=timezone.localdate() + timedelta(days=9), created_by=self.user)
        data = {'student': self.student.pk, 'amount': 1000, 'payment_type': 'autres', 'jeton': 'x'}
        for role in ('caissiere', 'admin'):
            self.be(role)
            self.assertIn('facture', self.call('post', 'modules/tuition-payments/', data, 400).content.decode())
        self.assertFalse(TuitionPayment.objects.exclude(receipt_number='REC-X').filter(student=self.student, amount=1000).exists())
        invoice.status = 'cancelled'
        invoice.save()
        self.call('post', 'modules/tuition-payments/', data, 201)
        self.call('post', 'modules/tuition-payments/', data, 200)

    def test_the_cashier_grants_no_reduction(self):
        FeeConfig.objects.create(department=self.department, cycle='Premier Cycle', statut='Affecté', droit_inscription=3000)
        data = {'student': self.student.pk, 'amount': 500, 'reduction_type': 'inscription'}
        self.be('caissiere')
        self.call('post', 'modules/fee-reductions/', data, 403)
        self.be('comptable')
        reduction = self.call('post', 'modules/fee-reductions/', data, 201).json()['id']
        self.be('caissiere')
        self.call('get', 'modules/fee-reductions/', expected=200)
        self.call('post', f'modules/fee-reductions/{reduction}/cancel/', expected=403)
        self.call('delete', f'modules/fee-reductions/{reduction}/', expected=403)
        self.assertTrue(FeeReduction.objects.get(pk=reduction).is_active)

    def test_the_cashier_does_not_correct_a_supply(self):
        row = InKindFee.objects.create(student=self.student, item_name='Rame')
        self.be('caissiere')
        self.call('patch', f'modules/in-kind-fees/{row.pk}/', {'item_name': 'Balai'}, 403)
        self.call('delete', f'modules/in-kind-fees/{row.pk}/', expected=403)
        self.call('post', 'modules/in-kind-fees/', {'student': self.student.pk, 'item_name': 'Balai'}, 201)

    def test_no_salary_in_the_other_finance_answers(self):
        self.salaries()
        self.be('caissiere')
        for path in ('modules/accounting/', 'payments/receipts/', 'payments/invoices/', 'payments/balances/',
                     'modules/online-payments/', 'modules/tuition-payments/'):
            text = self.call('get', path, expected=200).content.decode()
            for secret in ('Yao', '210111', '150222', '360333'):
                self.assertNotIn(secret, text, path)


class SchoolApiTests(RightsCase):
    def test_login_history_stays_in_the_school(self):
        LoginAuditLog.objects.all().delete()
        shared, visitor = self.agent('partage', 'teacher'), self.agent('visiteur', 'teacher', school=self.other)
        root = User.objects.create_superuser('racine', 'racine@x.test', 'x')
        User.objects.filter(pk=root.pk).update(institute=self.institute)
        UserSchoolMembership.objects.create(user=shared, institute=self.other, role='teacher')
        today = timezone.localdate()
        LoginAuditLog.objects.create(user=root, ip_address='10.0.0.1')
        LoginAuditLog.objects.create(user=self.agent('ici', 'teacher'), ip_address='10.0.0.2')
        LoginAuditLog.objects.create(user=shared, ip_address='10.0.0.3')
        LoginAuditLog.objects.create(user=shared, ip_address='10.0.0.3', page_visited=f'SWITCH_ECOLE:{self.other.pk}:Autre école')
        LoginAuditLog.objects.create(user=visitor, ip_address='10.0.0.4')
        # « partage » n'a travaillé que dans l'autre école ; « visiteur » est venu dans celle-ci.
        PageVisit.objects.create(user=shared, institute=self.other, route='notes_hub', day=today, last_at=timezone.now())
        PageVisit.objects.create(user=visitor, institute=self.institute, route='notes_hub', day=today, last_at=timezone.now())
        answer = self.call('get', 'modules/login-history/', expected=200)
        screen = self.client.get(reverse('school_modules:login_history'))
        for ip, shown in (('10.0.0.1', False), ('10.0.0.2', True), ('10.0.0.3', False), ('10.0.0.4', True)):
            self.assertEqual(ip in answer.content.decode(), shown, ip)
            self.assertEqual(ip in {log.ip_address for log in screen.context['logs']}, shown, ip)
        self.assertNotContains(answer, 'Autre école')
        self.assertEqual(set(answer.json()['results'][0]), {'id', 'user', 'username', 'created', 'ip_address', 'user_agent'})

    def test_promotion_rules_follow_the_screen(self):
        rule = PromotionRuleConfig.for_institute(self.institute)
        path = f'modules/promotion-rules/{rule.pk}/'
        self.be('secretaire')
        self.call('patch', path, {'max_repeats_per_level': 2}, 403)
        self.be('director')
        self.call('get', path, expected=200)
        self.call('patch', path, {'max_repeats_per_level': 2}, 200)

    def test_student_list_file_and_removal(self):
        remove = {'action': 'delete', 'student_ids': [self.student.pk]}
        for role in ('teacher', 'secretaire', 'academic_officer'):
            self.be(role)
            self.call('get', 'students/export/', expected=403)
        for role in ('teacher', 'secretaire', 'directeur_etudes'):
            self.be(role)
            self.call('post', 'students/bulk_action/', remove, 403)
            self.assertEqual(self.client.post(reverse('students:delete_student', args=[self.student.pk])).status_code, 403)
        self.assertFalse(Student.objects.get(pk=self.student.pk).is_dropped)
        self.be('director')
        self.call('get', 'students/export/', expected=200)
        self.call('post', 'students/bulk_action/', remove, 200)

    def test_closed_accounts_read_nothing(self):
        for name, change in (('inactif', {'is_active': False}), ('attente', {'approval_status': 'p'}),
                             ('refuse', {'approval_status': 'd'})):
            user = self.agent(name, 'director')
            self.client.force_login(user)
            self.call('get', 'students/', expected=200)
            User.objects.filter(pk=user.pk).update(**change)
            for path in ('students/', 'modules/expenses/', 'modules/login-history/', 'teachers/'):
                self.assertIn(self.call('get', path).status_code, (401, 403), (name, path))


class ScreenRightsTests(RightsCase):
    def test_applications_open_to_everyone_who_enrols(self):
        page = reverse('students:all_applicants')
        for role in ('director', 'fondateur', 'secretaire', 'directeur_etudes', 'academic_officer'):
            self.be(role)
            self.assertEqual(self.client.get(page).status_code, 200, role)
            self.assertContains(self.client.get(reverse('school_modules:inscription_hub')), f'href="{page}"', msg_prefix=role)
        for role in ('teacher', 'caissiere', 'informaticien', 'educateur'):
            self.be(role)
            self.assertEqual(self.client.get(page).status_code, 403, role)

    def test_opening_an_address_creates_no_file(self):
        self.be('secretaire')
        path = reverse('students:enrollment_create')
        self.assertRedirects(self.client.get(path), reverse('students:enrollment_list'))
        self.assertFalse(Enrollment.objects.exists())
        self.client.post(path)
        self.assertEqual(Enrollment.objects.count(), 1)

    def test_an_account_with_a_payslip_is_kept(self):
        agent = self.agent('paye', 'teacher')
        Payslip.objects.create(institute=self.institute, user=agent, base=1, month=timezone.localdate().replace(day=1),
                               prepared_by=self.user)
        page = self.client.post(reverse('school_modules:user_access'), {'action': 'delete_user', 'user_id': agent.pk}, follow=True)
        self.assertContains(page, 'Désactivez-le')
        self.assertTrue(User.objects.filter(pk=agent.pk).exists())

    def test_school_code_form_without_code(self):
        self.client.logout()
        self.assertEqual(self.client.post(reverse('account:verify_school_code_api'), {'autre': 1}).status_code, 400)

    def test_the_operator_opens_no_school_data(self):
        self.client.force_login(User.objects.create_superuser('racine', 'racine@x.test', 'x'))
        index = reverse('admin:index')
        page = self.client.get(index).content.decode()
        for path in ('students/student/', 'result/result/', 'financial_documents/payrollentry/', 'school_modules/schoolexpense/',
                     'school_modules/tuitionpayment/', 'school_modules/smsmessage/', 'school_modules/studentconductabsence/'):
            self.assertNotIn(path, page)
            self.assertEqual(self.client.get(index + path).status_code, 404, path)
        for path in ('accounts/user/', 'institute/instituteprofile/', 'school_modules/userschoolmembership/'):
            self.assertEqual(self.client.get(index + path).status_code, 200, path)

    def test_no_upload_outside_a_form(self):
        self.be('admin')
        self.assertEqual(self.client.post('/upload/upload/').status_code, 410)
        self.assertEqual(self.client.get(reverse('ckeditor_browse')).status_code, 302)

    def test_invitations_are_reached_from_the_accounts_page_and_show_their_link(self):
        users, page = reverse('school_modules:user_access'), reverse('school_modules:manage_school_invitations')
        self.be('director')
        self.assertContains(self.client.get(users), f'href="{page}"')
        self.client.post(page, {'action': 'create_invitation', 'email': 'invite@example.test', 'role': 'teacher'})
        invitation = SchoolInvitation.objects.get(institute=self.institute)
        link = reverse('account:accept_invitation', args=[invitation.token])
        self.assertContains(self.client.get(page), f'http://testserver{link}')
        self.be('fondateur')
        self.assertNotContains(self.client.get(users), f'href="{page}"')
        self.assertEqual(self.client.get(page).status_code, 403)
