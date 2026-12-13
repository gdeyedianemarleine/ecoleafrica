from io import BytesIO

from django.test import SimpleTestCase, TestCase
from pypdf import PdfReader

from django_school_management.school_modules.models import TuitionPayment
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin
from .models import DOC_TYPE_RECEIPT, FinancialDocumentTemplate
from .pdf_engine import render_receipt_pdf
from .services import build_receipt_snapshot


class ReceiptLayoutTests(SimpleTestCase):
    formats = ('A5_LANDSCAPE', 'A5_PORTRAIT', 'A4_PORTRAIT', 'A4_LANDSCAPE',
               'A6_PORTRAIT', 'THERMAL_80', 'THERMAL_58')
    sample = dict(document_number='OFF-001', student_name='Awa Koné', student_status='Affecté',
                  cashier_name='Agent confidentiel', payment_reference='REFERENCE-CAISSE-0123456789-ABC',
                  fee_lines=[dict(invoice='FACT-01', label='Inscription · FACT-01', due=35000, paid=25000,
                                  balance=10000)], amount_paid=25000, remaining_balance=10000)

    def test_supported_formats_preserve_full_references_and_respect_options(self):
        style = {'optional_fields': {'show_student_status': False, 'show_cashier_name': False}}
        for fmt in self.formats:
            with self.subTest(fmt=fmt):
                doc = PdfReader(BytesIO(render_receipt_pdf(self.sample, style, fmt)))
                self.assertEqual(len(doc.pages), 1)
                text = doc.pages[0].extract_text()
                for value in ('FACT-01', '25 000 F CFA', '10 000 F CFA', self.sample['payment_reference']):
                    self.assertIn(value, text)
                self.assertNotIn('Agent confidentiel', text)
                self.assertNotIn('Affecté', text)

    def test_blank_receipts_do_not_expose_preview_details(self):
        for fmt in self.formats:
            with self.subTest(fmt=fmt):
                doc = PdfReader(BytesIO(render_receipt_pdf(self.sample, {}, fmt, is_blank=True)))
                text = doc.pages[0].extract_text()
                self.assertIn('MODÈLE VIERGE', text)
                self.assertNotIn('Awa Koné', text)
                self.assertNotIn('OFF-001', doc.metadata.title)
                self.assertNotIn('25 000', text)

    def test_two_receipts_are_identified(self):
        doc = PdfReader(BytesIO(render_receipt_pdf(self.sample, {}, two_up_a5_on_a4=True)))
        text = doc.pages[0].extract_text()
        self.assertEqual(text.count('OFF-001'), 2)
        self.assertIn('ORIGINAL', text)
        self.assertIn('SOUCHE ÉCOLE / DUPLICATA', text)


class DirectReceiptHistoryTests(SchoolModulesFixtureMixin, TestCase):
    def test_later_payments_excluded_from_direct_receipt(self):
        self.create_base_fixtures()
        TuitionPayment.objects.create(student=self.student, amount=10000, payment_date=self.payment.payment_date,
                                      receipt_number='SECOND', payment_type=self.payment.payment_type)
        template = FinancialDocumentTemplate.get_or_create_default(self.institute, DOC_TYPE_RECEIPT, persist=False)
        data = build_receipt_snapshot(self.payment, self.institute, template, 'REC-1')
        self.assertEqual(sum(line['paid'] for line in data['fee_lines']), self.payment.amount)
