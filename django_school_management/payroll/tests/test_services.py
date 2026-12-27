import io
from datetime import date, time
from decimal import Decimal as D
from unittest.mock import patch

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import Sum
from django.test import TestCase
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader

from django_school_management.financial_documents.models import IssuedFinancialDocument, PayrollEntry
from django_school_management.financial_documents.payslip_formats import PAYSLIP_FORMATS
from django_school_management.financial_documents.services import render_issued_document_pdf
from django_school_management.payroll import crypto
from django_school_management.payroll.models import (
    Declaration, JournalEntry, JournalItem, MonthlyVariable, PayrollAudit, PayrollLine, PayrollRun, PayslipNotice,
    RegulatoryScale, Rubric, SalaryPayment, SalaryProfile, StaffContract, StaffDeduction, StaffFile, StaffRubric,
)
from django_school_management.payroll.services import (
    declarations, excel, ledger, notices, payments, reports, runs, salaries, setup, variables,
)
from django_school_management.school_modules.models import SchoolExpense
from django_school_management.school_modules.personnel_models import Payslip, StaffDay
from .base import MONTH, PayrollFixture, account


class RunTest(PayrollFixture, TestCase):
    def test_provisional_until_scales_are_validated(self):
        self.person()
        run = runs.control(self.computed(), self.accountant)
        with self.assertRaisesMessage(ValidationError, 'barème non validé'):
            runs.approve(run, self.boss)
        self.assertFalse(PayrollEntry.objects.exists())

    def test_full_cycle_and_accounting_balance(self):
        self.validate_scales()
        staff = self.person()
        rubric = Rubric.objects.get(institute=self.school, code='AN_LOG')
        StaffRubric.objects.create(institute=self.school, staff=staff, rubric=rubric, amount=30000, start=MONTH, status='approved')
        run = self.issued()
        line = run.lines.get()
        self.assertEqual((run.status, line.status, line.entry.status), ('issued', 'issued', 'validated'))
        self.assertEqual(line.gross, 230000)
        document = IssuedFinancialDocument.objects.get(payroll_entry=line.entry)
        self.assertTrue(document.verify_integrity())
        self.assertEqual(document.snapshot_data['net_to_pay'], int(line.net))
        entry = JournalEntry.objects.get(run=run)
        sums = entry.items.aggregate(d=Sum('debit'), c=Sum('credit'))
        self.assertEqual(sums['d'], sums['c'])
        self.assertEqual(entry.items.get(account='4220').credit, line.net)
        self.assertFalse(SchoolExpense.objects.exists())  # émettre n’est pas payer

    def test_a_blocked_file_does_not_stop_the_others(self):
        self.validate_scales()
        self.person(1)
        bad = self.person(2)
        bad.contracts.all().delete()
        bad.salaries.all().delete()
        run = self.issued()
        self.assertEqual(run.lines.get(staff=bad).status, 'blocked')
        self.assertEqual(run.lines.filter(status='issued').count(), 1)
        self.assertEqual(set(run.lines.get(staff=bad).anomalies.filter(severity='blocking').values_list('code', flat=True)),
                         {'contract_missing', 'salary_missing'})
        StaffContract.objects.create(institute=self.school, staff=bad, kind='cdi', start=MONTH)
        self.salary(bad, 150000, MONTH)
        extra = runs.complement(run, self.accountant)
        self.drain(extra)
        runs.approve(runs.control(extra, self.accountant), self.boss)
        self.drain(runs.begin_issue(extra, self.boss), True)
        self.assertEqual(PayrollEntry.objects.count(), 2)
        with self.assertRaises(ValidationError):
            runs.complement(run, self.accountant)

    def test_resume_and_double_processing(self):
        self.validate_scales()
        for i in range(7):
            self.person(i)
        run = runs.start(self.school, MONTH, self.accountant)
        runs.compute_batch(run, self.accountant, 3)
        self.assertEqual(run.lines.filter(status='pending').count(), 4)
        self.assertEqual(runs.start(self.school, MONTH, self.accountant).pk, run.pk)
        self.assertEqual(run.lines.filter(status='pending').count(), 4)  # reprise, pas de recalcul complet
        self.drain(run)
        runs.approve(runs.control(run, self.accountant), self.boss)
        runs.begin_issue(run, self.boss)
        runs.issue_batch(run, self.boss, 3)
        runs.begin_issue(run, self.boss)
        self.drain(run, True)
        runs.issue_batch(run, self.boss)
        self.assertEqual(PayrollEntry.objects.count(), 7)
        self.assertEqual(JournalEntry.objects.count(), 7)
        self.assertEqual(len(set(IssuedFinancialDocument.objects.values_list('document_number', flat=True))), 7)
        with self.assertRaises(ValidationError):
            runs.start(self.school, MONTH, self.accountant)

    def test_failure_during_issue_leaves_nothing_half_done(self):
        self.validate_scales()
        self.person()
        run = runs.begin_issue(self.approved(), self.boss)
        with patch('django_school_management.payroll.services.runs.ledger.post_payroll', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                runs.issue_batch(run, self.boss)
        self.assertFalse(PayrollEntry.objects.exists() or IssuedFinancialDocument.objects.exists())
        self.drain(run, True)
        self.assertEqual(PayrollEntry.objects.count(), 1)

    def test_existing_individual_payslip_is_not_duplicated(self):
        self.validate_scales()
        staff = self.person(user=self.cashier)
        Payslip.objects.create(institute=self.school, user=self.cashier, employee_name='X', month=MONTH, base=1)
        run = self.computed()
        self.assertTrue(run.lines.get(staff=staff).anomalies.filter(code='duplicate', severity='blocking').exists())

    def test_change_after_calculation_blocks_approval(self):
        self.validate_scales()
        staff = self.person()
        run = runs.control(self.computed(), self.accountant)
        StaffRubric.objects.create(institute=self.school, staff=staff, rubric=Rubric.objects.get(institute=self.school, code='TRANS'),
                                   amount=1000, start=MONTH, status='approved')
        with self.assertRaisesMessage(ValidationError, 'ont changé'):
            runs.approve(run, self.boss)

    def test_dual_control(self):
        self.validate_scales()
        self.person()
        run = runs.control(self.computed(), self.boss)
        with self.assertRaisesMessage(ValidationError, 'Double contrôle'):
            runs.approve(run, self.boss)

    def test_correction_replaces_without_deleting(self):
        self.validate_scales()
        staff = self.person()
        StaffDeduction.objects.create(institute=self.school, staff=staff, kind='advance', total=20000, monthly=20000, start=MONTH,
                                      reason='Avance', status='approved')
        run = self.issued()
        old = run.lines.get()
        self.assertEqual(StaffDeduction.objects.get().status, 'settled')
        self.assertEqual(old.advances, 20000)
        fix = runs.correct(old, self.accountant, 'Prime oubliée')
        MonthlyVariable.objects.create(institute=self.school, staff=staff, period=MONTH, kind='arrears', value=5000, note='x',
                                       status='validated')
        self.drain(fix)
        runs.approve(runs.control(fix, self.accountant), self.boss)
        self.drain(runs.begin_issue(fix, self.boss), True)
        old.refresh_from_db()
        new = fix.lines.get()
        self.assertEqual((old.status, old.entry.status, new.gross), ('replaced', 'cancelled', 205000))
        self.assertEqual(IssuedFinancialDocument.objects.filter(status='superseded').count(), 1)
        self.assertEqual(new.advances, 20000)
        self.assertEqual(StaffDeduction.objects.get().repaid, 20000)
        dues = JournalItem.objects.filter(account='4220').aggregate(d=Sum('debit'), c=Sum('credit'))
        self.assertEqual(dues['c'] - dues['d'], new.net)
        self.assertEqual(sum(r['closing'] for r in ledger.balance(self.school, date(2026, 1, 1), date(2027, 1, 1))), 0)
        self.assertEqual(reports.year_totals(self.school, 2026)[9]['count'], 1)

    def test_loan_stops_when_settled(self):
        self.validate_scales()
        staff = self.person()
        StaffDeduction.objects.create(institute=self.school, staff=staff, kind='loan', total=25000, monthly=10000, installments=3,
                                      start=MONTH, reason='Prêt', status='approved')
        taken = [int(self.issued(date(2026, m, 1)).lines.get().advances) for m in (9, 10, 11, 12)]
        self.assertEqual(taken, [10000, 10000, 5000, 0])

    def test_proposed_family_reduction(self):
        self.validate_scales()
        self.person(marital_status='married', children=1, tax_parts=D('2.5'), tax_parts_justified=True)
        line = self.issued().lines.get()
        self.assertEqual(line.result['totals']['tax'], 20000 - 16500)
        self.assertFalse(line.anomalies.filter(code='parts_unusual').exists())

    def test_scale_change_during_the_year(self):
        self.validate_scales()
        self.person()
        new = RegulatoryScale.objects.create(
            institute=self.school, code='CMU', version=2, label='CMU', kind='contribution', valid_from=date(2026, 10, 1),
            parameters={'employee_fixed': 1000, 'employer_fixed': 1000}, source='https://exemple.test/', legal_reference='Test')
        setup.validate_scale(new, self.accountant, 'Expert', 'Avis')
        september, october = self.issued(), self.issued(date(2026, 10, 1))
        self.assertEqual(september.lines.get().result['totals']['cmu_employee'], 500)
        self.assertEqual(october.lines.get().result['totals']['cmu_employee'], 1000)
        new.parameters = {'employee_fixed': 1}
        with self.assertRaises(ValidationError):
            new.save()

    def test_missing_scale(self):
        self.validate_scales()
        RegulatoryScale.objects.filter(code='CNPS_AT').update(valid_to=date(2026, 8, 31))
        self.person()
        run = runs.control(self.computed(), self.accountant)
        with self.assertRaisesMessage(ValidationError, 'aucun barème applicable'):
            runs.approve(run, self.boss)

    def test_contracts_and_double_benefit(self):
        self.validate_scales()
        ended = self.person(1)
        ended.contracts.update(end=date(2026, 9, 15))
        twice = self.person(2)
        for code in ('LOG', 'AN_LOG'):
            StaffRubric.objects.create(institute=self.school, staff=twice, rubric=Rubric.objects.get(institute=self.school, code=code),
                                       amount=10000, start=MONTH, status='approved')
        run = self.computed()
        self.assertEqual(run.lines.get(staff=ended).gross, 100000)
        self.assertTrue(run.lines.get(staff=twice).anomalies.filter(code='benefit_paid_twice').exists())
        StaffContract.objects.create(institute=self.school, staff=ended, kind='cdd', start=date(2026, 9, 16), end=date(2027, 1, 1))
        overlap = StaffContract(institute=self.school, staff=ended, kind='cdi', start=date(2026, 9, 1))
        self.assertRaises(ValidationError, overlap.full_clean)
        self.assertEqual(self.computed().lines.get(staff=ended).gross, 200000)

    def test_all_pdf_formats(self):
        self.validate_scales()
        self.person()
        document = IssuedFinancialDocument.objects.get(payroll_entry=self.issued().lines.get().entry)
        for fmt, _ in PAYSLIP_FORMATS:
            with self.subTest(fmt):
                reader = PdfReader(io.BytesIO(render_issued_document_pdf(document, paper_format=fmt)))
                width, height = reader.pages[0].mediabox.width, reader.pages[0].mediabox.height
                self.assertEqual(width > height, 'LANDSCAPE' in fmt)
                self.assertAlmostEqual(float(max(width, height)), 595 if 'A5' in fmt else 842, delta=1)
                text = ''.join(p.extract_text() for p in reader.pages)
                self.assertIn('AGENT 0001', text)
                self.assertIn('CNPS', text)


class MoneyTest(PayrollFixture, TestCase):
    def setUp(self):
        self.validate_scales()
        self.staff = self.person()
        self.run_ = self.issued()
        self.line = self.run_.lines.get()

    def test_partial_payment_then_balance(self):
        first = payments.prepare(self.run_, 'especes', self.accountant, [self.line.pk], {self.line.pk: 50000})
        payment = first.payments.get()
        with self.assertRaises(ValidationError):
            payments.confirm(payment, self.cashier, 'R1', MONTH)
        with self.assertRaises(ValidationError):
            payments.prepare(self.run_, 'especes', self.accountant)
        with self.assertRaisesMessage(ValidationError, 'Double contrôle'):
            payments.authorize(first, self.accountant)
        payments.authorize(first, self.boss)
        payments.confirm(payment, self.cashier, 'R1', MONTH)
        with self.assertRaises(ValidationError):
            payments.confirm(payment, self.cashier, 'R1', MONTH)
        self.line.refresh_from_db()
        self.assertEqual((self.line.paid, self.line.entry.status), (50000, 'validated'))
        second = payments.authorize(payments.prepare(self.run_, 'especes', self.accountant), self.boss)
        payments.confirm(second.payments.get(), self.cashier, 'R2', MONTH)
        self.line.refresh_from_db()
        self.line.entry.refresh_from_db()
        self.assertEqual((self.line.due, self.line.entry.status), (0, 'paid'))
        self.assertEqual(SchoolExpense.objects.aggregate(s=Sum('amount'))['s'], self.line.net)
        closing = {r['account']: r['closing'] for r in ledger.balance(self.school, date(2026, 1, 1), date(2027, 1, 1))}
        self.assertEqual(closing['4220'], 0)
        with self.assertRaises(ValidationError):
            runs.correct(self.line, self.accountant, 'Trop tard')

    def test_failed_payment_can_be_retried(self):
        batch = payments.authorize(payments.prepare(self.run_, 'especes', self.accountant), self.boss)
        payments.fail(batch.payments.get(), self.cashier, 'Absent')
        self.line.refresh_from_db()
        self.assertEqual(self.line.paid, 0)
        self.assertEqual(payments.prepare(self.run_, 'especes', self.accountant).payments.count(), 1)

    def test_statement_matching(self):
        batch = payments.authorize(payments.prepare(self.run_, 'especes', self.accountant), self.boss)
        payments.confirm(batch.payments.get(), self.cashier, 'VIR-77', MONTH)
        wrong = SimpleUploadedFile('r.csv', b'date;ref;montant\n01/10;VIR-77;12\n')
        self.assertEqual(payments.match_statement(batch, wrong, self.cashier, MONTH)['matched'], 0)
        good = SimpleUploadedFile('r.csv', f'date;ref;montant\n01/10;VIR-77;-{int(self.line.net)},00\n'.encode())
        self.assertEqual(payments.match_statement(batch, good, self.cashier, MONTH)['matched'], 1)
        self.assertTrue(SalaryPayment.objects.get().reconciled_on)

    def test_declarations_are_never_filed_without_proof(self):
        declarations.prepare(self.school, MONTH, self.accountant)
        item = Declaration.objects.get(code='CNPS_RET')
        self.assertEqual((item.employee_amount, item.employer_amount), (12600, 15400))
        for reference in ('', ' '):
            with self.assertRaises(ValidationError):
                declarations.file(item, self.accountant, reference, MONTH)
        with self.assertRaises(ValidationError):
            declarations.settle(item, self.accountant, 'P', 'virement', MONTH)
        declarations.file(item, self.accountant, 'DEP-1', MONTH)
        declarations.settle(item, self.accountant, 'PAY-1', 'virement', MONTH)
        item.refresh_from_db()
        self.assertEqual(item.status, 'paid')
        self.assertEqual(sum(r['closing'] for r in ledger.balance(self.school, date(2026, 1, 1), date(2027, 1, 1))), 0)

    def test_states_match_payslips(self):
        for name, (_, method) in reports.STATES.items():
            headers, rows = method(self.school, MONTH, MONTH)
            with self.subTest(name):
                self.assertTrue(rows)
                self.assertTrue(all(len(r) == len(headers) for r in rows))
        headers, rows = reports.book(self.school, MONTH, MONTH)
        self.assertEqual(rows[-1][headers.index('Net')], int(self.line.net))

    def test_notices_hide_amounts_and_are_not_repeated(self):
        StaffFile.objects.filter(pk=self.staff.pk).update(email='agent@ecole.test', phone='')
        for _ in range(2):
            notices.queue(self.run_, ['email', 'sms', 'internal'])
            notices.deliver(self.run_)
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn(str(int(self.line.net)), mail.outbox[0].body)
        self.assertFalse(any(c.isdigit() for c in notices.SMS + notices.TEXT))
        states = dict(PayslipNotice.objects.values_list('channel', 'status'))
        self.assertEqual(states, {'email': 'sent', 'sms': 'missing', 'internal': 'missing'})

    def test_ledger_and_audit_are_immutable(self):
        entry, trace = JournalEntry.objects.first(), PayrollAudit.objects.first()
        for obj in (entry, trace):
            self.assertRaises(ValidationError, obj.save)
            self.assertRaises(ValidationError, obj.delete)
        self.assertEqual(ledger.post_payroll(self.line, self.boss).pk, entry.pk)


class ConfigurationTest(PayrollFixture, TestCase):
    def test_versions_and_approval(self):
        staff = self.person()
        new = salaries.new_version(staff, self.accountant, date(2026, 10, 1), 'Augmentation', base_salary=D(250000))
        new.save()
        with self.assertRaisesMessage(ValidationError, 'Double contrôle'):
            salaries.decide(new, self.accountant, True)
        salaries.decide(new, self.boss, True)
        self.assertEqual(staff.salaries.count(), 2)
        self.assertEqual(self.computed().lines.get().gross, 200000)
        self.assertEqual(self.computed(date(2026, 10, 1)).lines.get().gross, 250000)
        old = staff.salaries.last()
        old.base_salary = 1
        self.assertRaises(ValidationError, old.save)

    def test_past_salary_is_locked_by_issued_payslip(self):
        self.validate_scales()
        staff = self.person()
        self.issued()
        late = salaries.new_version(staff, self.accountant, MONTH, 'Rétroactif', base_salary=D(1000000))
        late.save()
        with self.assertRaisesMessage(ValidationError, 'bulletin définitif'):
            salaries.decide(late, self.boss, True)

    def test_collective_grid_is_all_or_nothing(self):
        self.person(1), self.person(2)
        rows = [{'matricule': 'M0001', 'base_salary': '260 000', 'transport': '30000'}, {'matricule': 'INCONNU', 'base_salary': '1'}]
        preview = salaries.apply_grid(self.school, self.accountant, rows, MONTH, 'Test', commit=False)
        self.assertEqual(preview['errors'], 1)
        self.assertEqual(preview['rows'][0]['gross'], 290000)
        with self.assertRaises(ValidationError):
            salaries.apply_grid(self.school, self.accountant, rows, MONTH, 'Test', commit=True)
        self.assertFalse(SalaryProfile.objects.filter(status='draft').exists())
        salaries.apply_grid(self.school, self.accountant, rows[:1], MONTH, 'Test', commit=True)
        self.assertEqual(SalaryProfile.objects.get(status='draft').base_salary, 260000)
        self.assertEqual(StaffRubric.objects.get(status='draft').amount, 30000)

    def test_bulk_raise(self):
        people = [self.person(i, 100000 * i) for i in (1, 2)]
        salaries.bulk_raise(self.school, self.accountant, people, D(5), D(0), date(2026, 10, 1), 'Accord')
        self.assertEqual(sorted(SalaryProfile.objects.filter(status='draft').values_list('base_salary', flat=True)), [105000, 210000])

    def test_sanctions_are_refused(self):
        item = StaffDeduction(institute=self.school, staff=self.person(), kind='other', total=1, monthly=1, start=MONTH,
                              reason='Amende pour retard', legal_basis='x')
        self.assertRaises(ValidationError, item.full_clean)

    def test_attendance_and_timetable(self):
        from django_school_management.academics.models import Department, Semester, Subject
        from django_school_management.school_modules.models import TimetableSlot
        from django_school_management.teachers.models import Designation, Teacher
        teacher = Teacher.objects.create(employee_id='T1', name='Prof', designation=Designation.objects.create(title='P'), mobile='07',
                                         email='t@t.ci', institute=self.school, created_by=self.boss)
        staff = self.person(teacher=teacher, user=self.cashier, profile={'mode': 'hourly', 'course_rate': 2000}, salary=0)
        department = Department.objects.create(name='6e', short_name='6', code=1, institute=self.school, created_by=self.boss)
        subject = Subject.objects.create(name='M', subject_code=1, instructor=teacher, theory_marks=1, practical_marks=0, created_by=self.boss)
        Semester.objects.create(number=1, guide=teacher, created_by=self.boss)
        TimetableSlot.objects.create(teacher=teacher, department=department, subject=subject,
                                     day_of_week=1, start_time=time(8), end_time=time(10))
        StaffDay.objects.create(institute=self.school, user=self.cashier, date=date(2026, 9, 7), status='absent')
        StaffDay.objects.create(institute=self.school, user=self.cashier, date=date(2026, 9, 8), status='present')
        variables.collect(self.school, MONTH, self.boss)
        found = {v.kind: (v.value, v.status) for v in MonthlyVariable.objects.filter(staff=staff)}
        self.assertEqual(found, {'days': (1, 'draft'), 'course': (6, 'draft')})  # 4 lundis, un jour absent ; jamais de retenue
        self.assertEqual(self.computed().lines.get().status, 'blocked')
        items = MonthlyVariable.objects.filter(staff=staff)
        self.assertEqual(variables.decide(items, self.boss, {'hours'}, True), 1)
        self.assertEqual(variables.decide(items, self.boss, {'staff'}, True), 1)
        self.assertEqual(self.computed().lines.get().gross, 12000)
        self.assertEqual(variables.collect(self.school, MONTH, self.boss), 0)

    def test_secrets_are_encrypted(self):
        profile = self.salary(self.person(), 1000, date(2026, 12, 1), bank_account_secret=crypto.encrypt('CI0012345678'))
        self.assertNotIn('CI0012345678', profile.bank_account_secret)
        self.assertEqual(profile.bank_account, 'CI0012345678')
        self.assertEqual(crypto.mask(profile.bank_account), '•••• 5678')
        with self.settings(PAYROLL_ENCRYPTION_KEYS='nouvelle'):
            self.assertEqual(profile.bank_account, 'CI0012345678')

    def test_existing_staff_is_reused(self):
        self.assertEqual(setup.sync_staff(self.school, self.boss), 3)
        self.assertEqual(setup.sync_staff(self.school, self.boss), 0)


class ExcelTest(PayrollFixture, TestCase):
    def file(self, **sheets):
        book = load_workbook(io.BytesIO(excel.template(self.school)))
        for title, rows in sheets.items():
            sheet = book[title.replace('_', ' ')]
            sheet.delete_rows(2, sheet.max_row)
            for row in rows:
                sheet.append(row)
        out = io.BytesIO()
        book.save(out)
        return SimpleUploadedFile('paie.xlsx', out.getvalue())

    def test_template(self):
        self.person()
        book = load_workbook(io.BytesIO(excel.template(self.school)))
        self.assertEqual(len(book.sheetnames), 12)
        self.assertEqual(book['Personnel']['A2'].value, 'M0001')

    def test_round_trip_of_the_untouched_template(self):
        self.person()
        upload = SimpleUploadedFile('m.xlsx', excel.template(self.school))
        self.assertEqual(excel.preview(self.school, self.accountant, upload).errors, [])

    def test_import_is_previewed_then_applied(self):
        staff = self.person()
        upload = self.file(
            Salaires_de_base=[['M0001', '', date(2026, 10, 1), 'Fixe mensuelle', 260000, *[None] * 7, 'Révision']],
            Informations_de_paiement=[['M0001', '', '01/10/2026', 'Virement bancaire', 'NSIA', 'CI99887766']],
            Primes_et_indemnités=[['M0001', '', 'TRANS', 30000, None, '01/10/2026']],
            Avances_et_prêts=[['M0001', '', 'Prêt au personnel', 60000, 20000, 3, '01/10/2026', 'Prêt']],
            Variables_mensuelles=[['M0001', '', '01/09/2026', 'Retards (minutes, information)', 20]])
        item = excel.preview(self.school, self.accountant, upload)
        self.assertEqual(item.errors, [])
        self.assertEqual(staff.salaries.count(), 1)
        self.assertNotIn('CI99887766', item.payload_secret)
        excel.apply(item, self.accountant)
        draft = staff.salaries.get(status='draft')
        self.assertEqual((draft.base_salary, draft.payment_method, draft.bank_account), (260000, 'virement', 'CI99887766'))
        self.assertEqual(staff.rubrics.get().status, 'draft')
        self.assertEqual(staff.deductions.get().total, 60000)
        with self.assertRaises(ValidationError):
            excel.apply(item, self.accountant)

    def test_errors_give_the_line_and_nothing_is_saved(self):
        self.person()
        row = ['M0001', '', '01/10/2026', 'Fixe mensuelle', 260000, *[None] * 7, 'Révision']
        upload = self.file(Salaires_de_base=[row, row, ['X9', *row[1:]], ['M0001', '', 'demain', 'Fixe mensuelle', 'abc', *[None] * 7, 'R']])
        item = excel.preview(self.school, self.accountant, upload)
        self.assertEqual({e['line'] for e in item.errors}, {3, 4, 5})
        with self.assertRaises(ValidationError):
            excel.apply(item, self.accountant)
        self.assertEqual((StaffFile.objects.count(), SalaryProfile.objects.count()), (1, 1))

    def test_csv(self):
        self.person()
        text = 'Matricule;Date d’effet;Mode;Salaire de base;Motif\nM0001;01/10/2026;Fixe mensuelle;300 000;Révision\n'
        item = excel.preview(self.school, self.accountant, SimpleUploadedFile('s.csv', text.encode()))
        self.assertEqual(item.errors, [])

    def test_unreadable_file(self):
        for upload in (SimpleUploadedFile('x.xlsx', b'nope'), SimpleUploadedFile('x.xlsx', self.blank())):
            with self.assertRaises(ValidationError):
                excel.preview(self.school, self.accountant, upload)

    def blank(self):
        out = io.BytesIO()
        Workbook().save(out)
        return out.getvalue()


class VolumeTest(PayrollFixture, TestCase):
    """Émission de 50 à 1 000 bulletins par lots."""

    def generate(self, count):
        self.validate_scales()
        staff = StaffFile.objects.bulk_create([StaffFile(
            institute=self.school, matricule=f'V{i:05d}', last_name=f'NOM {i:05d}', cnps_number=str(i), category='A',
            marital_status='single', hire_date=date(2024, 1, 1)) for i in range(count)])
        StaffContract.objects.bulk_create([StaffContract(institute=self.school, staff=s, kind='cdi', start=date(2024, 1, 1)) for s in staff])
        SalaryProfile.objects.bulk_create([SalaryProfile(
            institute=self.school, staff=s, effective_from=date(2024, 1, 1), base_salary=100000 + i * 100, status='approved',
            reason='T', payment_method='especes') for i, s in enumerate(staff)])
        run = self.issued()
        self.assertEqual(run.lines.filter(status='issued').count(), count)
        self.assertEqual(IssuedFinancialDocument.objects.values('document_number').distinct().count(), count)
        sums = JournalItem.objects.aggregate(d=Sum('debit'), c=Sum('credit'))
        self.assertEqual(sums['d'], sums['c'])
        self.assertEqual(PayrollLine.objects.aggregate(n=Sum('net'))['n'], JournalItem.objects.filter(account='4220').aggregate(n=Sum('credit'))['n'])

    def test_50(self):
        self.generate(50)

    def test_500(self):
        self.generate(500)

    def test_1000(self):
        self.generate(1000)

    def test_batch_queries_do_not_grow_with_staff(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for i in range(12):
            self.person(i)
        counts = []
        for limit in (2, 10):
            run = runs.start(self.school, MONTH, self.accountant)
            with CaptureQueriesContext(connection, ) as queries:
                runs.compute_batch(run, self.accountant, limit)
            counts.append(len(queries))
            PayrollRun.objects.all().delete()
        self.assertLessEqual((counts[1] - counts[0]) / 8, 6)  # seulement les écritures propres à chaque ligne


class IsolationTest(PayrollFixture, TestCase):
    def test_two_schools_do_not_mix(self):
        from django_school_management.institute.models import InstituteProfile
        other = InstituteProfile.objects.create(name='Autre', school_code='PAY002', active=True, onboarding_completed=True)
        setup.initialize(other, account('autre', 'comptable', other))
        self.person(1)
        stranger = self.person(1, school=other)
        self.assertEqual(self.computed().lines.count(), 1)
        report = salaries.apply_grid(self.school, self.accountant, [{'matricule': stranger.matricule, 'base_salary': '1000000'}], MONTH, 'x', commit=True)
        self.assertEqual(report['errors'], 0)
        self.assertFalse(stranger.salaries.filter(status='draft').exists())
        self.assertFalse(reports.year_totals(other, 2026))
