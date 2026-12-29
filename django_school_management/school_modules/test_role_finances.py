"""Agents financiers joués de bout en bout par les écrans : caisse, année, rapprochement, paie, clôture."""
import re
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

import openpyxl
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from django_school_management.academics.models import AcademicSession
from django_school_management.financial_documents.models import IssuedFinancialDocument, PayrollEntry
from django_school_management.payroll.models import PayrollSettings, SalaryPayment

from .models import (
    CashCount, CashMovement, CashRegisterSession, FeeInvoice, FeeReduction, FeeSchedule, PaymentAllocation,
    PreviousYearBalance, SchoolExpense, SchoolPolicy, SMSMessage, TuitionPayment,
)
from .personnel_models import Payslip
from .subventions_models import SubsidyStatement
from .test_modules_ecole import url
from .test_paiements import Desk


def documents(name, *args):
    return reverse('financial_documents:' + name, args=args)


class Office(Desk):
    """Une école avec une personne par fonction. `self.play(personne)` change de poste."""

    def setUp(self):
        super().setUp()
        SchoolExpense.objects.all().delete()
        self.staff = {name: self.agent(name, role) for name, role in dict(
            caisse='caissiere', caisse2='caissiere', comptable='comptable', chef='accountant', econome='econome',
            direction='director', secretaire='secretaire', informatique='informaticien', prof='teacher').items()}
        self.play('caisse')

    def play(self, name):
        self.client.force_login(self.staff[name])
        return self.staff[name]

    def open_till(self, amount=0, name=None):
        if name:
            self.play(name)
        self.client.post(url('cash_register_open'), dict(session_date=self.today.isoformat(), starting_balance=amount))
        return CashRegisterSession.objects.filter(status='open').latest('pk')

    def hub_post(self, action, **data):
        return self.client.post(self.hub, dict(data, action=action), follow=True)

    def close_year(self):
        SchoolPolicy.objects.update_or_create(institute=self.institute, defaults={'finance_mode': 'closed'})

    def rate(self, status='unassigned', tuition=100000):
        return FeeSchedule.objects.create(
            institute=self.institute, academic_session=self.session, level='6eme', assignment_status=status,
            valid_from=self.today, registration_fee=5000, tuition_fee=tuition, status='active')


class CashDayTests(Office):
    def test_full_day(self):
        till = self.open_till(2000)
        self.rate()
        # Inscription et premier acompte de scolarité, sur un seul reçu.
        self.client.post(self.page, self.form(ligne_nregistration='5000', ligne_ntuition='20000', montant='25000'))
        self.client.post(self.page, self.form(montant='30000'))
        self.assertEqual(till.current_balance, 57000)
        # Un trop-perçu est refusé, le solde ne bouge pas.
        self.assertContains(self.client.post(self.page, self.form(montant='90000'), follow=True), 'dépasse le reste')
        payment = PaymentAllocation.objects.latest('pk')
        receipt = self.client.get(url('payment_receipt_pdf', payment.pk))
        self.assertEqual(receipt['Content-Type'], 'application/pdf')
        self.hub_post('add_expense', label='Craie', amount=7000, caisse=1)
        self.assertEqual(till.current_balance, 50000)
        # Remboursement : la caissière ne le décide pas.
        self.assertEqual(self.client.get(url('payment_refund_create', payment.pk)).status_code, 403)
        self.play('direction')
        self.client.post(url('payment_refund_create', payment.pk), dict(amount=30000, reason='duplicate_payment'))
        self.play('caisse')
        self.client.post(url('caisse_rattacher'), dict(source='facture', versement=payment.pk))
        self.assertEqual(till.current_balance, 20000)
        self.assertEqual(self.client.get(url('payment_receipt_pdf', payment.pk)).status_code, 404)
        # Clôture avec écart : motif obligatoire, puis plus aucun mouvement ni réouverture.
        close = url('cash_register_close', till.pk)
        self.assertContains(self.client.post(close, dict(ending_balance=19500)), 'Justifiez')
        self.client.post(close, dict(ending_balance=19500, notes='Pièces manquantes'))
        till.refresh_from_db()
        self.assertEqual((till.status, till.ending_balance), ('closed', 19500))
        self.assertEqual(CashCount.objects.get(session=till).discrepancy, -500)
        for path in (close, url('cash_movement_create', till.pk)):
            self.assertEqual(self.client.post(path, dict(ending_balance=1, amount=1)).status_code, 404)
        page = self.client.get(url('cash_register_session_list'), {'status': 'discrepancy'})
        self.assertEqual([(row.pk, row.discrepancy) for row in page.context['page_obj']], [(till.pk, -500)])

    def test_two_cashiers_answer_for_their_own_till(self):
        first = self.open_till(1000)
        second = self.open_till(500, 'caisse2')
        self.invoice(3000)
        self.client.post(self.page, self.form(montant='3000'))
        self.assertEqual((first.current_balance, second.current_balance), (1000, 3500))
        for path in (url('cash_movement_create', first.pk), url('cash_register_close', first.pk)):
            self.assertEqual(self.client.get(path).status_code, 403)
            self.assertNotContains(self.client.get(url('cash_register_session_list')), path)
        self.client.post(url('cash_register_open'), dict(session_date=self.today.isoformat(), starting_balance=0))
        self.assertEqual(CashRegisterSession.objects.count(), 2)
        self.play('chef')
        self.assertEqual(self.client.get(url('cash_register_close', first.pk)).status_code, 200)

    def test_till_never_goes_below_zero(self):
        page = self.hub_post('add_expense', label='Sans caisse', amount=100, caisse=1)
        self.assertContains(page, 'Ouvrez votre caisse')
        till = self.open_till(500)
        self.assertContains(self.hub_post('add_expense', label='Trop', amount=501, caisse=1), 'La caisse contient 500 FCFA')
        self.assertFalse(SchoolExpense.objects.exists())
        self.client.post(url('cash_movement_create', till.pk), dict(movement_type='outflow', amount=501, description='x'))
        self.client.post(url('cash_movement_create', till.pk), dict(movement_type='inflow', amount='10.5', description='x'))
        self.assertFalse(CashMovement.objects.exists())

    def test_movement_matches_its_document(self):
        till = self.open_till(9000)
        bill = self.invoice(4000)
        valid, card = self.pay(bill, 1000), self.pay(bill, 1000, payment_method='carte')
        refunded = self.pay(bill, 1000, transaction_status='refunded')
        expense = SchoolExpense.objects.create(institute=self.institute, label='Eau', amount=500)
        for data in (dict(movement_type='outflow', related_payment=valid.pk), dict(movement_type='inflow', related_payment=card.pk),
                     dict(movement_type='inflow', related_payment=refunded.pk), dict(movement_type='inflow', related_expense=expense.pk),
                     dict(movement_type='outflow', related_payment=refunded.pk, related_expense=expense.pk)):
            self.client.post(url('cash_movement_create', till.pk), dict(data, amount=500, description='x'))
        self.assertFalse(CashMovement.objects.exists())
        self.client.post(url('cash_movement_create', till.pk), dict(
            movement_type='outflow', related_expense=expense.pk, amount=500, description='x'))
        self.assertEqual(till.current_balance, 8500)

    def test_expense_is_cancelled_by_a_reverse_line(self):
        till = self.open_till(9000, 'direction')
        self.hub_post('add_expense', label='Doublon', amount=2000, caisse=1)
        expense = SchoolExpense.objects.get()
        self.play('comptable')
        self.assertEqual(self.hub_post('cancel_expense', expense_id=expense.pk, reason='x').status_code, 403)
        self.play('direction')
        self.hub_post('cancel_expense', expense_id=expense.pk)
        self.assertEqual(SchoolExpense.objects.count(), 1)
        for _ in range(2):
            page = self.hub_post('cancel_expense', expense_id=expense.pk, reason='Saisie deux fois')
        self.assertContains(page, 'déjà annulée')
        self.assertEqual(page.context['total_depenses'], 0)
        self.assertEqual(till.current_balance, 9000)
        foreign = SchoolExpense.objects.create(institute=self.other, label='Ailleurs', amount=10)
        self.assertEqual(self.hub_post('cancel_expense', expense_id=foreign.pk, reason='x').status_code, 404)

    def test_group_payment(self):
        till = self.open_till()
        first, second = self.invoice(1000), self.invoice(2000, invoice_type='tuition')
        data = {'form-TOTAL_FORMS': 2, 'form-INITIAL_FORMS': 0, 'form-MIN_NUM_FORMS': 1, 'form-MAX_NUM_FORMS': 5,
                'form-0-invoice': first.pk, 'form-0-amount': 1000, 'form-1-invoice': second.pk, 'form-1-amount': 500,
                'method': 'especes', 'reference': 'LOT-1', 'notes': ''}
        for _ in range(2):
            self.client.post(url('bulk_payment'), data)
        self.assertEqual(PaymentAllocation.objects.get().amount, 1500)
        self.assertEqual(till.current_balance, 1500)


class YearTests(Office):
    def test_direct_payment_never_doubles_a_bill_or_exceeds_the_rate(self):
        self.tariff()
        entry = dict(student=self.student.pk, payment_type='inscription', payment_method='especes')
        self.assertContains(self.hub_post('record_payment', amount=20001, **entry), 'Le reste dû pour ce poste est de 20000')
        self.hub_post('record_payment', amount=15000, **entry)
        self.play('comptable')
        self.assertContains(self.hub_post('add_reduction', student=self.student.pk, reduction_type='inscription',
                                          amount=5001), 'ne peut pas le dépasser')
        self.play('caisse')
        self.invoice(5000)
        self.assertContains(self.hub_post('record_payment', amount=1000, **entry), 'une facture à régler')
        self.assertEqual(TuitionPayment.objects.get().amount, 15000)

    def test_invoice_is_corrected_with_a_trace(self):
        bill = self.invoice(10000, invoice_type='tuition')
        self.client.post(self.page, self.form(montant='4000'))
        self.assertEqual(self.hub_post('adjust_invoice', invoice_id=bill.pk, amount=1, reason='x').status_code, 403)
        self.play('comptable')
        self.assertContains(self.client.get(url('fee_invoice_list')), 'Montant corrigé')
        self.assertContains(self.hub_post('adjust_invoice', invoice_id=bill.pk, amount=3999, reason='Bourse'), 'déjà réglés')
        self.hub_post('adjust_invoice', invoice_id=bill.pk, amount=7000)
        bill.refresh_from_db()
        self.assertEqual(bill.total_amount, 10000)
        self.hub_post('adjust_invoice', invoice_id=bill.pk, amount=7000, reason='Bourse')
        bill.refresh_from_db()
        self.assertEqual((bill.total_amount, bill.status), (7000, 'partially_paid'))
        self.assertIn('portée de 10000 à 7000 FCFA par comptable · Bourse', bill.notes)
        self.hub_post('adjust_invoice', invoice_id=bill.pk, amount=4000, reason='Bourse entière')
        bill.refresh_from_db()
        self.assertEqual(bill.status, 'paid')
        foreign = self.invoice(1000, student=self.foreign, institute=self.other)
        self.assertEqual(self.hub_post('adjust_invoice', invoice_id=foreign.pk, amount=1, reason='x').status_code, 404)

    def test_change_of_status_reissues_the_right_fees(self):
        self.rate()
        self.rate('assigned', 0)
        self.client.post(self.page, self.form(ligne_nregistration='5000', montant='5000'))
        tuition = FeeInvoice.objects.get(invoice_type='tuition')
        self.level('6ème', statut_affecte='Affecté')
        self.play('comptable')
        self.hub_post('adjust_invoice', invoice_id=tuition.pk, amount=0, reason='Élève affecté')
        tuition.refresh_from_db()
        self.assertEqual(tuition.status, 'cancelled')
        context = self.client.get(self.page).context
        self.assertEqual((context['to_pay'], context['paid']), (0, 5000))

    def test_draft_can_be_issued(self):
        bill = self.invoice(800, status='draft')
        self.play('comptable')
        self.assertContains(self.client.get(url('fee_invoice_list')), 'Émettre la facture')
        self.hub_post('adjust_invoice', invoice_id=bill.pk, amount=800, reason='Oubli')
        bill.refresh_from_db()
        self.assertEqual(bill.status, 'issued')

    def test_departed_pupil_settles_old_bills_only(self):
        self.rate()
        self.invoice(3000, invoice_type='transport')
        self.assertEqual(self.hub_post('mark_dropped', student_id=self.student.pk).status_code, 403)
        self.play('comptable')
        self.hub_post('mark_dropped', student_id=self.student.pk)
        self.play('caisse')
        page = self.client.get(self.page)
        self.assertEqual((page.context['to_pay'], page.context['charges']), (3000, []))
        self.client.post(self.page, self.form(montant='1000'))
        self.assertEqual(PaymentAllocation.objects.get().amount, 1000)
        self.assertContains(self.client.get(url('student_statement', self.student.pk)), 'Koné Awa')
        self.assertEqual(self.client.get(url('student_statement', self.foreign.pk)).status_code, 404)
        self.assertContains(self.client.get(url('finance_list', 'abandons')), '1000')

    def test_cashier_does_not_correct_entries(self):
        payment = self.direct()
        reduction = FeeReduction.objects.create(student=self.student, amount=100, reduction_type='inscription')
        for action, data in (('soft_delete_payment', dict(payment_id=payment.pk)),
                             ('cancel_reduction', dict(reduction_id=reduction.pk)),
                             ('add_reduction', dict(student=self.student.pk, reduction_type='inscription', amount=10))):
            self.assertEqual(self.hub_post(action, **data).status_code, 403)
        page = self.client.get(self.hub)
        self.assertNotContains(page, 'value="soft_delete_payment"')
        self.assertNotContains(page, 'value="add_reduction"')
        self.assertEqual(self.client.get(url('subventions')).status_code, 403)


class InvariantTests(Office):
    """Un même jeu d'opérations donne le même total partout, avant et après corrections."""

    def sheet(self, path, title=None, **query):
        content = self.client.get(path, dict(query, export=1)).content
        book = openpyxl.load_workbook(BytesIO(content))
        return list((book[title] if title else book.active).iter_rows(values_only=True))

    def column(self, rows, heading):
        start = next(i for i, row in enumerate(rows) if heading in row)
        place = rows[start].index(heading)
        return sum(row[place] for row in rows[start + 1:] if isinstance(row[place], (int, float)) and row[1] is not None)

    def check(self, income, spent, billed_paid):
        self.play('comptable')
        hub = self.client.get(self.hub).context
        self.assertEqual((hub['total_recettes'], hub['total_depenses'], hub['solde_net'], hub['paid_invoices']),
                         (income, spent, income - spent, billed_paid))
        board = self.client.get(url('tableau_comptable')).context
        self.assertEqual((board['total'], board['overall'][1]), (income, income))
        self.assertEqual(self.client.get(url('finance_reports'), {'report_type': 'by_payment_method'}
                                         ).context['methods_total'], income)
        self.assertEqual(self.client.get(url('finance_reports')).context['received'], billed_paid)
        self.assertEqual(self.client.get(url('finance_list', 'versements')).context['total'], income)
        self.assertEqual(self.client.get(url('finance_list', 'depenses')).context['total'], spent)
        journal = sum(sum(p.amount for p in self.client.get(url('payment_history'), query).context['page_obj'])
                      for query in ({'source': 'direct'}, {'statut': 'completed'}))
        self.assertEqual(journal, income)
        invoices = self.client.get(url('fee_invoice_list')).context['invoices']
        self.assertEqual(sum(i.paid_amount for i in invoices), billed_paid)
        statement = self.client.get(url('student_statement', self.student.pk)).context
        self.assertEqual((statement['paid'], statement['direct_total']), (billed_paid, income - billed_paid))
        self.assertEqual(sum(amount for payment, _, amount in statement['entries']
                             if payment.transaction_status == 'completed'), billed_paid)
        desk = self.client.get(self.page).context
        self.assertEqual((desk['paid'], desk['outstanding']), (billed_paid, statement['balance']))
        receipts = self.client.get(documents('receipts_list')).context
        self.assertEqual(sum(row['payment'].amount for row in receipts['rows'])
                         + sum(p.amount for p in receipts['allocations']), income)
        # Tableau de bord : les mêmes factures restent à régler.
        home = self.client.get(reverse('index_view')).context
        self.assertEqual(sum(i.total_amount - i.paid_amount for i in home['next_invoices']), statement['balance'])
        self.assertEqual(home['open_count'], sum(i.remaining_balance > 0 for i in statement['invoices']))
        # Classeurs Excel.
        self.assertEqual(self.column(self.sheet(url('finance_list', 'versements')), 'Montant (FCFA)'), income)
        self.assertEqual(self.column(self.sheet(url('finance_list', 'depenses')), 'Montant (FCFA)'), spent)
        rows = self.sheet(url('tableau_comptable'), 'Recettes')
        self.assertEqual(self.column(rows, 'Total (FCFA)'), income)
        # Reçus PDF : un reçu valide par versement valide, pour son montant exact.
        total = 0
        for payment in PaymentAllocation.objects.filter(student=self.student, transaction_status='completed'):
            total += self.receipt(url('payment_receipt_pdf', payment.pk), payment.amount)
        for payment in TuitionPayment.objects.filter(student=self.student, is_deleted=False):
            total += self.receipt(documents('receipt_pdf_from_payment', payment.pk), payment.amount)
        self.assertEqual(total, income)
        issued = IssuedFinancialDocument.objects.filter(institute=self.institute, doc_type='receipt', status='issued')
        self.assertEqual(sum(doc.amount_total for doc in issued), income)
        # La même somme en caisse que dans le journal, tout étant en espèces.
        till = board['till']
        self.assertEqual((till['expected'], till['found'], till['gap']), (income, income, 0))
        # La caissière lit les mêmes totaux que la comptabilité.
        self.play('caisse')
        hub = self.client.get(self.hub).context
        self.assertEqual((hub['total_recettes'], hub['total_depenses']), (income, spent))
        self.assertEqual(sum(row.amount for row in hub['expenses']), spent)

    def receipt(self, path, amount):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        text = ''.join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
        self.assertIn(str(int(amount)), re.sub(r'\s', '', text))
        return amount

    def test_same_total_everywhere(self):
        self.open_till(0)
        self.hub_post('record_payment', student=self.student.pk, payment_type='inscription', payment_method='especes',
                      amount=5000)
        self.invoice(30000, invoice_type='tuition')
        self.invoice(2000, invoice_type='bepc')
        for amount in ('12000', '7000'):
            self.client.post(self.page, self.form(montant=amount))
        self.hub_post('add_expense', label='Craie', amount=1500, caisse=1)
        # Écritures d'une autre école : jamais comptées.
        self.pay(self.invoice(9000, student=self.foreign, institute=self.other), 9000)
        self.direct(student=self.foreign, amount=700)
        SchoolExpense.objects.create(institute=self.other, label='Ailleurs', amount=800)
        self.check(24000, 1500, 19000)

        # Remboursement d'un règlement, puis suppression du versement direct.
        self.play('direction')
        refunded = PaymentAllocation.objects.get(amount=7000)
        self.client.post(url('payment_refund_create', refunded.pk), dict(amount=7000, reason='duplicate_payment'))
        self.play('caisse')
        self.client.post(url('caisse_rattacher'), dict(source='facture', versement=refunded.pk))
        self.check(17000, 1500, 12000)
        self.play('comptable')
        direct = TuitionPayment.objects.get(amount=5000)
        self.hub_post('soft_delete_payment', payment_id=direct.pk)
        self.play('caisse')
        self.client.post(url('caisse_rattacher'), dict(source='direct', versement=direct.pk))
        self.check(12000, 1500, 12000)
        self.play('direction')
        self.hub_post('cancel_expense', expense_id=SchoolExpense.objects.get(amount=1500).pk, reason='Erreur')
        self.check(12000, 0, 12000)

    def test_online_subsidy_and_previous_year(self):
        """L'argent en ligne et les anciennes dettes sont des recettes, la subvention de l'État reste à part."""
        old = AcademicSession.objects.create(year=self.session.year - 1, created_by=self.user)
        PreviousYearBalance.objects.create(institute=self.institute, student=self.student, ac_session=old, due=8000)
        statement = SubsidyStatement.objects.create(
            institute=self.institute, ac_session=self.session, label='1er versement', reference_date=self.today,
            carried=50000, status='closed')
        statement.movements.create(kind='payment', date=self.today, amount=50000, reference='AV-1')
        self.play('caisse')
        entry = dict(student=self.student.pk, payment_type='scolarite', payment_method='especes', ac_session=old.pk)
        self.hub_post('record_payment', amount=3000, **entry)
        bill = self.invoice(6000)
        self.pay(bill, 6000, payment_method='mobile_money')
        FeeInvoice.objects.filter(pk=bill.pk).update(status='paid')
        self.play('comptable')
        hub = self.client.get(self.hub).context
        self.assertEqual((hub['total_recettes'], hub['recettes_etat']), (9000, 50000))
        self.assertEqual(self.client.get(url('tableau_comptable')).context['total'], 9000)
        self.assertEqual(self.client.get(url('finance_list', 'versements')).context['total'], 9000)
        self.assertEqual(self.client.get(url('finance_list', 'reliquats-passes')).context['total'], 5000)
        self.assertEqual(self.client.get(self.page).context['previous'][0]['rest'], 5000)
        # Le paiement mobile n'est pas attendu dans la caisse.
        self.assertEqual(self.client.get(url('tableau_comptable')).context['till']['expected'], 3000)

    def test_reminder_claims_the_overdue_amount_only(self):
        late = self.invoice(4000, due_date=self.today - timedelta(days=3))
        self.invoice(9000, invoice_type='tuition', due_date=self.today + timedelta(days=30))
        self.client.post(self.page, self.form(montant='1500'))
        self.play('comptable')
        for _ in range(2):
            self.hub_post('send_bulk_arrears_sms')
        message = SMSMessage.objects.get()
        self.assertIn('2500 FCFA', message.body)
        overdue = self.client.get(url('fee_invoice_list'), {'status': 'overdue'}).context['invoices']
        self.assertEqual([(i.pk, i.overdue_amount) for i in overdue], [(late.pk, 2500)])

    def test_receipt_lives_as_long_as_its_payment(self):
        self.invoice(1000)
        self.client.post(self.page, self.form(montant='1000'))
        payment = PaymentAllocation.objects.get()
        self.play('chef')
        self.client.get(url('payment_receipt_pdf', payment.pk))
        document = IssuedFinancialDocument.objects.get(payment_allocation=payment)
        cancel = documents('cancel_document', document.pk)
        self.assertNotContains(self.client.get(documents('registry')), cancel)
        self.assertContains(self.client.post(cancel, follow=True), 'justifie un versement valide')
        self.assertEqual(self.client.get(url('payment_receipt_pdf', payment.pk)).status_code, 200)
        # Une panne d'envoi ne montre aucun détail technique.
        with patch('django_school_management.financial_documents.views.send_document_by_email',
                   side_effect=OSError('smtp-secret.interne')):
            page = self.client.post(documents('send_email', document.pk), dict(recipient_email='a@b.test'), follow=True)
        self.assertContains(page, 'n’a pas pu être envoyé')
        self.assertNotContains(page, 'smtp-secret')


class SalaryTests(Office):
    AMOUNT = 83085

    def setUp(self):
        super().setUp()
        self.play('comptable')
        self.client.post(url('payroll'), dict(month='2025-08', user=self.staff['prof'].pk, base=100000, bonus=5000, deductions=10000))
        self.slip = Payslip.objects.get()
        self.detail = url('payslip', self.slip.pk)

    def act(self, name, **data):
        self.play(name)
        return self.client.post(self.detail, data, follow=True)

    def test_prepare_approve_pay_by_different_people(self):
        for name in ('comptable', 'chef', 'econome'):
            self.act(name, action='approve')
        self.slip.refresh_from_db()
        self.assertIsNone(self.slip.approved_at)
        self.act('econome', action='pay', reference='AVANT')
        self.act('direction', action='approve')
        self.act('direction', action='pay', reference='DIR')
        self.act('comptable', action='pay', reference='CPT')
        self.act('econome', action='pay', reference='')
        self.assertFalse(SchoolExpense.objects.exists())
        self.act('econome', action='pay', reference='VIR-9')
        self.act('econome', action='pay', reference='VIR-10')
        self.assertEqual(SchoolExpense.objects.get().amount, self.AMOUNT)

    def test_preparer_cannot_approve_even_with_every_right(self):
        Payslip.objects.update(prepared_by=self.staff['direction'])
        self.assertContains(self.act('direction', action='approve'), 'Une autre personne habilitée')
        PayrollSettings.objects.update_or_create(institute=self.institute, defaults={'dual_control': False})
        self.act('direction', action='approve')
        self.slip.refresh_from_db()
        self.assertTrue(self.slip.approved_at)

    def test_issuing_a_payslip_pays_nobody(self):
        data = dict(action='create_payroll', employee_name='Kouadio Yao', base_salary=200000, period_year=2025,
                    period_month=9, validate_immediately='1', record_expense='1')
        self.client.post(documents('payroll_list'), data)
        entry = PayrollEntry.objects.get()
        self.assertFalse(entry.is_locked)
        validate = documents('payroll_validate', entry.pk)
        self.client.post(validate)
        self.play('direction')
        self.client.post(validate, dict(record_expense='1'))
        entry.refresh_from_db()
        self.assertEqual((entry.status, entry.linked_expense), ('validated', None))
        self.assertTrue(entry.issued_documents.filter(status='issued').exists())
        self.assertFalse(SchoolExpense.objects.exists() or SalaryPayment.objects.exists())
        self.assertEqual(self.client.post(validate, dict(action='pay', reference='R')).status_code, 403)
        self.play('econome')
        self.assertContains(self.client.get(documents('payroll_list'), {'year': 2025}), 'Constater le paiement')
        self.client.post(validate, dict(action='pay'))
        self.assertFalse(SchoolExpense.objects.exists())
        for _ in range(2):
            self.client.post(validate, dict(action='pay', reference='VIR-1'))
        entry.refresh_from_db()
        self.assertEqual(entry.status, 'paid')
        self.assertEqual(SchoolExpense.objects.get().amount, entry.net_to_pay)

    def test_salary_is_not_a_plain_expense(self):
        for name in ('caisse', 'comptable', 'direction'):
            self.play(name)
            self.assertContains(self.hub_post('add_expense', category='salaire', label='Salaire', amount=9), 'depuis la paie')
        self.assertFalse(SchoolExpense.objects.exists())

    def test_amounts_stay_confidential(self):
        self.act('direction', action='approve')
        self.act('econome', action='pay', reference='VIR-SECRETE')
        SchoolExpense.objects.create(institute=self.institute, category='salaire', label='Salaire Bamba', beneficiary='Bamba',
                                     amount=123457, expense_date=self.today, note='secret')
        root = self.staff['racine'] = self.agent('racine', 'admin')
        root.is_superuser = root.is_staff = True
        root.save()
        pages = [self.hub, url('finance_list', 'depenses'), url('finance_list', 'depenses') + '?q=Bamba', url('finance_reports'),
                 url('finance_reports') + '?report_type=cash_flow', url('payment_history'), url('recherche_globale') + '?q=Bamba',
                 url('payroll'), self.detail, url('payslip_pdf', self.slip.pk), url('archives_hub'), reverse('index_view'),
                 documents('registry'), documents('audit_log'), documents('payroll_list'), documents('hub'),
                 reverse('payroll:home'), reverse('payroll:payments')]
        for name in ('caisse', 'secretaire', 'informatique', 'prof', 'racine'):
            self.play(name)
            for path in pages:
                response = self.client.get(path, follow=True)
                text = re.sub(r'[\s\u202f\xa0]', '', response.content.decode(errors='ignore'))
                own = name == 'prof' and path == url('payslip_pdf', self.slip.pk)  # son propre bulletin
                with self.subTest(name=name, path=path):
                    self.assertNotIn('123457', text)
                    self.assertNotIn('SECRETE', text)
                    if not own:
                        self.assertNotIn(str(self.AMOUNT), text)
        self.play('caisse')
        content = self.client.get(url('finance_list', 'depenses'), {'export': 1}).content
        cells = [cell for row in openpyxl.load_workbook(BytesIO(content)).active.iter_rows(values_only=True) for cell in row]
        self.assertIn(self.AMOUNT + 123457, cells)
        self.assertNotIn(123457, cells)


class ClosedYearTests(Office):
    def setting(self, mode):
        return self.client.post(url('configuration'), dict(sector='prive', official_code='', region='', contact='',
                                                           finance_mode=mode), follow=True)

    def mode(self):
        return SchoolPolicy.objects.filter(institute=self.institute, finance_mode='closed').exists()

    def test_closing_waits_for_every_till(self):
        till = self.open_till(100)
        self.play('direction')
        self.assertContains(self.setting('closed'), 'Clôturez d’abord les caisses ouvertes')
        self.assertFalse(self.mode())
        self.client.post(url('cash_register_close', till.pk), dict(ending_balance=100))
        self.setting('closed')
        self.assertTrue(self.mode())
        self.play('informatique')
        self.setting('open')
        self.assertTrue(self.mode())
        self.play('direction')
        self.setting('open')
        self.assertFalse(self.mode())

    def test_no_entry_after_closing(self):
        bill = self.invoice(1000)
        payment, direct = self.pay(bill, 500), self.direct()
        expense = SchoolExpense.objects.create(institute=self.institute, label='Eau', amount=500)
        till = CashRegisterSession.objects.create(institute=self.institute, opened_by=self.staff['direction'], starting_balance=9)
        self.play('direction')
        data = self.form(montant='100')
        self.close_year()

        def state():
            return [list(model.objects.order_by('pk').values()) for model in (
                FeeInvoice, PaymentAllocation, TuitionPayment, SchoolExpense, CashMovement, CashRegisterSession, FeeSchedule)]

        before = state()
        for name in ('direction', 'comptable', 'econome', 'caisse'):
            self.play(name)
            for path, values in (
                (self.page, data), (self.hub, dict(action='record_payment', student=self.student.pk, amount=5)),
                (self.hub, dict(action='add_expense', label='x', amount=5)),
                (self.hub, dict(action='cancel_expense', expense_id=expense.pk, reason='x')),
                (self.hub, dict(action='adjust_invoice', invoice_id=bill.pk, amount=600, reason='x')),
                (self.hub, dict(action='soft_delete_payment', payment_id=direct.pk)),
                (url('payment_refund_create', payment.pk), dict(amount=500, reason='duplicate_payment')),
                (url('cash_register_open'), dict(session_date=self.today, starting_balance=0)),
                (url('cash_movement_create', till.pk), dict(movement_type='inflow', amount=5, description='x')),
                (url('caisse_rattacher'), dict(source='facture', versement=payment.pk)),
                (url('fee_invoice_create'), dict(student=self.student.pk)), (url('fee_schedule_create'), {}),
            ):
                with self.subTest(name=name, path=path, values=values):
                    self.client.post(path, values)
                    self.assertEqual(state(), before)
