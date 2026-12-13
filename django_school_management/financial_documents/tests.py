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
from .payroll_rules import (
    payroll_breakdown,
    get_its_calculation_details,
    CNPS_BASE_PLAFONNED,
    compute_cnps_employer,
    compute_cnps_employee,
    compute_its_tax,
    compute_cmu_employee,
)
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
        # Administrateur d'école NON-superuser : les espaces école et
        # Super-Admin sont strictement cloisonnés.
        self.admin = User.objects.create_user(
            username='admin_fin',
            email='admin@horizon.ci',
            password='Password123!',
        )
        self.admin.is_staff = True
        self.admin.approval_status = 'a'
        self.admin.requested_role = 'admin'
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
        # Test avec auto-calcul des retenues CNPS/ITS/CMU
        entry = PayrollEntry.objects.create(
            institute=self.school_a,
            employee_name='KONÉ Awa',
            employee_matricule='EMP-00042',
            job_title='Enseignante',
            period_year=2026,
            period_month=11,
            payment_date=date(2026, 11, 30),
            # Gains - ces champs déclenchent le calcul automatique
            base_salary=Decimal('220000'),
            primes=Decimal('20000'),
            indemnites=Decimal('10000'),
            # salary_advance et other_deductions restent manuels
            salary_advance=Decimal('10000'),
            cnps_employer=Decimal('20500'),
            other_employer_charges=Decimal('1500'),
            created_by=self.admin,
        )
        # Vérification du calcul automatique
        # gross_salary = 220000 + 20000 + 10000 = 250000
        self.assertEqual(entry.gross_salary, Decimal('250000'))
        self.assertEqual(entry.cnps_employee, Decimal('15750'))
        self.assertEqual(entry.its_tax, Decimal('28500'))
        self.assertEqual(entry.cmu_employee, Decimal('500'))
        self.assertEqual(entry.total_deductions, Decimal('54750'))
        self.assertEqual(entry.net_to_pay, Decimal('195250'))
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

        # Vérification QR publique : doit confirmer l'authenticité mais masquer le salaire
        # au public anonyme. La vue ne transmet plus le snapshot aux non-autorisés, donc
        # aucune donnée de salaire (même via le panneau debug local) ne doit apparaître.
        anon = Client()
        resp = anon.get(reverse('financial_documents:verify_document', args=[issued.verification_token]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Document authentique et valide')
        self.assertContains(resp, 'Protection des données confidentielles')
        self.assertNotContains(resp, '195250')
        self.assertNotContains(resp, 'net_to_pay')

    def test_views_and_customizer_live_preview(self):
        for name in ('hub', 'receipts_list', 'payroll_list', 'customizer', 'registry', 'audit_log'):
            resp = self.client.get(reverse(f'financial_documents:{name}'))
            self.assertEqual(resp.status_code, 200, f'View {name} failed')

        preview = self.client.get(reverse('financial_documents:preview_pdf') + '?type=receipt&format=A5_LANDSCAPE')
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview['Content-Type'], 'application/pdf')
        self.assertTrue(preview.content.startswith(b'%PDF-'))

    def test_post_create_payroll_ignores_client_supplied_retentions(self):
        # Un client malveillant (ou un champ readonly falsifié côté navigateur) qui
        # poste cnps_employee=999999 ne doit JAMAIS voir cette valeur enregistrée :
        # la vue ignore ces champs et le modèle recalcule à la sauvegarde.
        initial_count = PayrollEntry.objects.filter(institute=self.school_a).count()
        resp = self.client.post(reverse('financial_documents:payroll_list'), {
            'action': 'create_payroll',
            'employee_name': 'TEST POST Malveillant',
            'base_salary': '250000',
            'primes': '20000',
            'indemnites': '10000',
            'cnps_employee': '999999',
            'its_tax': '999999',
            'cmu_employee': '999999',
        })
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            PayrollEntry.objects.filter(institute=self.school_a).count(),
            initial_count + 1,
        )
        entry = PayrollEntry.objects.filter(
            institute=self.school_a, employee_name='TEST POST Malveillant'
        ).latest('pk')
        # Valeurs auto-calculées, pas celles postées par le client.
        self.assertEqual(entry.base_salary, Decimal('250000'))
        self.assertEqual(entry.cnps_employee, Decimal('17640'))
        self.assertEqual(entry.its_tax, Decimal('34800'))
        self.assertEqual(entry.cmu_employee, Decimal('500'))
        self.assertEqual(entry.total_deductions, Decimal('52940'))
        self.assertEqual(entry.net_to_pay, Decimal('227060'))

    def test_advanced_payroll_uses_browser_rules(self):
        response = self.client.get(reverse('financial_documents:payroll_list'))
        self.assertContains(response, 'id="payroll-rules"', count=1)
        self.assertEqual(response.context['payroll_rules']['maximum'], 3375000)

    def test_invalid_amounts_do_not_create_payroll(self):
        for values in ({'primes': '-1'}, {'overtime_amount': 'NaN'}, {'indemnites': '1.5'},
                       {'salary_advance': '300000'}, {'base_salary': '10000000000'}):
            with self.subTest(values=values):
                self.client.post(reverse('financial_documents:payroll_list'), {
                    'action': 'create_payroll', 'employee_name': 'Test', 'base_salary': '250000', **values,
                })
                self.assertFalse(PayrollEntry.objects.filter(employee_name='Test').exists())


class PayrollRulesCalculationTests(TestCase):
    """Tests des calculs automatiques CNPS, ITS et CMU."""

    def setUp(self):
        self.school = InstituteProfile.objects.create(
            name='École Test CNPS',
            school_code='ETC01',
            active=True,
        )

    def test_cnps_employee_base_floor_ceiling_and_rounding(self):
        for salary, expected in ((-1, 0), (0, 0), (10000, 4725), (75000, 4725),
                                 (100500, 6332), (600000, 37800), (3375000, 212625),
                                 (5000000, 212625)):
            with self.subTest(salary=salary):
                self.assertEqual(compute_cnps_employee(salary), expected)
        self.assertEqual(CNPS_BASE_PLAFONNED, 3375000)
        self.assertEqual(compute_cnps_employee(200000, 50000), 15750)
        self.assertEqual(compute_cnps_employer(200000, 50000)['amount'], 19250)
        self.assertEqual(compute_cnps_employer(-1)['amount'], 0)

    def test_its_tax_bracketing_all_zones(self):
        for salary, expected in (
            (-1, 0), (0, 0), (75000, 0), (75010, 2), (240000, 26400),
            (240050, 26411), (800000, 144000), (800100, 144024),
            (2400000, 528000), (2400100, 528028), (8000000, 2096000), (8000100, 2096032),
        ):
            with self.subTest(salary=salary):
                self.assertEqual(compute_its_tax(salary), expected)
                details = get_its_calculation_details(salary)
                self.assertEqual(sum(row['impot'] for row in details['brackets']), expected)

    def test_gross_includes_benefit_which_is_not_paid_twice(self):
        data = payroll_breakdown(200000, 10000, 20000, 10000, 10000, 10000, 5000)
        self.assertEqual(data['taxable_salary'], 250000)
        self.assertEqual(data['cnps_base'], 250000)
        self.assertEqual(data['total_deductions'], 59750)
        self.assertEqual(data['net_to_pay'], 180250)
        self.assertEqual(compute_cmu_employee(), 500)
        entry = PayrollEntry(base_salary=200000, primes=10000, indemnites=20000,
                             overtime_amount=10000, benefits_in_kind=10000,
                             salary_advance=10000, other_deductions=5000)
        entry.recompute_totals()
        self.assertEqual(entry.net_to_pay, 180250)
        self.assertEqual(entry.gross_salary, 250000)

    def test_payroll_entry_zero_salary(self):
        entry = PayrollEntry(base_salary=0)
        entry.recompute_totals()
        self.assertEqual(entry.cnps_employee, 0)
        self.assertEqual(entry.its_tax, 0)
        self.assertEqual(entry.cmu_employee, 500)
        self.assertEqual(entry.net_to_pay, 0)

    def test_locked_entry_keeps_historical_values_on_status_change(self):
        entry = PayrollEntry.objects.create(
            institute=self.school, employee_name='Archive', period_year=2025, period_month=3,
            base_salary=100000, is_locked=True,
        )
        PayrollEntry.objects.filter(pk=entry.pk).update(its_tax=0, cmu_employee=1000, net_to_pay=92700)
        entry.refresh_from_db()
        entry.status = PayrollEntry.STATUS_PAID
        entry.save(update_fields=['status'])
        self.assertEqual((entry.its_tax, entry.cmu_employee, entry.net_to_pay), (0, 1000, 92700))
        entry.refresh_from_db()
        self.assertEqual(entry.net_to_pay, 92700)

    def test_payroll_entry_save_overrides_stale_retentions(self):
        """save() doit recalculer CNPS/ITS/CMU même si des valeurs périmées traînent."""
        from .models import PayrollEntry

        entry = PayrollEntry.objects.create(
            institute=self.school,
            employee_name='TEST Valeurs périmées',
            period_year=2026,
            period_month=12,
            base_salary=Decimal('250000'),
            primes=Decimal('0'),
        )
        self.assertEqual(entry.cnps_employee, Decimal('15750'))
        self.assertEqual(entry.its_tax, Decimal('28500'))

        # Mutation directe (comme une modification en base ou un import) puis save()
        entry.base_salary = Decimal('600000')
        entry.cnps_employee = Decimal('999999')   # valeur périmée/falsifiée
        entry.its_tax = Decimal('888888')
        entry.cmu_employee = Decimal('777777')
        entry.save()

        entry.refresh_from_db()
        self.assertEqual(entry.cnps_employee, Decimal('37800'))
        self.assertEqual(entry.its_tax, Decimal('102000'))
        self.assertEqual(entry.cmu_employee, Decimal('500'))

    def test_recompute_totals_without_auto_compute(self):
        """Test que recompute_totals peut être appelé sans auto-calcul."""
        from .models import PayrollEntry

        entry = PayrollEntry(
            institute=self.school,
            employee_name='TEST Sans auto-calcul',
        )
        entry.base_salary = Decimal('200000')
        entry.primes = Decimal('10000')
        entry.indemnites = Decimal('5000')
        entry.cnps_employee = Decimal('10000')  # Valeur manuelle
        entry.its_tax = Decimal('5000')  # Valeur manuelle
        entry.cmu_employee = Decimal('0')  # CMU désactivée manuellement

        # Calcul sans auto-calcul (conserver les valeurs manuelles)
        entry.recompute_totals(auto_compute_retentions=False)

        self.assertEqual(entry.gross_salary, Decimal('215000'))
        self.assertEqual(entry.cnps_employee, Decimal('10000'))
        self.assertEqual(entry.its_tax, Decimal('5000'))
        self.assertEqual(entry.cmu_employee, Decimal('0'))
        self.assertEqual(entry.total_deductions, Decimal('15000'))
