from datetime import date
from io import BytesIO

from django.test import TestCase
from django.utils import timezone
from django.urls import reverse
from pypdf import PdfReader

from django_school_management.financial_documents.models import IssuedFinancialDocument, PayrollEntry
from django_school_management.institute.models import InstituteProfile
from .models import SchoolExpense, SchoolPolicy, UserModulePermission, UserSchoolMembership
from .personnel_models import Payslip
from .test_personnel import url
from .tests import SchoolModulesFixtureMixin


class PayslipPDFTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.user)
        self.slip = Payslip.objects.create(
            user=self.other_user, institute=self.institute, employee_name='Salarié fictif',
            month=date(2025, 8, 1), base=100000, bonus=5000, deductions=21915,
        )
        self.detail = url('payslip', self.slip.pk)
        self.pdf = url('payslip_pdf', self.slip.pk)
        self.personal = url('my_payslips')

    def read_pdf(self, route):
        response = self.client.get(route)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('attachment' if 'download=1' in route else 'inline', response['Content-Disposition'])
        reader = PdfReader(BytesIO(response.content))
        self.assertEqual(len(reader.pages), 1)
        text = reader.pages[0].extract_text()
        self.assertIn('Salarié fictif', text)
        self.assertIn('83 085', text)
        return text

    def pay(self):
        self.client.post(self.detail, {'action': 'approve'})
        self.client.post(self.detail, {'action': 'pay', 'reference': 'VIR-42'})
        return IssuedFinancialDocument.objects.get()

    def test_legacy_shortfall_prevents_preview_and_payment(self):
        self.slip.deductions = 7300
        self.slip.save()
        self.assertContains(self.client.get(self.pdf), 'Régularisez', status_code=409)
        self.client.post(self.detail, {'action': 'approve'})
        self.slip.refresh_from_db()
        self.assertIsNone(self.slip.approved_at)
        self.slip.approved_at = timezone.now()
        self.slip.save()
        self.client.post(self.detail, {'action': 'pay', 'reference': 'VIR-42'})
        self.assertFalse(SchoolExpense.objects.exists())
        self.assertFalse(PayrollEntry.objects.exists())

    def test_draft_and_approved_preview_do_not_create_transactions(self):
        self.assertContains(self.client.get(self.detail), self.pdf)
        self.assertIn('BROUILLON', self.read_pdf(self.pdf))
        self.client.post(self.detail, {'action': 'approve'})
        self.assertIn('NON RÉGLÉ', self.read_pdf(self.pdf + '?download=1'))
        self.assertFalse(IssuedFinancialDocument.objects.exists())
        self.assertFalse(PayrollEntry.objects.exists())
        self.assertFalse(SchoolExpense.objects.exists())
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.pdf).status_code, 403)
        self.assertContains(self.client.get(self.personal), 'Aucun bulletin définitif')

    def test_official_original_then_duplicate_in_closed_period(self):
        doc = self.pay()
        self.assertFalse(doc.pdf_file)
        self.assertTrue(doc.verify_integrity())
        SchoolPolicy.objects.create(institute=self.institute, sector='prive', finance_mode='closed')
        text = self.read_pdf(self.pdf)
        self.assertIn('ORIGINAL', text)
        self.assertIn('VIR-42', text)
        self.client.force_login(self.other_user)
        self.assertContains(self.client.get(self.personal), doc.document_number)
        route = url('my_payslip_pdf', doc.pk)
        self.assertIn('DUPLICATA', self.read_pdf(route + '?download=1'))
        doc.refresh_from_db()
        self.assertEqual(doc.print_count, 2)
        self.assertEqual(SchoolExpense.objects.count(), 1)
        self.assertEqual(IssuedFinancialDocument.objects.count(), 1)

    def test_owner_school_and_cancellation(self):
        doc = self.pay()
        route = url('my_payslip_pdf', doc.pk)
        self.assertEqual(self.client.get(route).status_code, 404)
        other = InstituteProfile.objects.create(name='Autre école test', school_code='AUTRE', active=True)
        UserSchoolMembership.objects.create(user=self.user, institute=other, role='admin')
        session = self.client.session
        session['selected_school_id'] = other.pk
        session.save()
        self.assertEqual(self.client.get(self.pdf).status_code, 404)
        self.client.logout()
        self.client.force_login(self.other_user)
        doc.status = IssuedFinancialDocument.STATUS_CANCELLED
        doc.save(update_fields=['status'])
        self.assertEqual(self.client.get(route).status_code, 404)
        self.assertNotContains(self.client.get(self.personal), doc.document_number)
        self.client.logout()
        self.assertEqual(self.client.get(route).status_code, 302)

    def test_permissions_and_export(self):
        doc = self.pay()
        UserModulePermission.objects.create(user=self.user, allowed_modules=['comptabilite', 'payroll'], can_print=False)
        self.assertEqual(self.client.get(self.pdf).status_code, 403)
        self.assertNotContains(self.client.get(self.detail), self.pdf)
        self.client.force_login(self.other_user)
        UserModulePermission.objects.create(user=self.other_user, allowed_modules=['personnel'], can_export=False)
        route = url('my_payslip_pdf', doc.pk)
        self.assertEqual(self.client.get(route + '?download=1').status_code, 403)
        self.assertEqual(self.client.get(route).status_code, 200)

    def assert_paper(self, route, code, size, **params):
        response = self.client.get(route, dict(params, format=code))
        self.assertEqual(response.status_code, 200, route)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        if params.get('download'):
            self.assertIn('attachment', response['Content-Disposition'])
        pdf = PdfReader(BytesIO(response.content))
        self.assertEqual(len(pdf.pages), 1)
        box = pdf.pages[0].mediabox
        for length, expected in zip((box.width, box.height), size):
            self.assertAlmostEqual(float(length) * 25.4 / 72, expected, delta=0.5, msg=route)

    def test_paper_sizes_across_payroll_interfaces(self):
        formats = {'A4_PORTRAIT': (210, 297), 'A4_LANDSCAPE': (297, 210), 'A5_LANDSCAPE': (210, 148)}
        preview = reverse('financial_documents:preview_pdf')
        draft = PayrollEntry.objects.create(
            institute=self.institute, employee_name='Salarié test', base_salary=120000,
        )
        draft_pdf = reverse('financial_documents:payslip_pdf', args=[draft.pk])
        for code, size in formats.items():
            with self.subTest(preview=code):
                self.assert_paper(self.pdf, code, size)
                self.assert_paper(draft_pdf, code, size, download=1)
                self.assert_paper(preview, code, size, type='payslip')
                self.assert_paper(preview, code, size, type='payslip', blank=1)
        self.assertFalse(IssuedFinancialDocument.objects.exists())
        doc = self.pay()
        issued = reverse('financial_documents:issued_document_pdf', args=[doc.pk])
        entry = reverse('financial_documents:payslip_pdf', args=[doc.payroll_entry_id])
        bulk = reverse('financial_documents:bulk_payslips_pdf')
        for code, size in formats.items():
            with self.subTest(issued=code):
                self.assert_paper(self.pdf, code, size)
                self.assert_paper(issued, code, size)
                self.assert_paper(entry, code, size)
                self.assert_paper(bulk, code, size, year=2025, month=8)
        self.client.force_login(self.other_user)
        for code, size in formats.items():
            with self.subTest(personal=code):
                self.assert_paper(url('my_payslip_pdf', doc.pk), code, size, download=1)
        self.assertEqual(SchoolExpense.objects.count(), 1)
        self.assertEqual(IssuedFinancialDocument.objects.count(), 1)

    def test_format_selectors_respect_school_default(self):
        customizer = reverse('financial_documents:customizer') + '?type=payslip'
        self.assertEqual(self.client.post(customizer, {'paper_format': 'A5_LANDSCAPE'}).status_code, 302)
        self.assert_paper(self.pdf, '', (210, 148))
        self.pay()
        pages = [
            url('payroll') + '?month=2025-08', self.detail, reverse('financial_documents:hub'),
            reverse('financial_documents:payroll_list'), reverse('financial_documents:registry'),
            customizer, self.personal,
        ]
        for route in pages:
            with self.subTest(route=route):
                if route == self.personal:
                    self.client.force_login(self.other_user)
                response = self.client.get(route)
                self.assertContains(response, 'A4 portrait')
                self.assertContains(response, 'A4 paysage')
                self.assertContains(response, 'A5 paysage')
                self.assertContains(response, 'value="A5_LANDSCAPE" selected')

    def test_invalid_payslip_format_does_not_count_as_print(self):
        doc = self.pay()
        for route in (self.pdf, reverse('financial_documents:issued_document_pdf', args=[doc.pk])):
            self.assertEqual(self.client.get(route, {'format': 'THERMAL_80'}).status_code, 400)
        doc.refresh_from_db()
        self.assertEqual(doc.print_count, 0)

    def test_cancelled_salary_cannot_be_reissued_by_pdf_or_monthly_batch(self):
        doc = self.pay()
        doc.status = IssuedFinancialDocument.STATUS_CANCELLED
        doc.save(update_fields=['status'])
        entry = reverse('financial_documents:payslip_pdf', args=[doc.payroll_entry_id])
        self.assertEqual(self.client.get(entry).status_code, 404)
        bulk = reverse('financial_documents:bulk_payslips_pdf')
        self.assertEqual(self.client.get(bulk, {'month': 8, 'year': 2025}).status_code, 302)
        self.assertEqual(self.client.get(bulk, {'month': 13, 'year': 2025}).status_code, 400)
        self.assertEqual(IssuedFinancialDocument.objects.count(), 1)
        self.assertEqual(SchoolExpense.objects.count(), 1)
