from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from django_school_management.institute.models import InstituteProfile
from .models import FeeInstallment, FeeInvoice, PaymentAllocation, UserModulePermission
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

    def test_overdue_installment_before_invoice_deadline(self):
        invoice = self.invoice('ECHELONNEE', 30, 'partially_paid')
        for number, offset in enumerate((-2, 30), 1):
            FeeInstallment.objects.create(
                invoice=invoice, installment_number=number, amount=6000,
                due_date=self.today + timedelta(days=offset),
            )
        self.receipt('PARTIEL', [(invoice, 2000)])
        for number in range(6):
            self.invoice(f'AVENIR-{number}', number)
        self.assertEqual(self.client.get(self.path).context['overdue'], 4000)
        listing = self.client.get(url('fee_invoice_list'), {'status': 'overdue'})
        self.assertEqual(list(listing.context['invoices']), [invoice])
        dashboard = self.client.get('/dashboard/')
        self.assertEqual(dashboard.context['overdue'], 1)
        self.assertEqual(dashboard.context['next_invoices'][0].first_amount, 4000)
        report = self.client.get(url('finance_reports'), {'report_type': 'aging'})
        self.assertEqual(report.context['outstanding'], 4000)
        self.receipt('SOLDE-TRANCHE', [(invoice, 4000)])
        self.assertEqual(self.client.get(self.path).context['overdue'], 0)
        self.assertEqual(self.client.get('/dashboard/').context['overdue'], 0)

    def test_validate_full_receipts_even_when_split_across_pages(self):
        first = self.invoice('FIRST', 1)
        for number in range(40):
            self.invoice(f'INTER-{number}', 2)
        last = self.invoice('LAST', 3)
        self.receipt('OK', [(first, 500), (last, 2000)])
        self.receipt('ERR', [(first, 900), (last, 1200)])
        PaymentAllocation.objects.filter(receipt_number='ERR').update(amount=1200)
        self.receipt('BROKEN', [(first, 300)])
        PaymentAllocation.objects.filter(receipt_number='BROKEN').update(allocations_json=[None])
        page = self.client.get(url('fee_invoice_list'))
        self.assertContains(page, 'Solde à rapprocher')
        self.assertEqual(page.context['invoices'][0].paid_amount, 2000)
        self.assertEqual(first.paid_amount, 500)
        statement = self.client.get(self.path)
        self.assertEqual(statement.context['paid'], 2500)
        self.assertEqual(statement.context['reconciliation'], 2)
        self.assertContains(statement, 'Solde provisoire')
        self.assertNotContains(statement, 'BROKEN')

    def test_payment_journal_filters_pagination_and_access(self):
        from .models import TuitionPayment
        invoice = self.invoice('F-JOURNAL', 1)
        for i in range(26):
            self.receipt(f'JR-{i}', [(invoice, 100)])
        self.receipt('REMBOURSE', [(invoice, 100)], 'refunded')
        path = url('payment_history')
        page = self.client.get(path, {'q': 'awa kone', 'statut': 'completed', 'mode': 'especes'})
        self.assertEqual(page.context['page_obj'].paginator.count, 26)
        self.assertContains(page, 'statut=completed')
        self.assertNotContains(page, 'REMBOURSE')
        self.assertContains(self.client.get(path, {'q': 'REMBOURSE'}), 'Remboursé')
        self.assertNotContains(self.client.get(path, {'mode': 'carte'}), 'JR-')
        self.assertEqual(self.client.get(path, {'student': 'abc'}).status_code, 404)
        direct = TuitionPayment.objects.create(receipt_number='DIRECT-1', student=self.student, amount=500)
        self.assertContains(self.client.get(path, {'source': 'direct'}), 'DIRECT-1')
        direct.is_deleted = True
        direct.save()
        self.assertNotContains(self.client.get(path, {'source': 'direct'}), 'DIRECT-1')
        rights = UserModulePermission.objects.create(user=self.user, allowed_modules=['comptabilite'],
                                                     can_create=False, can_print=False)
        readonly = self.client.get(path)
        self.assertNotContains(readonly, 'Reçu PDF')
        self.assertNotContains(readonly, f'href="{url("record_payment")}"')
        self.assertNotContains(readonly, f'href="{url("record_payment")}?')
        rights.allowed_modules = ['notes']
        rights.save()
        self.assertEqual(self.client.get(path).status_code, 403)

    def test_invoice_class_filter_and_accent_search(self):
        from django_school_management.academics.models import Department
        other = InstituteProfile.objects.create(name='Autre école')
        foreign = Department.objects.create(name='6ème Z', short_name='6Z', code=809, institute=other)
        self.invoice('REF-CLASSE', 1)
        path = url('fee_invoice_list')
        page = self.client.get(path, {'q': 'awa kone', 'classe': self.department.pk})
        self.assertContains(page, 'REF-CLASSE')
        self.assertContains(page, f"{url('payment_history')}?student={self.student.pk}")
        self.assertEqual(self.client.get(path, {'classe': foreign.pk}).status_code, 404)
