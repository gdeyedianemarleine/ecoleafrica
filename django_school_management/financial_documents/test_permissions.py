"""Isolation des états financiers et des opérations de paie sur données fictives."""

from datetime import date

from django.test import TestCase
from django.urls import reverse

from django_school_management.school_modules.models import (
    SchoolExpense, SchoolPolicy, TuitionPayment, UserMenuPermission, UserModulePermission,
)
from django_school_management.school_modules.personnel_models import Payslip
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin
from .models import (
    DOC_TYPE_PAYSLIP, FinancialDocumentTemplate, IssuedFinancialDocument, PayrollEntry,
)


def documents(name, *args):
    return reverse('financial_documents:' + name, args=args)


class FinancialPermissionsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.slip = Payslip.objects.create(
            institute=self.institute, user=self.user, month=date(2025, 1, 1),
            employee_name='Agent test', base=100000, deductions=7300,
        )
        self.detail = reverse('school_modules:payslip', args=[self.slip.pk])
        self.entry = PayrollEntry.objects.create(
            institute=self.institute, employee_name='Agent fictif', base_salary=180000,
        )
        self.document = IssuedFinancialDocument.objects.create(
            institute=self.institute, doc_type=DOC_TYPE_PAYSLIP, document_number='BP-FICTIF',
            recipient_name='Destinataire fictif', amount_total=40000,
        )

    def close(self):
        SchoolPolicy.objects.update_or_create(
            institute=self.institute, defaults={'sector': 'prive', 'finance_mode': 'closed'},
        )

    def test_closed_period_blocks_accounting_writes_but_keeps_history(self):
        self.client.post(self.detail, {'action': 'approve'})
        self.close()
        for route, payload in [
            (documents('payroll_list'), dict(action='create_payroll', employee_name='Test', base_salary=120000)),
            (documents('payroll_validate', self.entry.pk), dict(record_expense='1')),
            (documents('cancel_document', self.document.pk), {}),
            (documents('customizer'), dict(doc_type=DOC_TYPE_PAYSLIP)),
            (self.detail, dict(action='pay', reference='REF')),
        ]:
            with self.subTest(route=route):
                self.assertEqual(self.client.post(route, payload).status_code, 403)
        self.assertContains(self.client.get(documents('registry')), 'BP-FICTIF')
        self.assertEqual(self.client.get(documents('payroll_list')).status_code, 200)
        self.assertEqual(self.client.get(self.detail).status_code, 200)
        self.entry.refresh_from_db()
        self.document.refresh_from_db()
        self.assertFalse(self.entry.is_locked)
        self.assertEqual(self.document.status, IssuedFinancialDocument.STATUS_ISSUED)
        self.assertEqual(PayrollEntry.objects.count(), 1)
        self.assertFalse(SchoolExpense.objects.exists())
        self.assertFalse(FinancialDocumentTemplate.objects.exists())

    def test_reprinting_during_closure_only_updates_audit(self):
        self.close()
        pdf = documents('issued_document_pdf', self.document.pk)
        self.assertTrue(self.client.get(pdf).content.startswith(b'%PDF-'))
        self.assertTrue(self.client.get(pdf).content.startswith(b'%PDF-'))
        self.document.refresh_from_db()
        self.assertEqual(self.document.print_count, 2)
        self.assertEqual(IssuedFinancialDocument.objects.count(), 1)
        self.assertFalse(FinancialDocumentTemplate.objects.exists())
        self.assertFalse(SchoolExpense.objects.exists())

    def test_closed_period_prevents_first_issue_from_pdf_links(self):
        self.close()
        self.entry.is_locked = True
        self.entry.save()
        payment = TuitionPayment.objects.create(
            receipt_number='PAY-FICTIF', student=self.student, payment_type='scolarite', amount=25000,
        )
        for route in (documents('payslip_pdf', self.entry.pk), documents('receipt_pdf_from_payment', payment.pk)):
            self.assertEqual(self.client.get(route).status_code, 403)
        self.assertEqual(IssuedFinancialDocument.objects.count(), 1)

    def test_receipt_access_never_grants_payroll(self):
        UserMenuPermission.objects.create(
            institute=self.institute, user=self.user, menu_item='payroll', granted=False,
        )
        self.assertNotContains(self.client.get(documents('registry')), 'BP-FICTIF')
        self.assertNotContains(self.client.get(documents('hub')), 'Destinataire fictif')
        self.assertEqual(self.client.get(documents('payroll_list')).status_code, 403)
        self.assertEqual(self.client.get(self.detail).status_code, 403)
        self.assertEqual(self.client.get(documents('issued_document_pdf', self.document.pk)).status_code, 404)
        self.assertEqual(self.client.post(documents('cancel_document', self.document.pk)).status_code, 404)
        self.assertNotContains(
            self.client.get(documents('verify_document', self.document.verification_token)), 'Destinataire fictif',
        )

    def test_individual_action_permissions(self):
        UserModulePermission.objects.create(
            user=self.user, allowed_modules=['comptabilite', 'payroll'],
            can_edit=True, can_delete=False, can_create=False, can_print=False, can_export=False,
        )
        self.assertEqual(self.client.post(self.detail, dict(action='discard')).status_code, 403)
        self.assertEqual(self.client.post(self.detail, dict(action='approve')).status_code, 302)
        self.assertEqual(self.client.post(self.detail, dict(action='pay', reference='REF')).status_code, 403)
        self.assertEqual(self.client.post(documents('cancel_document', self.document.pk)).status_code, 403)
        self.assertEqual(self.client.post(documents('payroll_validate', self.entry.pk)).status_code, 403)
        self.assertEqual(self.client.get(documents('payslip_pdf', self.entry.pk)).status_code, 403)
        self.assertFalse(SchoolExpense.objects.exists())
