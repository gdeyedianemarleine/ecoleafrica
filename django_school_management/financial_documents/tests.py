from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import SchoolExpense

from .models import (
    DOC_TYPE_PAYSLIP,
    DOC_TYPE_RECEIPT,
    DocumentSequence,
    FinancialDocumentAuditLog,
    FinancialDocumentTemplate,
    IssuedFinancialDocument,
    PayrollEntry,
)
from .number_to_words import amount_to_fcfa_words, format_fcfa
from .pdf_engine import render_payslip_pdf, render_receipt_pdf
from .services import (
    build_sample_snapshot,
    render_issued_document_pdf,
    template_to_style_dict,
    validate_and_issue_payslip,
)

User = get_user_model()


class NumberToWordsTests(TestCase):
    def test_french_fcfa_conversion(self):
        self.assertEqual(
            amount_to_fcfa_words(75000),
            'Soixante-quinze mille francs CFA',
        )
        self.assertEqual(
            amount_to_fcfa_words(208250),
            'Deux cent huit mille deux cent cinquante francs CFA',
        )
        self.assertEqual(amount_to_fcfa_words(0), 'Zéro franc CFA')
        self.assertEqual(amount_to_fcfa_words(1000), 'Mille francs CFA')
        self.assertEqual(format_fcfa(250000, with_currency=True), '250 000 F CFA')


class FinancialDocumentsModuleTests(TestCase):
    def setUp(self):
        self.school_a = InstituteProfile.objects.create(
            name='Collège Horizon',
            school_code='CH01',
            active=True,
        )
        self.school_b = InstituteProfile.objects.create(
            name='Lycée Excellence',
            school_code='LE02',
            active=True,
        )
        self.admin = User.objects.create_superuser(
            username='admin_fin',
            email='admin@horizon.ci',
            password='Password123!',
        )
        self.admin.institute = self.school_a
        self.admin.save()

        self.client = Client()
        self.client.force_login(self.admin)
        session = self.client.session
        session['active_school_id'] = self.school_a.pk
        session.save()

    def test_sequence_uniqueness_and_school_isolation(self):
        n1 = DocumentSequence.next_document_number(self.school_a, DOC_TYPE_RECEIPT, 'REC', date(2026, 12, 11))
        n2 = DocumentSequence.next_document_number(self.school_a, DOC_TYPE_RECEIPT, 'REC', date(2026, 12, 11))
        nb = DocumentSequence.next_document_number(self.school_b, DOC_TYPE_RECEIPT, 'REC', date(2026, 12, 11))
        self.assertEqual(n1, 'REC-CH01-2026-000001')
        self.assertEqual(n2, 'REC-CH01-2026-000002')
        self.assertEqual(nb, 'REC-LE02-2026-000001')

    def test_sequence_accepts_string_ref_date(self):
        # Régression : une date POST brute ('2026-12-11') arrivait en str
        # dans next_document_number -> AttributeError sur .year.
        n = DocumentSequence.next_document_number(
            self.school_a, DOC_TYPE_RECEIPT, 'REC', '2026-12-11'
        )
        self.assertEqual(n, 'REC-CH01-2026-000001')
        n_payslip = DocumentSequence.next_document_number(
            self.school_a, DOC_TYPE_PAYSLIP, 'BP', '2026-12-11'
        )
        self.assertEqual(n_payslip, 'BP-CH01-2026-12-0001')

    def test_pdf_engine_all_receipt_and_payslip_formats(self):
        tpl_r = FinancialDocumentTemplate.get_or_create_default(self.school_a, DOC_TYPE_RECEIPT)
        style_r = template_to_style_dict(tpl_r)
        sample_r = build_sample_snapshot(DOC_TYPE_RECEIPT, self.school_a, tpl_r)

        for fmt in ('A5_LANDSCAPE', 'A5_PORTRAIT', 'A4_PORTRAIT', 'A6_PORTRAIT', 'THERMAL_80', 'THERMAL_58'):
            pdf_bytes = render_receipt_pdf(
                sample_r, style_r, paper_format=fmt,
                verify_url='https://ecoleproafrica.ci/verifier/demo/',
            )
            self.assertTrue(pdf_bytes.startswith(b'%PDF-'), f'Invalid PDF for {fmt}')

        two_up_pdf = render_receipt_pdf(sample_r, style_r, two_up_a5_on_a4=True)
        self.assertTrue(two_up_pdf.startswith(b'%PDF-'))

        tpl_p = FinancialDocumentTemplate.get_or_create_default(self.school_a, DOC_TYPE_PAYSLIP)
        style_p = template_to_style_dict(tpl_p)
        sample_p = build_sample_snapshot(DOC_TYPE_PAYSLIP, self.school_a, tpl_p)
        for fmt in ('A4_PORTRAIT', 'A4_LANDSCAPE', 'A5_LANDSCAPE'):
            pdf_bytes = render_payslip_pdf(
                sample_p, style_p, paper_format=fmt,
                verify_url='https://ecoleproafrica.ci/verifier/demo/',
            )
            self.assertTrue(pdf_bytes.startswith(b'%PDF-'), f'Invalid payslip PDF for {fmt}')

    def test_payroll_validation_locking_expense_integration_and_qr_confidentiality(self):
        entry = PayrollEntry.objects.create(
            institute=self.school_a,
            employee_name='KONÉ Awa',
            employee_matricule='EMP-00042',
            job_title='Enseignante',
            period_year=2026,
            period_month=11,
            payment_date=date(2026, 11, 30),
            base_salary=Decimal('220000'),
            primes=Decimal('20000'),
            indemnites=Decimal('10000'),
            cnps_employee=Decimal('15750'),
            its_tax=Decimal('15000'),
            cmu_employee=Decimal('1000'),
            salary_advance=Decimal('10000'),
            cnps_employer=Decimal('20500'),
            other_employer_charges=Decimal('1500'),
            created_by=self.admin,
        )
        self.assertEqual(entry.gross_salary, Decimal('250000'))
        self.assertEqual(entry.total_deductions, Decimal('41750'))
        self.assertEqual(entry.net_to_pay, Decimal('208250'))
        self.assertEqual(entry.total_employer_charges, Decimal('22000'))
        self.assertEqual(entry.employer_total_cost, Decimal('272000'))

        issued = validate_and_issue_payslip(
            entry, self.school_a, self.admin, record_expense=True
        )
        entry.refresh_from_db()
        self.assertTrue(entry.is_locked)
        self.assertIsNotNone(entry.linked_expense)
        self.assertEqual(SchoolExpense.objects.filter(pk=entry.linked_expense_id, category='salaire').count(), 1)

        # Modification après verrouillage interdite
        entry.base_salary = Decimal('300000')
        with self.assertRaises(ValidationError):
            entry.save()

        # Premier tirage = ORIGINAL, second = DUPLICATA
        self.assertFalse(issued.is_original_printed)
        pdf1 = render_issued_document_pdf(issued, mark_print=True)
        self.assertTrue(pdf1.startswith(b'%PDF-'))
        issued.refresh_from_db()
        self.assertTrue(issued.is_original_printed)
        self.assertEqual(issued.print_count, 1)

        pdf2 = render_issued_document_pdf(issued, mark_print=True)
        self.assertTrue(pdf2.startswith(b'%PDF-'))
        issued.refresh_from_db()
        self.assertEqual(issued.print_count, 2)
        self.assertTrue(
            FinancialDocumentAuditLog.objects.filter(document=issued, action='print_duplicate', is_duplicate=True).exists()
        )

        # Vérification QR publique : doit confirmer l'authenticité mais masquer le salaire au public anonyme
        anon = Client()
        resp = anon.get(reverse('financial_documents:verify_document', args=[issued.verification_token]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Document authentique et valide')
        self.assertContains(resp, 'Protection des données confidentielles')
        self.assertNotContains(resp, '208250')

    def test_views_and_customizer_live_preview(self):
        for name in ('hub', 'receipts_list', 'payroll_list', 'customizer', 'registry', 'audit_log'):
            resp = self.client.get(reverse(f'financial_documents:{name}'))
            self.assertEqual(resp.status_code, 200, f'View {name} failed')

        preview = self.client.get(reverse('financial_documents:preview_pdf') + '?type=receipt&format=A5_LANDSCAPE')
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview['Content-Type'], 'application/pdf')
        self.assertTrue(preview.content.startswith(b'%PDF-'))
