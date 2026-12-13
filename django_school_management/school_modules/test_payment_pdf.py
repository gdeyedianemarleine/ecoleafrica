from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from django_school_management.financial_documents.models import (
    FinancialDocumentAuditLog, IssuedFinancialDocument,
)
from django_school_management.institute.models import InstituteProfile
from .models import FeeInvoice, PaymentAllocation, SchoolPolicy, UserModulePermission
from .tests import SchoolModulesFixtureMixin
from .test_workspace import url


class StudentReceiptTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.invoice = FeeInvoice.objects.create(
            student=self.student, institute=self.institute, invoice_number='FACTURE-QA',
            invoice_type='registration', total_amount=25000, status='issued',
            issue_date=timezone.localdate(), due_date=timezone.localdate(),
        )
        self.first = self.pay(15000, 'VERSEMENT-A')
        self.pdf = url('payment_receipt_pdf', self.first.pk)
        self.legacy = reverse('financial_documents:receipt_pdf_from_payment', args=[self.payment.pk])

    def pay(self, amount, reference):
        response = self.client.post(url('record_payment'), {
            'reference': reference, 'method': 'mobile_money', 'form-TOTAL_FORMS': 1,
            'form-INITIAL_FORMS': 0, 'form-0-invoice': self.invoice.pk, 'form-0-amount': amount,
        })
        self.assertEqual(response.status_code, 302)
        return PaymentAllocation.objects.get(transaction_reference=reference)

    def text(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('no-store', response['Cache-Control'])
        return PdfReader(BytesIO(response.content)).pages[0].extract_text()

    def test_receipt_amounts_are_historical_and_download_is_a_duplicate(self):
        second = self.pay(10000, 'VERSEMENT-B')
        page = self.client.get(url('payment_audit_trail', self.first.pk))
        self.assertContains(page, self.pdf)
        self.assertContains(self.client.get(url('fee_invoice_list')), self.pdf)
        register = reverse('financial_documents:receipts_list')
        self.assertContains(self.client.get(register, {'q': 'VERSEMENT-A'}), self.pdf)
        self.assertContains(self.client.get(url('student_statement', self.student.pk)), self.pdf)
        response = self.client.get(self.pdf)
        content = self.text(response)
        self.assertIn('ORIGINAL', content)
        self.assertIn('FACTURE-QA', content)
        self.assertIn(self.first.receipt_number, content)
        self.assertIn('Koné Awa', content)
        self.assertIn('inline', response['Content-Disposition'])
        doc = IssuedFinancialDocument.objects.get(payment_allocation=self.first)
        self.assertEqual(doc.snapshot_data['remaining_balance'], 10000)
        self.assertEqual(doc.snapshot_data['amount_paid'], 15000)
        self.assertTrue(doc.verify_integrity())
        download = self.client.get(self.pdf, {'download': '1'})
        self.assertIn('DUPLICATA', self.text(download))
        self.assertIn('attachment', download['Content-Disposition'])
        self.assertEqual(IssuedFinancialDocument.objects.count(), 1)
        self.assertTrue(FinancialDocumentAuditLog.objects.filter(document=doc, action='print_duplicate').exists())
        self.text(self.client.get(url('payment_receipt_pdf', second.pk)))
        snapshot = IssuedFinancialDocument.objects.get(payment_allocation=second).snapshot_data
        self.assertEqual(snapshot['remaining_balance'], 0)
        self.assertEqual(snapshot['total_due'], 10000)

    def test_refund_revokes_pdf_and_qr(self):
        self.text(self.client.get(self.pdf))
        doc = IssuedFinancialDocument.objects.get()
        verify = reverse('financial_documents:verify_document', args=[doc.verification_token])
        self.client.post(url('payment_refund_create', self.first.pk), {
            'amount': 15000, 'reason': 'student_error',
        })
        self.assertEqual(self.client.get(self.pdf).status_code, 404)
        doc.refresh_from_db()
        self.assertEqual(doc.status, 'cancelled')
        self.client.logout()
        page = self.client.get(verify)
        self.assertFalse(page.context['is_authentic'])
        self.assertNotContains(page, self.student.admission_student.name)

    def test_deleted_direct_payment_and_out_of_scope_legacy_tariff(self):
        self.fee_config.statut = 'Non Affecté'
        self.fee_config.department = None
        self.fee_config.save()
        self.assertIn('ORIGINAL', self.text(self.client.get(self.legacy)))
        doc = IssuedFinancialDocument.objects.get(tuition_payment=self.payment)
        self.assertEqual(doc.snapshot_data['remaining_balance'], 0)
        self.client.post(url('comptabilite_hub'), {'action': 'soft_delete_payment', 'payment_id': self.payment.pk})
        self.assertEqual(self.client.get(self.legacy).status_code, 404)
        doc.refresh_from_db()
        self.assertEqual(doc.status, 'cancelled')

    def test_wrong_school_or_inconsistent_allocation_never_issues(self):
        self.first.amount = 18000
        self.first.save()
        self.assertEqual(self.client.get(self.pdf).status_code, 404)
        self.first.amount = 15000
        self.first.save()
        self.invoice.institute = InstituteProfile.objects.create(name='Autre école', school_code='XYZ')
        self.invoice.save()
        self.assertEqual(self.client.get(self.pdf).status_code, 404)
        self.assertFalse(IssuedFinancialDocument.objects.exists())

    def test_permissions_and_closing(self):
        rights = UserModulePermission.objects.create(
            user=self.user, allowed_modules=['comptabilite'], can_print=False, can_export=False,
        )
        self.assertEqual(self.client.get(self.pdf).status_code, 403)
        rights.can_print = True
        rights.save()
        self.assertEqual(self.client.get(self.pdf, {'download': '1'}).status_code, 403)
        SchoolPolicy.objects.update_or_create(institute=self.institute, defaults={'finance_mode': 'closed'})
        self.assertEqual(self.client.get(self.pdf).status_code, 403)
        self.assertFalse(IssuedFinancialDocument.objects.exists())
