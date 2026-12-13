from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from django_school_management.institute.models import InstituteProfile
from .models import FeeInvoice, PaymentAllocation, UserModulePermission
from .test_workspace import url
from .tests import SchoolModulesFixtureMixin


class StudentStatementTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.path = url('student_statement', self.student.pk)
        self.today = timezone.localdate()

    def invoice(self, number, due_offset, status='issued', school=None):
        return FeeInvoice.objects.create(
            institute=school or self.institute, student=self.student,
            invoice_number=number, due_date=self.today + timedelta(days=due_offset),
            issue_date=self.today - timedelta(days=10), total_amount=12000,
            status=status, invoice_type='registration',
        )

    def receipt(self, number, allocations, status='completed'):
        PaymentAllocation.objects.create(
            student=self.student, payment_date=timezone.now(), receipt_number=number,
            idempotency_key=number, transaction_reference=number,
            transaction_status=status, payment_method='especes',
            amount=sum(amount for _, amount in allocations),
            allocations_json=[{'invoice_id': invoice.pk, 'amount': amount} for invoice, amount in allocations],
        )

    def test_allocations_refunds_and_historical_payments(self):
        past = self.invoice('FCT-A', -2, 'partially_paid')
        upcoming = self.invoice('FCT-B', 2, 'partially_paid')
        self.invoice('BROUILLON', 0, 'draft')
        self.invoice('ANNULEE', 0, 'cancelled')
        self.receipt('REC-001', [(past, 2000), (upcoming, 5000)])
        self.receipt('REC-002', [(past, 1000)], 'refunded')
        page = self.client.get(self.path)
        self.assertContains(page, 'window.print()')
        self.assertContains(page, 'REC-001', count=2)
        self.assertContains(page, 'REC-002')
        self.assertContains(page, self.payment.receipt_number)
        self.assertNotContains(page, 'BROUILLON')
        self.assertNotContains(page, 'ANNULEE')
        self.assertIn('no-store', page.headers['Cache-Control'])
        self.assertEqual(page.context['billed'], 24000)
        self.assertEqual(page.context['paid'], 7000)
        self.assertEqual(page.context['overdue'], 10000)
        self.assertEqual(page.context['balance'], 17000)
        self.assertEqual(page.context['direct_total'], 50000)

    def test_search_pupil_without_invoice_and_exclude_deleted_receipt(self):
        self.payment.is_deleted = True
        self.payment.save()
        listing = self.client.get(url('fee_invoice_list'), {'q': self.student.registration_number})
        self.assertContains(listing, self.path)
        page = self.client.get(self.path)
        self.assertNotContains(page, self.payment.receipt_number)
        self.assertEqual(page.context['direct_total'], 0)
        self.assertEqual(page.context['balance'], 0)

    def test_scope_and_print_permission(self):
        school = InstituteProfile.objects.create(name='École B', active=True, school_code='QA002')
        other_invoice = self.invoice('EXTERNE', 0, school=school)
        self.receipt('REC-EXTERNE', [(other_invoice, 1000)])
        page = self.client.get(self.path)
        self.assertNotContains(page, 'EXTERNE')
        UserModulePermission.objects.create(user=self.user, allowed_modules=['comptabilite'], can_print=False)
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.path).status_code, 403)
