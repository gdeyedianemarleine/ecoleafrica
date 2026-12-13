from datetime import date
from io import BytesIO

from django.test import TestCase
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
            month=date(2025, 8, 1), base=100000, bonus=5000, deductions=17300,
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
        self.assertIn('87 700', text)
        return text

    def pay(self):
        self.client.post(self.detail, {'action': 'approve'})
        self.client.post(self.detail, {'action': 'pay', 'reference': 'VIR-42'})
        return IssuedFinancialDocument.objects.get()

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
