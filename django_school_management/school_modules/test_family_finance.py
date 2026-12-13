from .family_test_utils import force_parent
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.financial_documents.models import IssuedFinancialDocument
from django_school_management.financial_documents.services import issue_receipt_document
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import AdmissionStudent, Student
from .family_finance import finance_context, receipt_response
from .models import (
    FamilyLink, FeeInstallment, FeeInvoice, PaymentAllocation, TuitionPayment, UserModulePermission,
)
from .tests import SchoolModulesFixtureMixin
from .workspace import Workspace


class FamilyFinanceTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.parent = self.other_user
        self.parent.institute = self.institute
        self.parent.requested_role = 'parent'
        self.parent.save()
        self.request = RequestFactory().get('/')
        self.request.user = self.parent
        self.request.session = {}
        self.space = Workspace(self.request)
        self.link = FamilyLink.objects.create(student=self.student, parent=self.parent, institute=self.institute)
        self.today = timezone.localdate()

    def invoice(self, number, offset=7, status='issued', school=None):
        return FeeInvoice.objects.create(
            institute=school or self.institute, student=self.student, invoice_type='tuition',
            invoice_number=number, issue_date=self.today - timedelta(days=10),
            due_date=self.today + timedelta(days=offset), total_amount=20000, status=status,
        )

    def allocation(self, number, parts, status='completed'):
        return PaymentAllocation.objects.create(
            student=self.student, payment_date=timezone.now(), receipt_number=number,
            payment_method='especes', transaction_status=status, idempotency_key=number,
            transaction_reference='CONFIDENTIEL', notes='NOTE INTERNE',
            amount=sum(amount for _, amount in parts),
            allocations_json=[{'invoice_id': invoice.pk, 'amount': amount} for invoice, amount in parts],
        )

    def test_reconciliation_and_schedule(self):
        first = self.invoice('FACT-1', status='partially_paid')
        for index, offset in enumerate([-1, 7], start=1):
            FeeInstallment.objects.create(
                invoice=first, installment_number=index, amount=10000,
                due_date=self.today + timedelta(days=offset),
            )
        second = self.invoice('FACT-2', status='partially_paid')
        self.allocation('VERSE', [(first, 6000), (second, 5000)])
        self.allocation('REMBOURSE', [(first, 4000)], status='refunded')
        self.allocation('ATTENTE', [(first, 4000)], status='pending')
        self.invoice('BROUILLON', status='draft')
        self.invoice('ANNULEE', status='cancelled')
        data = finance_context(self.space, self.student)
        account = data['finance']
        self.assertEqual(account['billed'], 40000)
        self.assertEqual(account['paid'], 11000)
        self.assertEqual(account['balance'], 29000)
        self.assertEqual(account['overdue'], 4000)
        self.assertEqual(account['next_due'], second.due_date)
        self.assertEqual(account['next_amount'], 25000)
        self.assertEqual(account['direct_total'], 50000)
        html = render_to_string('school_modules/family/finance.html', dict(data, student=self.student))
        for text in ['FACT-1', 'FACT-2', 'REMBOURSE', self.payment.receipt_number]:
            self.assertIn(text, html)
        for text in ['ATTENTE', 'BROUILLON', 'ANNULEE', 'CONFIDENTIEL', 'NOTE INTERNE']:
            self.assertNotIn(text, html)
        self.assertFalse(IssuedFinancialDocument.objects.exists())

    def test_existing_receipts_are_downloaded_without_issuing(self):
        payment = self.allocation('VERSE', [(self.invoice('F1'), 5000)])
        for source in (payment, self.payment):
            document = issue_receipt_document(source, self.institute, self.user)
            result = receipt_response(self.request, self.space, self.student, document.pk)
            self.assertEqual(result['Content-Type'], 'application/pdf')
            self.assertIn('no-store', result['Cache-Control'])
            self.assertIn('attachment', result['Content-Disposition'])
            self.assertTrue(result.content.startswith(b'%PDF-'))
            document.refresh_from_db()
            self.assertEqual(document.print_count, 0)
            self.assertEqual(document.download_count, 1)
            self.assertTrue(document.audit_logs.filter(action='download', performed_by=self.parent).exists())
        self.assertEqual(IssuedFinancialDocument.objects.count(), 2)
        data = finance_context(self.space, self.student)['finance']
        self.assertIsNotNone(data['payments'][0]['document_id'])
        self.assertIsNotNone(data['direct'][0]['document_id'])
        payment.transaction_status = 'refunded'
        payment.save()
        self.payment.is_deleted = True
        self.payment.save()
        for document in IssuedFinancialDocument.objects.all():
            with self.assertRaises(Http404):
                receipt_response(self.request, self.space, self.student, document.pk)

    def test_cross_school_and_other_child_and_revoked_link(self):
        other = InstituteProfile.objects.create(name='Autre école', school_code='QA-2', active=True)
        foreign = self.invoice('AUTRE', school=other)
        self.allocation('MIXTE', [(self.invoice('VALIDE'), 500), (foreign, 2000)])
        account = finance_context(self.space, self.student)['finance']
        self.assertEqual(account['payments'], [])
        self.assertTrue(account['reconciliation'])
        self.assertEqual(account['balance'], 20000)
        sibling = Student.objects.create(
            admission_student=AdmissionStudent.objects.create(
                name='Autre élève', department_choice=self.department, choosen_department=self.department, admitted=True,
            ), semester=self.semester, ac_session=self.session, batch=self.batch, registration_number='MAT002',
        )
        sibling_payment = TuitionPayment.objects.create(
            student=sibling, payment_type='inscription', amount=4500, receipt_number='AUTRE-RECU',
        )
        other_document = issue_receipt_document(sibling_payment, self.institute, self.user)
        with self.assertRaises(Http404):
            finance_context(self.space, sibling)
        with self.assertRaises(Http404):
            receipt_response(self.request, self.space, self.student, other_document.pk)
        document = issue_receipt_document(self.payment, self.institute, self.user)
        self.link.active = False
        self.link.save()
        with self.assertRaises(Http404):
            receipt_response(self.request, self.space, self.student, document.pk)
        with self.assertRaises(Http404):
            finance_context(self.space, self.student)

    def test_no_export_permission(self):
        UserModulePermission.objects.create(user=self.parent, allowed_modules=['comptabilite'], can_export=False)
        document = issue_receipt_document(self.payment, self.institute, self.user)
        space = Workspace(self.request)
        self.assertIsNone(finance_context(space, self.student)['finance']['direct'][0]['document_id'])
        with self.assertRaises(PermissionDenied):
            receipt_response(self.request, space, self.student, document.pk)

    def test_parent_routes_enforce_link_and_never_issue(self):
        self.institute.onboarding_completed = True
        self.institute.save()
        force_parent(self.client, self.parent)
        page = reverse('parents:home')
        params = {'onglet': 'paiements', 'enfant': self.student.pk}
        first = self.client.get(page, params)
        self.assertContains(first, self.payment.receipt_number)
        self.assertIn('no-store', first.headers['Cache-Control'])
        self.assertFalse(IssuedFinancialDocument.objects.exists())
        document = issue_receipt_document(self.payment, self.institute, self.user)
        pdf = reverse('parents:receipt', args=[self.student.pk, document.pk])
        self.assertContains(self.client.get(page, params), pdf)
        self.assertTrue(self.client.get(pdf).content.startswith(b'%PDF-'))
        self.assertEqual(self.client.post(pdf).status_code, 405)
        self.link.active = False
        self.link.save()
        self.assertEqual(self.client.get(pdf).status_code, 404)
        self.assertEqual(self.client.get(page, params).status_code, 404)

    def test_explicit_installment_is_not_reassigned(self):
        invoice = self.invoice('ORDRE')
        for index, offset in enumerate([-3, 7], start=1):
            installment = FeeInstallment.objects.create(
                invoice=invoice, installment_number=index, due_date=self.today + timedelta(days=offset),
                amount=10000,
            )
        payment = self.allocation('AFFECTATION', [(invoice, 6000)])
        payment.allocations_json[0]['installment_id'] = installment.pk
        payment.save()
        data = finance_context(self.space, self.student)['finance']
        self.assertEqual(data['overdue'], 10000)
        self.assertEqual(data['next_amount'], 4000)
        self.assertEqual(data['balance'], 14000)
