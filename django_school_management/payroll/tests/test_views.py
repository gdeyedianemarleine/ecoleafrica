import io
import json
import zipfile
from datetime import date

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from pypdf import PdfReader

from django_school_management.institute.models import InstituteProfile
from django_school_management.payroll.models import (
    PaymentBatch, PayrollAudit, PayrollRight, PayrollRun, SalaryProfile, StaffDocument, StaffFile,
)
from django_school_management.payroll.services import setup
from django_school_management.payroll.urls import urlpatterns
from django_school_management.school_modules.models import SchoolPolicy, UserMenuPermission
from .base import MONTH, PayrollFixture, account


class ViewTest(PayrollFixture, TestCase):
    def go(self, user, name, *args, data=None, code=200, method='get', **query):
        self.client.force_login(user)
        url = reverse('payroll:' + name, args=args)
        response = self.client.post(url, data or {}) if method == 'post' else self.client.get(url, query)
        self.assertEqual(response.status_code, code, (user.username, name, getattr(response, 'url', '')))
        return response

    def post(self, who, name, *args, code=302, **data):
        return self.go(who, name, *args, data=data, code=code, method='post')

    def test_every_page_opens(self):
        admin = account('admin', 'admin', self.school)
        self.validate_scales()
        staff, run = self.person(user=self.cashier), None
        for name in ('home', 'staff_list', 'staff_new', 'approvals', 'grids', 'grid_new', 'rubrics', 'rubric_new', 'scales', 'scale_new',
                     'monthly', 'collective', 'imports', 'preferences', 'rights', 'monthly_run', 'payments', 'accounting', 'declarations', 'audit'):
            self.go(admin, name)
        run = self.issued()
        self.go(admin, 'staff_detail', staff.pk)
        self.go(admin, 'staff_edit', staff.pk)
        self.go(admin, 'run_detail', run.pk)
        self.go(admin, 'line_detail', run.lines.get().pk)
        self.go(admin, 'run_payments', run.pk)
        self.go(admin, 'home', annee=2026, mois=9, par='service')
        for view in ('journal', 'grand-livre', 'balance', 'etats'):
            self.assertContains(self.go(admin, 'accounting', vue=view, du='2026-01-01', au='2026-12-31'), '661')
            for fmt in ('xlsx', 'pdf'):
                self.go(admin, 'accounting', vue=view, du='2026-01-01', au='2026-12-31', export=fmt)
        for name in ('livre', 'journal', 'annuel', 'cnps', 'cmu', 'its', 'employeur'):
            for fmt in ('xlsx', 'pdf'):
                self.go(admin, 'state_export', name, fmt, mois='2026-09')
        for name in ('home_export', 'collective_export', 'import_template'):
            self.go(admin, name)

    def test_full_journey_through_the_screens(self):
        self.validate_scales()
        self.post(self.boss, 'staff_new', matricule='N1', last_name='KOFFI', function='secretaire', status='active', children=0,
                  tax_parts=1, cmu_covered=1, cnps_number='77', category='A', marital_status='single', hire_date='2025-01-01')
        staff = StaffFile.objects.get(matricule='N1')
        self.post(self.boss, 'contract_add', staff.pk, kind='cdi', start='2025-01-01', weekly_hours=40, monthly_hours=173)
        salary = dict(effective_from='2025-01-01', mode='fixed', base_salary=180000, frequency='monthly', currency='XOF',
                      payment_method='virement', bank_name='NSIA', bank_account='CI1234567', reason='Embauche',
                      **dict.fromkeys(('hourly_rate', 'daily_rate', 'course_rate', 'vacation_rate', 'replacement_rate',
                                       'supervision_rate', 'contractual_hours', 'contractual_days'), 0))
        self.post(self.accountant, 'salary_add', staff.pk, **salary)
        profile = SalaryProfile.objects.get()
        self.assertEqual((profile.status, profile.bank_account), ('draft', 'CI1234567'))
        self.assertNotContains(self.go(self.accountant, 'staff_detail', staff.pk), 'CI1234567')
        self.post(self.boss, 'approvals', item=[f'salaire:{profile.pk}'], decision='approve')
        self.post(self.accountant, 'run_start', mois='2026-09')
        run = PayrollRun.objects.get()
        self.assertTrue(self.go(self.accountant, 'run_step', run.pk, method='post').json()['finished'])
        self.post(self.accountant, 'run_action', run.pk, 'controler')
        self.go(self.accountant, 'run_action', run.pk, 'approuver', method='post', code=403)
        self.post(self.boss, 'run_action', run.pk, 'approuver')
        self.post(self.boss, 'run_action', run.pk, 'emettre')
        self.assertTrue(self.go(self.boss, 'run_step', run.pk, method='post').json()['finished'])
        line = run.lines.get()
        self.assertEqual(line.status, 'issued')
        for fmt in ('A4_ECO', 'A5_PORTRAIT', 'A5_LANDSCAPE', 'A4_LANDSCAPE'):
            PdfReader(io.BytesIO(self.go(self.boss, 'line_pdf', line.pk, format=fmt).content))
        self.assertEqual(len(PdfReader(io.BytesIO(self.go(self.boss, 'run_documents', run.pk, format='A4_ECO').content)).pages), 1)
        archive = zipfile.ZipFile(io.BytesIO(self.go(self.boss, 'run_documents', run.pk, type='zip').content))
        self.assertEqual(len(archive.namelist()), 1)
        self.post(self.cashier, 'payment_prepare', run.pk, method='virement')
        batch = PaymentBatch.objects.get()
        self.go(self.cashier, 'payment_export', batch.pk, code=302)
        self.go(self.cashier, 'payment_authorize', batch.pk, method='post', code=403)
        self.post(self.boss, 'payment_authorize', batch.pk)
        self.go(self.cashier, 'payment_export', batch.pk)
        self.go(self.cashier, 'payment_export', batch.pk, type='emargement')
        self.go(self.boss, 'payment_confirm', batch.pk, method='post', code=403)
        payment = batch.payments.get()
        self.post(self.cashier, 'payment_confirm', batch.pk, payment=[payment.pk], action='confirm', reference='V1', date='2026-09-30')
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'confirmed')
        self.post(self.boss, 'run_notify', run.pk, channel=['internal'])
        self.assertTrue(PayrollAudit.objects.filter(action='export d’ordre de paiement').exists())

    def test_roles(self):
        self.validate_scales()
        staff = self.person()
        run = self.issued()
        computer, dean = account('info', 'informaticien', self.school), account('etudes', 'directeur_etudes', self.school)
        owner, teacher = account('fondateur', 'fondateur', self.school), account('prof', 'teacher', self.school)
        for user in (computer, teacher):
            for name in ('home', 'staff_list', 'collective', 'monthly', 'monthly_run', 'payments', 'accounting', 'audit'):
                self.go(user, name, code=403)
            self.go(user, 'line_pdf', run.lines.get().pk, code=403)
        self.go(dean, 'monthly')
        self.assertNotContains(self.go(dean, 'monthly'), 'name="rate"')
        self.go(dean, 'collective', code=403)
        self.go(dean, 'staff_detail', staff.pk, code=403)
        page = self.go(owner, 'home', annee=2026)
        self.assertContains(page, 'Confidentiel')
        self.go(owner, 'collective', code=403)
        self.go(self.cashier, 'run_detail', run.pk, code=403)
        PayrollRight.objects.create(institute=self.school, user=computer, capability='staff')
        self.assertNotContains(self.go(computer, 'staff_detail', staff.pk), 'Salaire de base')
        UserMenuPermission.objects.create(user=self.accountant, menu_item='payroll', granted=False, institute=self.school)
        self.go(self.accountant, 'collective', code=403)

    def test_no_one_changes_their_own_rights(self):
        self.post(self.boss, 'rights', user=self.boss.pk, capability='compute', granted='on')
        self.assertFalse(PayrollRight.objects.exists())
        self.post(self.boss, 'rights', user=self.cashier.pk, capability='compute', granted='on')
        self.assertTrue(PayrollRight.objects.exists())

    def test_superuser_is_kept_out(self):
        root = account('racine', 'admin', self.school, is_superuser=True, is_staff=True)
        self.go(root, 'home', code=302)
        self.go(root, 'staff_list', code=302)
        self.validate_scales()
        self.person()
        line = self.issued().lines.get()
        for model, pk in (('payrollentry', line.entry_id), ('issuedfinancialdocument', line.entry.issued_documents.get().pk)):
            self.assertNotContains(self.client.get(reverse(f'admin:financial_documents_{model}_changelist')), str(int(line.net)))
            page = self.client.get(reverse(f'admin:financial_documents_{model}_change', args=[pk]), follow=True)
            self.assertNotContains(page, str(int(line.net)))

    def test_another_school_gets_not_found(self):
        other = InstituteProfile.objects.create(name='B', school_code='PAY009', active=True, onboarding_completed=True)
        boss = account('admin_b', 'admin', other)
        setup.initialize(other, boss)
        self.validate_scales()
        staff = self.person()
        run = self.issued()
        line = run.lines.get()
        document = StaffDocument.objects.create(institute=self.school, staff=staff, kind='other', filename='x', content_type='application/pdf', content=b'')
        for name, pk in (('staff_detail', staff.pk), ('staff_edit', staff.pk), ('run_detail', run.pk), ('line_detail', line.pk),
                         ('line_pdf', line.pk), ('run_documents', run.pk), ('run_payments', run.pk), ('document_open', document.pk)):
            self.go(boss, name, pk, code=404)
        for name, args in (('run_step', [run.pk]), ('run_action', [run.pk, 'controler']), ('payment_prepare', [run.pk]),
                           ('salary_add', [staff.pk]), ('contract_add', [staff.pk]), ('line_correct', [line.pk]), ('run_notify', [run.pk])):
            data = {'method': 'especes'} if name == 'payment_prepare' else {}
            self.go(boss, name, *args, method='post', data=data, code=404)

    def test_anonymous_is_sent_to_login(self):
        for pattern in urlpatterns:
            args = [{'pk': 1, 'action': 'controler', 'name': 'livre', 'fmt': 'pdf'}[k] for k in pattern.pattern.converters]
            response = self.client.get(reverse('payroll:' + pattern.name, args=args))
            self.assertEqual(response.status_code, 302, pattern.name)

    def test_closed_year_is_read_only(self):
        SchoolPolicy.objects.update_or_create(institute=self.school, defaults={'finance_mode': 'closed'})
        self.person()
        self.go(self.accountant, 'collective')
        self.go(self.accountant, 'run_start', method='post', data={'mois': '2026-09'}, code=403)

    def test_spreadsheet_api(self):
        self.person()
        self.client.force_login(self.accountant)
        url = reverse('payroll:collective_save')
        body = {'rows': [{'matricule': 'M0001', 'base_salary': '210000'}], 'effective_from': '2026-10-01', 'reason': 'R', 'commit': False}

        def send(**extra):
            return self.client.post(url, json.dumps({**body, **extra}), content_type='application/json')
        self.assertEqual(send().json()['errors'], 0)
        self.assertEqual(send(commit=True).json()['changes'], 1)
        for wrong in ({'rows': 'x'}, {'rows': [1]}, {'effective_from': 'x'}, {'reason': ''}, {'effective_from': '2026-10-05'}):
            self.assertEqual(send(**wrong).status_code, 400)

    def test_documents_are_checked_encrypted_and_served(self):
        staff = self.person()
        self.post(self.boss, 'document_add', staff.pk, kind='family', file=SimpleUploadedFile('a.pdf', b'<script>'))
        self.assertFalse(StaffDocument.objects.exists())
        self.post(self.boss, 'document_add', staff.pk, kind='family', file=SimpleUploadedFile('a.pdf', b'%PDF-1.4 secret'))
        document = StaffDocument.objects.get()
        self.assertNotIn(b'secret', bytes(document.content))
        self.assertEqual(self.go(self.boss, 'document_open', document.pk).content, b'%PDF-1.4 secret')
        self.go(self.accountant, 'document_open', document.pk, code=403)

    def test_employee_sees_only_own_final_payslip(self):
        self.validate_scales()
        worker, colleague = account('agent', 'secretaire', self.school), account('collegue', 'secretaire', self.school)
        self.person(user=worker)
        run = self.approved()
        self.client.force_login(worker)
        mine = reverse('school_modules:my_payslips')
        self.assertNotContains(self.client.get(mine), '2026-09')
        from django_school_management.payroll.services import runs
        self.drain(runs.begin_issue(run, self.boss), True)
        document = run.lines.get().entry.issued_documents.get()
        url = reverse('school_modules:my_payslip_pdf', args=[document.pk])
        from django_school_management.payroll.models import PayslipNotice
        from django_school_management.payroll.services import notices
        notices.queue(run, ['internal'])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertTrue(PayslipNotice.objects.get().read_at)
        self.client.force_login(colleague)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_wrong_month_is_not_a_crash(self):
        for value in ('x', '2026-13', '0001-01', '2026'):
            self.go(self.accountant, 'collective', mois=value, code=404)

    def test_salary_expense_cannot_be_changed_from_the_general_ledger(self):
        from django_school_management.payroll.services import payments
        from django_school_management.school_modules.models import SchoolExpense
        self.validate_scales()
        self.person()
        run = self.issued()
        batch = payments.authorize(payments.prepare(run, 'especes', self.accountant), self.boss)
        payments.confirm(batch.payments.get(), self.cashier, 'R', date(2026, 9, 30))
        expense = SchoolExpense.objects.get()
        self.client.force_login(self.accountant)
        from django.db.models import ProtectedError
        self.assertRaises(ProtectedError, expense.delete)
        self.assertEqual(MONTH, run.period)
