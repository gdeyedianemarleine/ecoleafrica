"""Règles de comptabilité : doubles saisies, droits, soldes et pièces de caisse."""
from decimal import Decimal
from html.parser import HTMLParser

from django.utils import timezone

from django_school_management.academics.models import AcademicSession
from django_school_management.financial_documents.models import FinancialDocumentTemplate
from django_school_management.financial_documents.services import issue_receipt_document

from .models import (
    CashMovement, CashRegisterSession, FeeConfig, FeeInvoice, FeeReduction, FeeSchedule, PaymentAllocation,
    SchoolExpense, SchoolPolicy, SMSMessage, TuitionPayment, UserMenuPermission,
)
from .test_modules_ecole import SchoolCase, url

MODULES = ['comptabilite', 'sms']


class FinanceCase(SchoolCase):
    def setUp(self):
        super().setUp()
        TuitionPayment.objects.all().delete()
        FeeReduction.objects.all().delete()
        self.hub = url('comptabilite_hub')
        self.today = timezone.localdate()

    def invoice(self, amount=1000, student=None, **values):
        number = f'F-{FeeInvoice.objects.count() + 1}'
        return FeeInvoice.objects.create(**{**dict(
            institute=self.institute, student=student or self.student, invoice_number=number, invoice_type='registration',
            issue_date=self.today, due_date=self.today, total_amount=amount, status='issued'), **values})

    def pay(self, invoice, amount, **values):
        key = f'K-{PaymentAllocation.objects.count() + 1}'
        return PaymentAllocation.objects.create(**{**dict(
            idempotency_key=key, receipt_number=key, transaction_reference=key, student=invoice.student,
            payment_method='especes', amount=amount, transaction_status='completed', payment_date=timezone.now(),
            allocations_json=[{'invoice_id': invoice.pk, 'amount': amount}]), **values})

    def direct(self, **values):
        number = f'D-{TuitionPayment.objects.count() + 1}'
        return TuitionPayment.objects.create(**{**dict(
            student=self.student, amount=500, receipt_number=number, payment_type='inscription'), **values})

    def tariff(self):
        FeeConfig.objects.all().delete()
        for status in ('Affecté', 'Non Affecté'):
            FeeConfig.objects.create(department=self.department, statut=status, droit_inscription=20000)


class HubWriteTests(FinanceCase):
    def test_same_form_sent_twice_gives_one_receipt(self):
        data = dict(action='record_payment', student=self.student.pk, payment_type='inscription', amount='5000',
                    jeton=self.client.get(self.hub).context['jeton'])
        self.client.post(self.hub, data)
        self.assertContains(self.client.post(self.hub, data, follow=True), 'déjà enregistré')
        self.assertEqual(TuitionPayment.objects.count(), 1)
        # Un autre montant ou une page rechargée reste un nouveau versement.
        self.client.post(self.hub, dict(data, amount='6000'))
        self.client.post(self.hub, dict(data, jeton=self.client.get(self.hub).context['jeton']))
        self.assertEqual(TuitionPayment.objects.count(), 3)

    def test_expense_and_reduction_sent_twice(self):
        expense = dict(action='add_expense', label='Craie', amount='700')
        reduction = dict(action='add_reduction', student=self.student.pk, reduction_type='inscription', amount='700')
        before = SchoolExpense.objects.count()
        for data in (expense, expense, reduction, reduction):
            self.client.post(self.hub, data)
        self.assertEqual(SchoolExpense.objects.count() - before, 1)
        self.assertEqual(FeeReduction.objects.count(), 1)

    def test_unknown_values_are_refused(self):
        payment = dict(action='record_payment', student=self.student.pk, payment_type='inscription', amount='5000')
        before = SchoolExpense.objects.count()
        for data in (
            dict(payment, payment_method='troc'), dict(payment, amount='-1'), dict(payment, amount='0'),
            dict(payment, amount='99999999999'),
            dict(action='add_expense', label='X', amount='10', category='inconnue'),
            dict(action='add_expense', label='  ', amount='10'),
        ):
            self.assertEqual(self.client.post(self.hub, data).status_code, 302)
        self.assertFalse(TuitionPayment.objects.exists())
        self.assertEqual(SchoolExpense.objects.count(), before)
        for data in (
            dict(payment, student='abc'), dict(payment, student='9' * 30), dict(payment, student=self.foreign.pk),
            dict(action='soft_delete_payment', payment_id='abc'), dict(action='cancel_reduction', reduction_id=''),
            dict(action='toggle_reminder', reminder_id='x'), dict(action='mark_dropped', student_id='x'),
        ):
            self.assertEqual(self.client.post(self.hub, data).status_code, 404, data)
        config = dict(department='abc', statut='Affecté', droit_inscription='1')
        self.assertEqual(self.client.post(url('fee_config'), config).status_code, 404)
        self.client.post(url('fee_config'), dict(config, department=self.department.pk, cycle='X' * 80))
        self.assertFalse(FeeConfig.objects.filter(cycle='X' * 80).exists())

    def test_second_deletion_keeps_first_author(self):
        payment = self.direct()
        self.client.post(self.hub, dict(action='soft_delete_payment', payment_id=payment.pk))
        payment.refresh_from_db()
        author, moment = payment.deleted_by, payment.deleted_at
        self.client.force_login(self.agent('second', 'admin'))
        self.client.post(self.hub, dict(action='soft_delete_payment', payment_id=payment.pk))
        payment.refresh_from_db()
        self.assertEqual((payment.deleted_by, payment.deleted_at), (author, moment))

    def test_second_cancellation_keeps_first_author(self):
        item = FeeReduction.objects.create(student=self.student, amount=100, reduction_type='inscription')
        self.client.post(self.hub, dict(action='cancel_reduction', reduction_id=item.pk))
        self.client.force_login(self.agent('second', 'admin'))
        self.client.post(self.hub, dict(action='cancel_reduction', reduction_id=item.pk))
        item.refresh_from_db()
        self.assertEqual(item.cancelled_by, self.user)

    def test_missing_right_blocks_and_hides(self):
        payment = self.direct()
        self.client.force_login(self.agent('caisse', 'caissiere', allowed_modules=MODULES,
                                           can_create=False, can_edit=True, can_delete=False))
        self.assertEqual(self.client.post(
            self.hub, dict(action='soft_delete_payment', payment_id=payment.pk)).status_code, 403)
        self.assertEqual(self.client.post(self.hub, dict(
            action='record_payment', student=self.student.pk, payment_type='inscription', amount=10)).status_code, 403)
        payment.refresh_from_db()
        self.assertFalse(payment.is_deleted)
        self.assertEqual(TuitionPayment.objects.count(), 1)
        page = self.client.get(self.hub)
        for action in ('soft_delete_payment', 'record_payment', 'add_expense', 'add_reduction'):
            self.assertNotContains(page, f'value="{action}"')

    def test_sms_right_applies_to_reminders(self):
        agent = self.agent('caisse', 'caissiere')
        UserMenuPermission.objects.create(user=agent, institute=self.institute, menu_item='sms', granted=False)
        self.client.force_login(agent)
        self.invoice(due_date=self.today - timezone.timedelta(days=3))
        for data in (dict(action='send_bulk_arrears_sms'), dict(action='add_reminder', title='X', day_of_month='5')):
            self.assertEqual(self.client.post(self.hub, data).status_code, 403)
        self.assertFalse(SMSMessage.objects.exists())

    def test_reminder_is_not_prepared_twice(self):
        self.invoice(due_date=self.today - timezone.timedelta(days=3))
        for _ in range(2):
            self.client.post(self.hub, dict(action='send_bulk_arrears_sms'))
        self.assertEqual(SMSMessage.objects.filter(category='relance').count(), 1)

    def test_closed_year_hides_every_form(self):
        self.direct()
        SchoolPolicy.objects.update_or_create(institute=self.institute, defaults=dict(finance_mode='closed'))
        page = self.client.get(self.hub)
        self.assertContains(page, 'Exercice clôturé')
        self.assertNotContains(page, 'name="action"')
        self.assertEqual(self.client.post(self.hub, dict(action='add_expense', label='X', amount=5)).status_code, 403)


class BalanceTests(FinanceCase):
    def test_invoiced_pupil_is_not_owing_twice(self):
        self.tariff()
        for name in ('reliquats', 'sans-versement'):
            self.assertEqual(self.client.get(url('finance_list', name)).context['total'], 20000)
        invoice = self.invoice(1000)
        hub = self.client.get(self.hub)
        self.assertEqual(hub.context['reliquats'], [])
        self.assertEqual(hub.context['unpaid_students'], [self.student])
        self.assertEqual(self.client.get(url('finance_list', 'reliquats')).context['count'], 0)
        self.assertEqual(self.client.get(url('finance_list', 'sans-versement')).context['total'], 1000)
        # Un règlement sur facture est un versement, dans la page comme dans l'état.
        self.pay(invoice, 400)
        self.assertEqual(self.client.get(self.hub).context['unpaid_students'], [])
        self.assertEqual(self.client.get(url('finance_list', 'sans-versement')).context['count'], 0)

    def test_payment_of_last_year_does_not_hide_a_debtor(self):
        self.tariff()
        old = AcademicSession.objects.create(year=2019, created_by=self.user)
        schedule = FeeSchedule.objects.create(
            institute=self.institute, academic_session=old, level='6eme', valid_from=self.today, registration_fee=1000)
        self.pay(self.invoice(1000, fee_schedule=schedule, status='paid'), 1000)
        self.assertEqual(self.client.get(url('finance_list', 'sans-versement')).context['total'], 20000)

    def test_report_keeps_invoice_in_its_own_year(self):
        old = AcademicSession.objects.create(year=2019, created_by=self.user)
        schedule = FeeSchedule.objects.create(
            institute=self.institute, academic_session=old, level='6eme', valid_from=self.today, registration_fee=1000)
        self.invoice(1000, fee_schedule=schedule)
        self.invoice(300)
        for session, total in ((old, 1000), (self.session, 300)):
            page = self.client.get(url('finance_reports'), {'session': session.pk})
            self.assertEqual(page.context['billed'], total)

    def test_dropped_pupil_stays_in_the_books(self):
        invoice = self.invoice(1000, status='partially_paid')
        payment = self.pay(invoice, 400)
        self.student.is_dropped = True
        self.student.save()
        self.assertContains(self.client.get(url('payment_history')), payment.receipt_number)
        self.assertContains(self.client.get(url('fee_invoice_list')), invoice.invoice_number)
        self.assertEqual(self.client.get(url('payment_audit_trail', payment.pk)).status_code, 200)
        self.client.post(url('payment_refund_create', payment.pk), dict(reason='administrative', amount=400))
        payment.refresh_from_db()
        self.assertEqual(payment.transaction_status, 'refunded')

    def test_other_school_stays_hidden(self):
        foreign = self.invoice(900, student=self.foreign, institute=self.other)
        payment = self.pay(foreign, 100)
        self.assertNotContains(self.client.get(url('payment_history')), payment.receipt_number)
        self.assertNotContains(self.client.get(url('fee_invoice_list')), 'Étranger')
        for name in ('payment_audit_trail', 'payment_refund_create'):
            self.assertEqual(self.client.get(url(name, payment.pk)).status_code, 404)

    def test_refund_does_not_reopen_cancelled_invoice(self):
        kept, cancelled = self.invoice(500, status='paid'), self.invoice(500, status='cancelled', invoice_type='annex')
        payment = self.pay(kept, 1000, allocations_json=[
            {'invoice_id': kept.pk, 'amount': 500}, {'invoice_id': cancelled.pk, 'amount': 500}])
        self.client.post(url('payment_refund_create', payment.pk), dict(reason='administrative', amount=1000))
        kept.refresh_from_db()
        cancelled.refresh_from_db()
        self.assertEqual((kept.status, cancelled.status), ('issued', 'cancelled'))

    def test_bulk_payment_waits_for_reconciliation(self):
        invoice = self.invoice(1000)
        self.pay(invoice, 1000, allocations_json=[])
        lines = {f'form-{key}': value for key, value in dict(
            TOTAL_FORMS=5, INITIAL_FORMS=0, MIN_NUM_FORMS=1, MAX_NUM_FORMS=5).items()}
        reply = self.client.post(url('bulk_payment'), {
            **lines, 'form-0-invoice': invoice.pk, 'form-0-amount': 1000, 'method': 'especes', 'reference': 'B-1'})
        self.assertContains(reply, 'Rapprochez les versements')
        self.assertEqual(PaymentAllocation.objects.count(), 1)


class CashTests(FinanceCase):
    def test_document_enters_cash_once(self):
        payment = self.pay(self.invoice(1000), 1000)
        cash = CashRegisterSession.objects.create(institute=self.institute, opened_by=self.user, session_date=self.today)
        data = dict(movement_type='inflow', amount=600, description='Versement', related_payment=payment.pk)
        path = url('cash_movement_create', cash.pk)
        self.client.post(path, data)
        self.assertContains(self.client.post(path, data), 'Déjà 600 FCFA')
        self.client.post(path, dict(data, amount=400))
        self.assertEqual(sum(CashMovement.objects.values_list('amount', flat=True)), 1000)

    def test_closed_register_refuses_movement(self):
        cash = CashRegisterSession.objects.create(
            institute=self.institute, opened_by=self.user, session_date=self.today, status='closed')
        reply = self.client.post(url('cash_movement_create', cash.pk),
                                 dict(movement_type='inflow', amount=600, description='X'))
        self.assertEqual(reply.status_code, 404)
        self.assertFalse(CashMovement.objects.exists())

    def test_operator_filter(self):
        for value in ('²', '9' * 30, 'x'):
            self.assertEqual(self.client.get(url('cash_register_session_list'), {'operator': value}).status_code, 200)


class DocumentTests(FinanceCase):
    def test_bad_selection_and_format(self):
        from django.urls import reverse
        reply = self.client.post(reverse('financial_documents:bulk_receipts_pdf'), dict(payment_ids=['abc', '9' * 30]))
        self.assertEqual(reply.status_code, 302)
        payment = self.direct()
        issue_receipt_document(payment, self.institute, self.user)
        reply = self.client.get(
            reverse('financial_documents:receipt_pdf_from_payment', args=[payment.pk]), {'format': 'Z' * 60})
        self.assertEqual(reply.status_code, 200)
        doc = payment.issued_financial_documents.get()
        self.assertFalse(doc.audit_logs.filter(paper_format='Z' * 60).exists())

    def test_template_values_are_checked(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.urls import reverse
        path = reverse('financial_documents:customizer') + '?type=receipt'
        for data in (dict(primary_color='rouge'), dict(paper_format='A0'), dict(school_email='x'),
                     dict(logo=SimpleUploadedFile('logo.png', b'<script>'))):
            self.assertEqual(self.client.post(path, dict(doc_type='receipt', **data)).status_code, 302)
        self.assertFalse(FinancialDocumentTemplate.objects.filter(institute=self.institute).exists())
        self.client.post(path, dict(doc_type='receipt', primary_color='#112233'))
        self.assertEqual(FinancialDocumentTemplate.objects.get(institute=self.institute).primary_color, '#112233')


class _Tabs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tabs, self.panels, self.lists = [], {}, 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.lists += attrs.get('role') == 'tablist'
        if attrs.get('role') == 'tab':
            self.tabs.append(attrs)
        if attrs.get('role') == 'tabpanel':
            self.panels[attrs['id']] = attrs


class TabTests(FinanceCase):
    def test_tabs_and_panels(self):
        parser = _Tabs()
        parser.feed(self.client.get(self.hub).content.decode())
        order = ['tab-paiements', 'tab-reductions', 'tab-recouvrement', 'tab-depenses', 'tab-supprimes', 'tab-etats']
        self.assertEqual([tab['aria-controls'] for tab in parser.tabs], order)
        self.assertEqual((parser.lists, list(parser.panels)), (1, order))
        self.assertEqual([tab['aria-selected'] for tab in parser.tabs], ['true'] + ['false'] * 5)
        for tab in parser.tabs:
            self.assertEqual(parser.panels[tab['aria-controls']]['aria-labelledby'], tab['id'])

    def test_answer_returns_to_the_right_tab(self):
        payment = self.direct()
        for data, tab in (
            (dict(action='soft_delete_payment', payment_id=payment.pk), 'paiements'),
            (dict(action='add_reduction', student=self.student.pk, amount='x'), 'reductions'),
            (dict(action='add_expense', label='Eau', amount='50'), 'depenses'),
            (dict(action='add_reminder', title='X', day_of_month='abc'), 'recouvrement'),
        ):
            self.assertTrue(self.client.post(self.hub, data)['Location'].endswith('#tab-' + tab))

    def test_message_shown_once_and_reduction_warning(self):
        self.invoice()
        page = self.client.post(self.hub, dict(
            action='add_reduction', student=self.student.pk, reduction_type='inscription', amount='50'), follow=True)
        self.assertContains(page, 'Réduction enregistrée.', count=1)
        self.assertContains(page, 'ne modifie pas les factures')
        self.assertEqual(FeeInvoice.objects.get().total_amount, Decimal(1000))
