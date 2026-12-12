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
    CNPS_EMPLOYEE_RATE,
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
            # Retenues - auto-calcées: CNPS=6.3% de 220k=13 860, ITS=brètement calculé, CMU=1 000
            # salary_advance et other_deductions restent manuels
            salary_advance=Decimal('10000'),
            cnps_employer=Decimal('20500'),
            other_employer_charges=Decimal('1500'),
            created_by=self.admin,
        )
        # Vérification du calcul automatique
        # gross_salary = 220000 + 20000 + 10000 = 250000
        self.assertEqual(entry.gross_salary, Decimal('250000'))
        # CNPS salarié = 6.3% de 220000 = 13860 (base = salaire de base seul, plafond 300k)
        self.assertEqual(entry.cnps_employee, Decimal('13860'))
        # ITS sur salaire brut 250000: 150000*0% + (250000-150000)*10% = 10000
        self.assertEqual(entry.its_tax, Decimal('10000'))
        # CMU = 1000 forfaitaire
        self.assertEqual(entry.cmu_employee, Decimal('1000'))
        # total_deductions = 13860 + 10000 + 1000 + 10000 = 34860
        self.assertEqual(entry.total_deductions, Decimal('34860'))
        # net_to_pay = 250000 - 34860 = 215140
        self.assertEqual(entry.net_to_pay, Decimal('215140'))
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
        self.assertNotContains(resp, '215140')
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
        # la vue force 0 puis le modèle recalcule à la sauvegarde.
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
        # gross = 280000 ; CNPS = 6.3% de 250000 = 15 750
        self.assertEqual(entry.cnps_employee, Decimal('15750'))
        # ITS sur 280000 = 150000*0% + 130000*10% = 13 000
        self.assertEqual(entry.its_tax, Decimal('13000'))
        self.assertEqual(entry.cmu_employee, Decimal('1000'))
        # total retenues = 15750 + 13000 + 1000 = 29 750 (pas 999999)
        self.assertEqual(entry.total_deductions, Decimal('29750'))
        # net = 280000 - 29750 = 250 250
        self.assertEqual(entry.net_to_pay, Decimal('250250'))


class PayrollRulesCalculationTests(TestCase):
    """Tests exaughstifs des calculs automatiques CNPS, ITS et CMU."""

    def setUp(self):
        self.school = InstituteProfile.objects.create(
            name='École Test CNPS',
            school_code='ETC01',
            active=True,
        )

    def test_cnps_employee_calculation_basic(self):
        """Test du calcul CNPS salarié à 6.3%."""
        # Salaire 200 000 XOF -> CNPS = 200000 * 0.063 = 12 600
        result = compute_cnps_employee(Decimal('200000'))
        self.assertEqual(result, Decimal('12600'))

    def test_cnps_employee_calculation_with_primes(self):
        """Test que les primes sont ignorées dans le calcul CNPS (selon l'article 27)."""
        # Selon l'article 27, seul le salaire de base compte pour CNPS
        # Primes sont ignorées, donc CNPS = 200000 * 0.063 = 12 600 (même avec primes)
        result = compute_cnps_employee(Decimal('200000'), Decimal('50000'))
        self.assertEqual(result, Decimal('12600'), 'Primes should be ignored in CNPS calculation per article 27')

    def test_cnps_employee_plafonnement(self):
        """Test de la base plafonnée CNPS à 300 000 XOF."""
        # Salaire 400 000 XOF -> plafonné à 300 000 -> CNPS max = 18 900
        result = compute_cnps_employee(Decimal('400000'))
        self.assertEqual(result, Decimal('18900'))
        # Vérification du maximum
        result_max = compute_cnps_employee(Decimal('1000000'))
        self.assertEqual(result_max, Decimal('18900'))
        # Frontière exacte du plafond : 300 000 -> 300 000 * 6.3% = 18 900
        self.assertEqual(compute_cnps_employee(CNPS_BASE_PLAFONNED), Decimal('18900'))

    def test_cnps_employee_negative_inputs(self):
        """Régression : une base négative ne doit jamais donner de retenue négative.

        Défaut confirmé par revue adverse : compute_cnps_employee(-500000)
        renvoyait -31500, ce qui AUGMENTAIT le net à payer via recompute_totals.
        """
        self.assertEqual(compute_cnps_employee(Decimal('-500000')), Decimal('0'))
        self.assertEqual(compute_cnps_employee(Decimal('-1')), Decimal('0'))
        self.assertEqual(compute_cnps_employee(Decimal('-0.01')), Decimal('0'))
        # La part employeur est protégée pareillement.
        employer = compute_cnps_employer(Decimal('-100000'), Decimal('-50000'))
        self.assertEqual(employer['amount'], Decimal('0'))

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
        self.assertEqual(entry.its_tax, Decimal('10000'))

        # Mutation directe (comme une modification en base ou un import) puis save()
        entry.base_salary = Decimal('600000')
        entry.cnps_employee = Decimal('999999')   # valeur périmée/falsifiée
        entry.its_tax = Decimal('888888')
        entry.cmu_employee = Decimal('777777')
        entry.save()

        entry.refresh_from_db()
        # CNPS plafonné : 6.3% de 300 000 = 18 900
        self.assertEqual(entry.cnps_employee, Decimal('18900'))
        # ITS sur 600 000 = 65 000 (cf. test_payroll_entry_with_high_salary_its)
        self.assertEqual(entry.its_tax, Decimal('65000'))
        self.assertEqual(entry.cmu_employee, Decimal('1000'))

    def test_its_tax_bracketing_all_zones(self):
        """Test du barème progressif de l'ITS sur tous les tranches."""
        # Tranche 1: 0-150 000 XOF -> 0%
        self.assertEqual(compute_its_tax(Decimal('100000')), Decimal('0'))
        self.assertEqual(compute_its_tax(Decimal('150000')), Decimal('0'))

        # Tranche 2: 150 001 à 300 000 -> 10%
        # 200000: (150000-0)*0% + (200000-150000)*10% = 0 + 5000 = 5000
        self.assertEqual(compute_its_tax(Decimal('200000')), Decimal('5000'))
        # 250000: 150000*0% + (250000-150000)*10% = 0 + 10000 = 10000
        self.assertEqual(compute_its_tax(Decimal('250000')), Decimal('10000'))
        # 300000: 150000*0% + (300000-150000)*10% = 0 + 15000 = 15000
        self.assertEqual(compute_its_tax(Decimal('300000')), Decimal('15000'))

        # Tranche 3: 300 001 à 500 000 -> 15%
        # 400000: 150000*0% + 150000*10% + (400000-300000)*15% = 0 + 15000 + 15000 = 30000
        self.assertEqual(compute_its_tax(Decimal('400000')), Decimal('30000'))
        # 500000: 150000*0% + 150000*10% + (500000-300000)*15% = 0 + 15000 + 30000 = 45000
        self.assertEqual(compute_its_tax(Decimal('500000')), Decimal('45000'))

        # Tranche 4: 500 001 à 1 000 000 -> 20%
        # 750000: 150k*0% + 150k*10% + 200k*15% + (750000-500000)*20% = 0 + 15000 + 30000 + 50000 = 95000
        self.assertEqual(compute_its_tax(Decimal('750000')), Decimal('95000'))
        # 1000000: 150k*0% + 150k*10% + 200k*15% + (1000000-500000)*20% = 0 + 15000 + 30000 + 100000 = 145000
        self.assertEqual(compute_its_tax(Decimal('1000000')), Decimal('145000'))

        # Tranche 5: > 1 000 000 -> 25%
        # 1500000: 150k*0% + 150k*10% + 200k*15% + 500k*20% + (1500000-1000000)*25%
        #        = 0 + 15000 + 30000 + 100000 + 125000 = 270000
        self.assertEqual(compute_its_tax(Decimal('1500000')), Decimal('270000'))
        # 2000000: + (2000000-1000000)*25% = 145000 + 250000 = 395000
        self.assertEqual(compute_its_tax(Decimal('2000000')), Decimal('395000'))

    def test_cmu_employee_is_fixed(self):
        """Test que CMU est toujours 1 000 F CFA."""
        # CMU est un forfait, pas de variation selon le salaire
        for salary in [Decimal('100000'), Decimal('250000'), Decimal('500000'), Decimal('1000000')]:
            result = compute_cmu_employee()
            self.assertEqual(result, Decimal('1000'), f'CMU should be 1000 for salary {salary}')

    def test_payroll_entry_auto_calculation(self):
        """Test de l'intégration complète dans PayrollEntry."""
        from .models import PayrollEntry

        entry = PayrollEntry.objects.create(
            institute=self.school,
            employee_name='TEST Employé',
            period_year=2026,
            period_month=12,
            # Gains de base
            base_salary=Decimal('250000'),
            primes=Decimal('20000'),
            indemnites=Decimal('10000'),
            overtime_amount=Decimal('0'),
            benefits_in_kind=Decimal('0'),
            # Autres retenues manuelles
            salary_advance=Decimal('5000'),
            other_deductions=Decimal('0'),
        )

        # Vérifier les totaux calculés
        self.assertEqual(entry.gross_salary, Decimal('280000'))
        # CNPS = 6.3% de 250000 (base) = 15 750
        self.assertEqual(entry.cnps_employee, Decimal('15750'))
        # ITS sur 280000: 150k*0% + (280000-150000)*10% = 13 000
        self.assertEqual(entry.its_tax, Decimal('13000'))
        # CMU = 1 000
        self.assertEqual(entry.cmu_employee, Decimal('1000'))
        # Total retenues = 15750 + 13000 + 1000 + 5000 = 34750
        self.assertEqual(entry.total_deductions, Decimal('34750'))
        # Net à payer = 280000 - 34750 = 245250
        self.assertEqual(entry.net_to_pay, Decimal('245250'))

    def test_payroll_entry_with_high_salary_its(self):
        """Test l'ITS avec un salaire élevé traversant plusieurs tranches."""
        from .models import PayrollEntry

        entry = PayrollEntry.objects.create(
            institute=self.school,
            employee_name='TEST Haut salaire',
            period_year=2026,
            period_month=12,
            base_salary=Decimal('600000'),  # 600 000 XOF
            primes=Decimal('0'),
            indemnites=Decimal('0'),
        )

        # ITS sur 600 000:
        # = 150 000 * 0% = 0
        # + 150 000 * 10% = 15 000
        # + 200 000 * 15% = 30 000
        # + 100 000 * 20% = 20 000
        # = 65 000
        self.assertEqual(entry.its_tax, Decimal('65000'))

    def test_payroll_entry_very_high_salary_its(self):
        """Test l'ITS avec un salaire très élevé (5e tranche)."""
        from .models import PayrollEntry

        entry = PayrollEntry.objects.create(
            institute=self.school,
            employee_name='TEST Très haut salaire',
            period_year=2026,
            period_month=12,
            base_salary=Decimal('1500000'),  # 1 500 000 XOF
        )

        # ITS sur 1 500 000:
        # = 150 000 * 0% = 0
        # + 150 000 * 10% = 15 000
        # + 200 000 * 15% = 30 000
        # + 500 000 * 20% = 100 000
        # + 500 000 * 25% = 125 000
        # = 270 000
        self.assertEqual(entry.its_tax, Decimal('270000'))

    def test_payroll_entry_zero_salary(self):
        """Test le cas limite d'un salaire nul ou faible."""
        from .models import PayrollEntry

        entry = PayrollEntry.objects.create(
            institute=self.school,
            employee_name='TEST Salaire nul',
            period_year=2026,
            period_month=12,
            base_salary=Decimal('0'),
            primes=Decimal('0'),
        )

        self.assertEqual(entry.cnps_employee, Decimal('0'))
        self.assertEqual(entry.its_tax, Decimal('0'))
        self.assertEqual(entry.cmu_employee, Decimal('1000'))
        # CMU reste à 1000 même avec salaire nul (couvre maladie universelle)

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
