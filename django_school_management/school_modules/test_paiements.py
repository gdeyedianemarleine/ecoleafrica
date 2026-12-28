"""Guichet, droits d'examen, tableau comptable et paiement en ligne (réponses CinetPay factices)."""
import hashlib
import hmac
from datetime import timedelta
from io import BytesIO
from threading import Barrier, Thread
from unittest.mock import patch
from uuid import uuid4

import openpyxl
import requests
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import AcademicSession
from django_school_management.financial_documents.models import IssuedFinancialDocument

from . import paiement_en_ligne as online
from .encaissement import add_months, collect, distribute, francs
from .family_test_utils import force_parent
from .models import (
    CashMovement, CashRegisterSession, ExamFee, FamilyLink, FeeInstallment, FeeInvoice, FeeSchedule, OnlinePayment,
    OnlinePaymentSettings, PaymentAllocation, SchoolExpense, SchoolPolicy, StudentExtendedProfile, TuitionPayment,
    FeeReduction,
)
from .test_logique_finance import FinanceCase
from .test_modules_ecole import url
from .tests import SchoolModulesFixtureMixin


class Desk(FinanceCase):
    def setUp(self):
        super().setUp()
        self.institute.current_session = self.session
        self.institute.save()
        self.page = url('record_payment') + f'?student={self.student.pk}'

    def form(self, **data):
        context = self.client.get(self.page).context
        return dict(action='encaisser', pupil=self.student.pk, quote=context['quote'], jeton=context['jeton'],
                    method='especes', due_date=self.today.isoformat(), **data)

    def cashier(self, amount=0):
        return CashRegisterSession.objects.create(institute=self.institute, opened_by=self.user, starting_balance=amount)

    def level(self, name, **profile):
        self.department.name = name
        self.department.save()
        StudentExtendedProfile.objects.update_or_create(student=self.student, defaults=dict(niveau_label=name, **profile))


class RuleTests(Desk):
    def test_whole_francs(self):
        self.assertEqual(francs('12 500'), 12500)
        for wrong in ('10,5', '10.5', '-3', '0', '', 'abc', '١٢'):
            with self.assertRaises(ValidationError):
                francs(wrong)
        self.assertEqual(distribute(250, [('a', 100), ('b', 200)]), {'a': 100, 'b': 150})
        with self.assertRaises(ValidationError):
            distribute(301, [('a', 100), ('b', 200)])
        self.assertEqual(str(add_months(self.today.replace(month=1, day=31, year=2027), 1)), '2027-02-28')


class DeskTests(Desk):
    def test_one_receipt_for_several_natures_in_order(self):
        till = self.cashier()
        late = self.invoice(1000, due_date=self.today - timedelta(days=5))
        tuition = self.invoice(5000, invoice_type='tuition', due_date=self.today + timedelta(days=30))
        page = self.client.get(self.page)
        self.assertEqual([group['name'] for group in page.context['dues']], ['Inscription', 'Scolarité'])
        page = self.client.post(self.page, self.form(montant='1 500'), follow=True)
        payment = PaymentAllocation.objects.get()
        self.assertEqual(payment.allocations_json, [
            {'invoice_id': late.pk, 'amount': 1000}, {'invoice_id': tuition.pk, 'amount': 500}])
        self.assertContains(page, payment.receipt_number)
        late.refresh_from_db(), tuition.refresh_from_db()
        self.assertEqual((late.status, tuition.status), ('paid', 'partially_paid'))
        self.assertEqual(CashMovement.objects.get().related_payment, payment)
        self.assertEqual(till.current_balance, 1500)

    def test_double_submission_and_other_amount(self):
        self.invoice(1000)
        data = self.form(montant='400')
        self.client.post(self.page, data)
        self.assertContains(self.client.post(self.page, data, follow=True), 'déjà enregistré')
        self.assertEqual(PaymentAllocation.objects.get().amount, 400)
        self.client.post(self.page, self.form(montant='700'))
        self.client.post(self.page, self.form(montant='1,5'))
        self.assertEqual(PaymentAllocation.objects.count(), 1)

    def test_unbilled_rate_is_issued_then_paid(self):
        FeeSchedule.objects.create(institute=self.institute, academic_session=self.session, level='6eme',
                                   assignment_status='unassigned', valid_from=self.today, registration_fee=5000,
                                   tuition_fee=100000, status='active')
        self.direct(amount=30000, payment_type='scolarite')
        FeeReduction.objects.create(student=self.student, reduction_type='scolarite', amount=10000)
        self.client.post(self.page, self.form(ligne_nregistration='5000', ligne_ntuition='20000', montant='25000'))
        bills = dict(FeeInvoice.objects.values_list('invoice_type', 'total_amount'))
        self.assertEqual(bills, {'registration': 5000, 'tuition': 60000})
        self.assertEqual(PaymentAllocation.objects.get().amount, 25000)
        self.assertEqual(self.client.get(self.page).context['to_pay'], 40000)

    def test_fee_config_without_schedule(self):
        self.tariff()
        self.direct(amount=5000)
        self.client.post(self.page, self.form(montant='15000'))
        self.assertEqual(FeeInvoice.objects.get().total_amount, 15000)
        self.assertEqual(self.client.get(self.page).context['to_pay'], 0)

    def test_refused_lines_reference_and_closed_year(self):
        self.invoice(1000)
        foreign = self.invoice(1000, student=self.foreign, institute=self.other)
        self.client.post(self.page, self.form(**{f'ligne_f{foreign.pk}': '1000'}))
        self.client.post(self.page, dict(self.form(montant='100'), method='mobile_money'))
        self.client.post(self.page, dict(self.form(montant='100'), quote='x'))
        data = self.form(montant='100')
        SchoolPolicy.objects.update_or_create(institute=self.institute, defaults={'finance_mode': 'closed'})
        self.assertEqual(self.client.post(self.page, data).status_code, 403)
        self.assertFalse(PaymentAllocation.objects.exists())
        self.assertEqual(self.client.get(url('record_payment'), {'student': self.foreign.pk}).status_code, 404)

    def test_schedule_keeps_every_franc(self):
        bill = self.invoice(10000)
        data = dict(action='echeancier', pupil=self.student.pk, facture=bill.pk, nombre='3', premiere=self.today.isoformat())
        self.client.post(self.page, data)
        self.assertEqual(list(FeeInstallment.objects.values_list('amount', flat=True).order_by('due_date')),
                         [3334, 3333, 3333])
        self.client.post(self.page, dict(data, nombre='2'))
        active = FeeInstallment.objects.exclude(status='cancelled')
        self.assertEqual([row.amount for row in active], [5000, 5000])
        page = self.client.get(self.page)
        self.assertEqual(page.context['dues'][0]['rows'][0]['late'], 0)

    def test_refund_leaves_the_till(self):
        till = self.cashier()
        self.invoice(1000)
        self.client.post(self.page, self.form(montant='1000'))
        payment = PaymentAllocation.objects.get()
        self.client.post(url('payment_refund_create', payment.pk), dict(
            amount=1000, reason='duplicate_payment', reference='R1'))
        payment.refresh_from_db()
        self.assertEqual(payment.transaction_status, 'refunded')
        self.assertEqual(till.current_balance, 0)
        self.assertEqual(self.client.get(self.page).context['to_pay'], 1000)
        board = self.client.get(url('tableau_comptable'))
        self.assertEqual((board.context['total'], board.context['refunds'], board.context['till']['rows']), (0, 1000, []))

    def test_missing_till_then_attach_once(self):
        self.invoice(1000)
        self.assertContains(self.client.post(self.page, self.form(montant='600'), follow=True), 'Aucune caisse ouverte')
        payment = PaymentAllocation.objects.get()
        self.assertEqual(self.client.get(url('tableau_comptable')).context['till']['gap'], 600)
        till, data = self.cashier(), dict(source='facture', versement=payment.pk)
        for _ in range(2):
            self.client.post(url('caisse_rattacher'), data)
        self.assertEqual(till.current_balance, 600)
        stranger = self.direct(student=self.foreign, payment_method='especes')
        self.client.post(url('caisse_rattacher'), dict(source='direct', versement=stranger.pk))
        self.assertEqual(CashMovement.objects.count(), 1)

    def test_roles(self):
        self.invoice(1000)
        for name, role in (('a', 'accountant'), ('b', 'econome'), ('c', 'caissiere')):
            self.client.force_login(self.agent(name, role))
            self.assertContains(self.client.get(self.page), 'Encaisser et créer le reçu')
            self.assertEqual(self.client.get(url('paiement_en_ligne_reglages')).status_code, 403)
            self.client.post(url('droits_examen'), dict(action='montant', examen='cepe', montant=str(len(name) * 1000)))
        self.assertEqual(ExamFee.objects.get().updated_by.username, 'b')
        self.client.force_login(self.agent('t', 'teacher'))
        for route in ('tableau_comptable', 'droits_examen', 'paiements_en_ligne', 'record_payment'):
            self.assertEqual(self.client.get(url(route)).status_code, 403)


class ExamFeeTests(Desk):
    def setUp(self):
        super().setUp()
        self.list = url('droits_examen')

    def fee(self, exam, amount='6000'):
        return self.client.post(self.list, dict(action='montant', examen=exam, montant=amount))

    def test_no_amount_is_invented(self):
        self.level('3ème')
        page = self.client.get(self.list)
        self.assertEqual((page.context['kind'], page.context['total']), ('bepc', 0))
        self.assertContains(page, 'Montant à saisir')

    def test_bill_once_pay_and_export(self):
        self.level('3ème')
        self.fee('bepc')
        data = dict(action='create_factures', examen='bepc', eleve=[self.student.pk, self.foreign.pk],
                    due_date=self.today.isoformat())
        for _ in range(2):
            self.client.post(self.list, data)
        self.assertEqual(FeeInvoice.objects.get().total_amount, 6000)
        self.client.post(self.page, self.form(montant='2000'))
        row = self.client.get(self.list, {'examen': 'bepc'}).context['page'].object_list[0]
        self.assertEqual((row['state'], row['paid'], row['rest']), ('partiel', 2000, 4000))
        board = self.client.get(url('tableau_comptable')).context
        self.assertEqual(board['totals'][board['natures'].index('Droits d’examen')], 2000)
        sheet = openpyxl.load_workbook(BytesIO(self.client.get(self.list, {'examen': 'bepc', 'export': 1}).content)).active
        self.assertIn(4000, [cell.value for line in sheet.iter_rows() for cell in line])

    def test_old_note_is_deducted_but_never_income(self):
        self.level('CM2', droit_examen_paye=1500)
        self.fee('cepe', '4000')
        page = self.client.get(self.page)
        self.assertEqual((page.context['to_pay'], page.context['old_exam']), (2500, 1500))
        self.client.post(self.page, self.form(montant='2500'))
        self.assertEqual(PaymentAllocation.objects.get().amount, 2500)
        board = self.client.get(url('tableau_comptable')).context
        self.assertEqual((board['total'], board['old']), (2500, 1500))
        self.assertEqual(self.client.get(self.page).context['to_pay'], 0)

    def test_professional_and_general_levels(self):
        for name, kind in (('CAP 3 COUT A', 'cap'), ('CAP 1 COUT A', ''), ('Tle D', 'bac'), ('6ème A', '')):
            self.level(name)
            from .examens_frais import exam_kind, tracks
            student = type(self.student).objects.get(pk=self.student.pk)
            self.assertEqual(exam_kind(student, tracks(self.institute)), kind, name)

    def test_exam_invoice_keeps_other_dues(self):
        self.level('3ème')
        self.tariff()
        self.fee('bepc')
        self.client.post(self.list, dict(action='create_factures', examen='bepc', eleve=[self.student.pk],
                                         due_date=self.today.isoformat()))
        page = self.client.get(self.page)
        self.assertEqual({row['kind']: row['rest'] for group in page.context['dues'] for row in group['rows']},
                         {'registration': 20000, 'bepc': 6000})


class BoardTests(Desk):
    def test_recovery_forecast_and_isolation(self):
        bill = self.invoice(1000, due_date=self.today + timedelta(days=40))
        self.pay(bill, 250)
        self.direct(amount=500)
        other = self.invoice(9000, student=self.foreign, institute=self.other)
        self.pay(other, 9000)
        page = self.client.get(url('tableau_comptable'), {'pas': 'mois'})
        self.assertEqual(page.context['total'], 750)
        self.assertEqual(page.context['overall'], [1500, 750, 750, 50.0])
        self.assertEqual([amount for _, amount in page.context['forecast']], [750])
        self.assertNotContains(page, 'Étranger')
        book = openpyxl.load_workbook(BytesIO(self.client.get(url('tableau_comptable'), {'export': 1}).content))
        self.assertEqual(len(book.sheetnames), 4)

    def test_invoice_keeps_its_year(self):
        self.invoice(1000, ac_session=self.session)
        self.student.ac_session = AcademicSession.objects.create(year=self.session.year + 1, created_by=self.user)
        self.student.save()
        self.institute.current_session = self.student.ac_session
        self.institute.save()
        self.assertEqual(self.client.get(self.page).context['dues'], [])
        self.assertEqual(self.client.get(self.page).context['previous'][0]['rest'], 1000)

    def test_api(self):
        self.invoice(1000)
        base = '/api/v1/modules/'
        self.assertEqual(self.client.get(f'{base}student-dues/{self.student.pk}/').json()['to_pay'], 1000)
        self.assertEqual(self.client.get(f'{base}student-dues/{self.foreign.pk}/').status_code, 404)
        self.assertEqual(self.client.get(f'{base}accounting/').json()['recovery']['remaining'], 1000)
        for path in ('exam-fees/bepc/', 'online-payments/'):
            self.assertEqual(self.client.get(base + path).status_code, 200)
        self.client.force_login(self.agent('t', 'teacher'))
        self.assertEqual(self.client.get(f'{base}accounting/').status_code, 403)


class Answer:
    def __init__(self, data):
        self.data = data

    def json(self):
        if self.data is None:
            raise ValueError
        return self.data


LINK = {'code': '201', 'data': {'payment_url': 'https://checkout.cinetpay.com/payment/abc', 'payment_token': 'abc'}}


def paid(amount, **values):
    return {'code': '00', 'message': 'SUCCES', 'data': {
        'status': 'ACCEPTED', 'amount': str(amount), 'currency': 'XOF', 'payment_method': 'OM', 'operator_id': 'MP1', **values}}


class OnlineTests(Desk):
    def setUp(self):
        super().setUp()
        self.settings_page = url('paiement_en_ligne_reglages')
        self.client.post(self.settings_page, dict(site_id='445160', api_key='cle-api-1', secret_key='cle-secrete-1', active='on'))
        self.parent = self.agent('parent', 'parent')
        FamilyLink.objects.create(student=self.student, parent=self.parent, institute=self.institute)
        self.bill = self.invoice(10000)
        self.family = Client()
        force_parent(self.family, self.parent)
        self.pay_url = reverse('parents:pay', args=[self.student.pk])

    def begin(self, amount='4000', answer=LINK, token=None):
        with patch.object(online.requests, 'post', return_value=Answer(answer)) as call:
            response = self.family.post(self.pay_url, dict(montant=amount, jeton=token or uuid4().hex))
        self.call = call
        return response

    def notify(self, payment, answer, secret='cle-secrete-1', **values):
        data = dict.fromkeys(online.SIGNED, '')
        data.update(cpm_site_id='445160', cpm_trans_id=payment.reference, cpm_amount=str(payment.amount), cpm_currency='XOF')
        data.update(values)
        token = hmac.new(secret.encode(), ''.join(data[k] for k in online.SIGNED).encode(), hashlib.sha256).hexdigest()
        effect = dict(side_effect=answer) if isinstance(answer, Exception) else dict(return_value=Answer(answer))
        with patch.object(online.requests, 'post', **effect) as self.call:
            return Client().post(url('cinetpay_notification'), data, headers={'x-token': token})

    def test_keys_encrypted_and_never_shown(self):
        record = OnlinePaymentSettings.objects.get()
        self.assertNotIn('cle-', record.api_key_secret + record.secret_key_secret)
        page = self.client.get(self.settings_page)
        self.assertNotContains(page, 'cle-api-1')
        self.assertNotContains(page, 'cle-secrete-1')
        self.client.post(self.settings_page, dict(site_id='445160', active='on'))
        self.assertTrue(online.account_for(self.institute))
        self.client.post(self.settings_page, dict(action='delete_cles'))
        self.assertIsNone(online.account_for(self.institute, active_only=False))
        self.assertNotContains(self.family.get(reverse('parents:home'), {'onglet': 'paiements'}), 'Payer par Mobile Money')

    def test_button_and_request(self):
        self.assertContains(self.family.get(reverse('parents:home'), {'onglet': 'paiements'}), 'Payer par Mobile Money')
        response = self.begin()
        self.assertEqual(response['Location'], LINK['data']['payment_url'])
        sent = self.call.call_args.kwargs['json']
        payment = OnlinePayment.objects.get()
        self.assertEqual((sent['amount'], sent['currency'], sent['transaction_id']), (4000, 'XOF', payment.reference))
        self.assertNotIn('Koné', str(sent))
        self.assertEqual(payment.status, 'en_attente')
        self.assertFalse(PaymentAllocation.objects.exists())

    def test_refused_requests(self):
        for amount in ('4001', '10005', '0', 'x'):
            self.begin(amount)
        self.assertFalse(OnlinePayment.objects.exists())
        self.begin(answer={'code': '609', 'message': 'AUTH_NOT_FOUND'})
        self.begin(answer={'code': '201', 'data': {'payment_url': 'https://cinetpay.com.pirate.test/x'}})
        self.assertEqual(set(OnlinePayment.objects.values_list('status', flat=True)), {'echoue'})
        FamilyLink.objects.all().delete()
        self.assertEqual(self.begin().status_code, 404)

    def test_same_token_gives_one_request(self):
        token = uuid4().hex
        self.begin(token=token)
        self.assertEqual(self.begin(token=token)['Location'], LINK['data']['payment_url'])
        self.call.assert_not_called()
        self.assertEqual(OnlinePayment.objects.count(), 1)

    def test_signed_notification_is_verified_and_applied_once(self):
        self.begin()
        payment = OnlinePayment.objects.get()
        for _ in range(3):
            self.assertEqual(self.notify(payment, paid(4000)).status_code, 200)
        allocation = PaymentAllocation.objects.get()
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.allocation, allocation.amount), ('reussi', allocation, 4000))
        self.assertEqual(allocation.payment_method, 'mobile_money')
        self.assertEqual(IssuedFinancialDocument.objects.filter(payment_allocation=allocation).count(), 1)
        self.assertFalse(CashMovement.objects.exists())
        board = self.client.get(url('tableau_comptable')).context
        self.assertEqual(board['total'], 4000)

    def test_wrong_signature_or_unknown_reference(self):
        self.begin()
        payment = OnlinePayment.objects.get()
        self.assertEqual(self.notify(payment, paid(4000), secret='autre').status_code, 403)
        self.call.assert_not_called()
        self.assertEqual(self.notify(payment, paid(4000), cpm_trans_id='INCONNU').status_code, 403)
        self.assertEqual(self.notify(payment, paid(4000), cpm_site_id='1').status_code, 403)
        self.assertEqual(Client().get(url('cinetpay_notification')).status_code, 200)
        self.assertFalse(PaymentAllocation.objects.exists())

    def test_notification_alone_never_pays(self):
        self.begin()
        payment = OnlinePayment.objects.get()
        self.notify(payment, {'code': '662', 'message': 'WAITING_CUSTOMER_PAYMENT', 'data': {'status': 'PENDING'}})
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'en_attente')
        self.assertEqual(self.notify(payment, requests.ConnectionError()).status_code, 503)
        self.assertEqual(self.notify(payment, None).status_code, 503)
        self.notify(payment, {'code': '627', 'message': 'TRANSACTION_CANCEL', 'data': {'status': 'REFUSED'}})
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'echoue')
        self.assertFalse(PaymentAllocation.objects.exists())
        self.notify(payment, paid(4000))  # confirmation tardive de l'opérateur
        self.assertEqual(PaymentAllocation.objects.get().amount, 4000)

    def test_amount_and_currency_are_checked(self):
        for wrong in (paid(100), paid(4000, currency='USD'), paid('NaN')):
            self.begin()
            payment = OnlinePayment.objects.first()
            self.notify(payment, wrong)
            payment.refresh_from_db()
            self.assertEqual(payment.status, 'a_verifier')
        self.assertFalse(PaymentAllocation.objects.exists())

    def test_money_received_for_a_settled_invoice_is_reassigned(self):
        self.begin('10000')
        payment = OnlinePayment.objects.get()
        self.pay(self.bill, 10000)
        self.bill.status = 'paid'
        self.bill.save()
        self.notify(payment, paid(10000))
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'a_verifier')
        self.assertIn('paiements-en-ligne', [a.key for a in self.client.get(url('a_traiter')).context['alerts']])
        self.invoice(12000, invoice_type='tuition')
        with patch.object(online.requests, 'post', return_value=Answer(paid(10000))):
            self.client.post(url('paiements_en_ligne'), dict(action='affecter', paiement=payment.pk))
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.allocation.amount), ('reussi', 10000))
        for _ in range(2):
            self.client.post(url('paiements_en_ligne'), dict(action='frais', paiement=payment.pk, frais='250'))
        self.assertEqual(SchoolExpense.objects.filter(beneficiary='CinetPay').get().amount, 250)

    def test_closed_year_keeps_money_to_verify(self):
        self.begin()
        SchoolPolicy.objects.update_or_create(institute=self.institute, defaults={'finance_mode': 'closed'})
        payment = OnlinePayment.objects.get()
        self.notify(payment, paid(4000))
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'a_verifier')
        self.begin()
        self.assertEqual(OnlinePayment.objects.count(), 1)

    def test_refunded_payment_is_not_replayed(self):
        self.begin()
        payment = OnlinePayment.objects.get()
        self.notify(payment, paid(4000))
        allocation = PaymentAllocation.objects.get()
        page = self.client.post(url('payment_refund_create', allocation.pk), dict(
            amount=4000, reason='duplicate_payment', reference='R1'), follow=True)
        self.assertContains(page, 'espace CinetPay')
        self.notify(payment, paid(4000))
        self.assertEqual(PaymentAllocation.objects.count(), 1)

    def test_return_page(self):
        self.begin()
        payment = OnlinePayment.objects.get()
        back = reverse('parents:pay_return', args=[payment.reference])
        response = Client(enforce_csrf_checks=True).post(back, {'transaction_id': payment.reference})
        self.assertEqual((response.status_code, response['Location']), (303, back))
        with patch.object(online.requests, 'post', side_effect=requests.Timeout()):
            self.assertContains(self.family.get(back), 'Paiement en attente')
        with patch.object(online.requests, 'post', return_value=Answer(paid(4000))):
            self.assertContains(self.family.get(back), 'Paiement confirmé')
        stranger = Client()
        force_parent(stranger, self.agent('autre', 'parent'))
        self.assertEqual(stranger.get(back).status_code, 404)

    def test_other_school_sees_nothing(self):
        self.begin()
        self.client.force_login(self.agent('dir2', 'admin', self.other))
        self.other.onboarding_completed = True
        self.other.save()
        self.assertNotContains(self.client.get(url('paiements_en_ligne')), OnlinePayment.objects.get().reference)
        self.assertIsNone(online.account_for(self.other))


@skipUnlessDBFeature('has_select_for_update')
class ConcurrencyTests(SchoolModulesFixtureMixin, TransactionTestCase):
    """Verrous réels : exécuté sur PostgreSQL seulement, SQLite les ignore."""

    def race(self, *calls):
        gate, results = Barrier(len(calls)), []

        def run(call):
            try:
                gate.wait()
                call()
                results.append('ok')
            except ValidationError as error:
                results.append(error.messages[0])
            finally:
                connection.close()
        threads = [Thread(target=run, args=(call,)) for call in calls]
        [thread.start() for thread in threads]
        [thread.join(30) for thread in threads]
        return results

    def test_last_balance_is_paid_once(self):
        self.create_base_fixtures()
        today = timezone.localdate()
        bill = FeeInvoice.objects.create(
            institute=self.institute, student=self.student, invoice_number='F-1', invoice_type='tuition',
            issue_date=today, due_date=today, total_amount=1000, status='issued')
        till = CashRegisterSession.objects.create(institute=self.institute, opened_by=self.user)

        def pay(index):
            return lambda: collect(self.institute, self.student, {bill.pk: 1000}, method='especes',
                                   reference=f'R{index}', key=f'K{index}', user=self.user)
        results = self.race(*[pay(index) for index in range(4)])
        self.assertEqual(results.count('ok'), 1, results)
        self.assertEqual(PaymentAllocation.objects.get().amount, 1000)
        self.assertEqual(till.current_balance, 1000)

    def test_simultaneous_notifications(self):
        self.create_base_fixtures()
        today = timezone.localdate()
        bill = FeeInvoice.objects.create(
            institute=self.institute, student=self.student, invoice_number='F-1', invoice_type='tuition',
            issue_date=today, due_date=today, total_amount=9000, status='issued')
        payment = OnlinePayment.objects.create(
            institute=self.institute, student=self.student, parent=self.user, reference='EPA1', token='a' * 32,
            amount=4000, lines={str(bill.pk): 4000})
        results = self.race(*[lambda: online._apply(payment.pk, paid(4000), False)] * 4)
        self.assertEqual(results, ['ok'] * 4)
        payment.refresh_from_db()
        self.assertEqual((payment.status, PaymentAllocation.objects.get().amount), ('reussi', 4000))
