from datetime import date
from decimal import Decimal as D

from django.test import SimpleTestCase

from django_school_management.payroll import engine as e

ITS = e.Scale('ITS', 'ITS', 'its', {'brackets': [[0, 75000, '0'], [75000, 240000, '0.16'], [240000, None, '0.21']],
                                    'family_reduction': {'2': 5500}})
CNPS = e.Scale('CNPS_RET', 'Retraite', 'contribution', {'employee_rate': '0.063', 'employer_rate': '0.077', 'floor': 75000,
                                                        'ceiling': 3375000})
CMU = e.Scale('CMU', 'CMU', 'contribution', {'employee_fixed': 500, 'employer_fixed': 500})
SMIG = e.Scale('SMIG', 'SMIG', 'smig', {'monthly': 75000, 'monthly_hours': 173})
SCALES = [ITS, CNPS, CMU, SMIG]
PROFILE = dict(mode='fixed', base_salary=D(220000), hourly_rate=D(0), daily_rate=D(0), course_rate=D(0), vacation_rate=D(0),
               replacement_rate=D(0), supervision_rate=D(0), contractual_hours=D(0), contractual_days=D(0), account='')


def pay(segments=None, profile=None, **kwargs):
    segments = segments or [e.Segment(date(2026, 9, 1), date(2026, 9, 30), {**PROFILE, **(profile or {})})]
    return e.compute(e.PayInput(date(2026, 9, 1), segments, kwargs.pop('scales', SCALES), **kwargs))


def codes(result):
    return {a['code'] for a in result['anomalies'] if a['severity'] == 'blocking'}


class EngineTest(SimpleTestCase):
    def test_documented_example(self):
        """Exemple de docs/PAIE_CI.md : 250 000 brut, 195 250 net."""
        r = pay(rubrics=[e.Rubric('P', 'Prime', 'bonus', amount=D(20000)), e.Rubric('I', 'Indemnité', 'allowance', amount=D(10000))],
                deductions=[e.Deduction(1, 'advance', 'Avance', D(10000))])
        t = r['totals']
        self.assertEqual((t['gross'], t['cnps_employee'], t['tax'], t['cmu_employee'], t['net']), (250000, 15750, 28500, 500, 195250))
        self.assertEqual(t['cost'], 250000 + 19250 + 500)

    def test_employer_share_never_reduces_net(self):
        free = e.Scale('CNPS_RET', 'Retraite', 'contribution', {'employee_rate': '0.063', 'employer_rate': '0.5'})
        self.assertEqual(pay()['totals']['net'], pay(scales=[ITS, free, CMU])['totals']['net'])

    def test_same_input_same_result(self):
        self.assertEqual(pay(), pay())

    def test_salary_change_in_month(self):
        r = pay([e.Segment(date(2026, 9, 1), date(2026, 9, 15), PROFILE),
                 e.Segment(date(2026, 9, 16), date(2026, 9, 30), {**PROFILE, 'base_salary': D(300000)})])
        self.assertEqual(r['totals']['gross'], 260000)

    def test_entry_and_exit_are_prorated(self):
        start = [e.Segment(date(2026, 10, 16), date(2026, 10, 31), PROFILE)]
        calendar = e.compute(e.PayInput(date(2026, 10, 1), start, SCALES))
        thirtieth = e.compute(e.PayInput(date(2026, 10, 1), start, SCALES, proration='thirtieth'))
        self.assertEqual(calendar['totals']['gross'], 113548)
        self.assertEqual(thirtieth['totals']['gross'], 110000)
        february = e.compute(e.PayInput(date(2026, 2, 1), [e.Segment(date(2026, 2, 1), date(2026, 2, 28), PROFILE)], SCALES,
                                        proration='thirtieth'))
        self.assertEqual(february['totals']['gross'], 220000)

    def test_benefit_is_taxed_but_not_paid_in_cash(self):
        plain, housed = pay(), pay(rubrics=[e.Rubric('A', 'Logement', 'benefit', amount=D(50000))])
        self.assertEqual(housed['totals']['gross'], 270000)
        self.assertLess(housed['totals']['net'], plain['totals']['net'])

    def test_reimbursement_is_neither_taxed_nor_contributed(self):
        plain, paid = pay(), pay(rubrics=[e.Rubric('R', 'Frais', 'reimbursement', amount=D(12000))])
        self.assertEqual(paid['totals']['net'], plain['totals']['net'] + 12000)
        self.assertEqual(paid['totals']['taxable'], plain['totals']['taxable'])

    def test_capped_exemption_and_rubric_ceiling(self):
        r = pay(rubrics=[e.Rubric('T', 'Transport', 'allowance', amount=D(40000), tax_treatment='cap', tax_cap=D(30000),
                                  social_treatment='exempt', ceiling=D(35000))])
        self.assertEqual((r['totals']['taxable'], r['totals']['social_base'], r['totals']['gross']), (225000, 220000, 255000))

    def test_family_reduction_known_and_unknown(self):
        self.assertEqual(pay(parts=D(2))['totals']['tax'], pay()['totals']['tax'] - 5500)
        self.assertIn('family_reduction', codes(pay(parts=D('2.5'))))

    def test_family_parts(self):
        for status, children, parts in (('single', 0, 1), ('single', 1, 2), ('divorced', 4, 3.5), ('widowed', 0, 1),
                                        ('widowed', 1, 2.5), ('married', 0, 2), ('married', 3, 3.5), ('married', 9, 5)):
            self.assertEqual(e.family_parts(status, children), D(str(parts)), (status, children))

    def test_hourly_and_mixed(self):
        hourly = pay(profile={'mode': 'hourly', 'base_salary': D(0), 'course_rate': D(3000)}, variables={'course': (D(40), None)})
        self.assertEqual(hourly['totals']['gross'], 120000)
        mixed = pay(profile={'mode': 'mixed', 'course_rate': D(3000), 'contractual_hours': D(30)}, variables={'course': (D(40), None)})
        self.assertEqual(mixed['totals']['gross'], 250000)
        self.assertIn('rate_missing', codes(pay(variables={'vacation': (D(4), None)})))

    def test_unpaid_absence_and_lateness(self):
        self.assertEqual(pay(variables={'absence': (D(3), None)})['totals']['gross'], 198000)
        self.assertEqual(pay(variables={'late': (D(300), None)})['totals'], pay()['totals'])

    def test_blocking_checks(self):
        self.assertIn('negative_net', codes(pay(deductions=[e.Deduction(1, 'loan', 'Prêt', D(400000))])))
        self.assertIn('deduction_excess', codes(pay(deductions=[e.Deduction(1, 'loan', 'Prêt', D(90000))], max_deduction_percent=D(33))))
        self.assertIn('below_minimum', codes(pay(profile={'base_salary': D(60000)})))
        self.assertIn('below_minimum', codes(pay(profile={'mode': 'hourly', 'base_salary': D(0), 'hourly_rate': D(200)},
                                                 variables={'course': (D(10), None)})))

    def test_seniority_needs_a_scale(self):
        rubric = e.Rubric('ANC', 'Ancienneté', 'bonus', 'seniority')
        self.assertIn('seniority_scale', codes(pay(rubrics=[rubric])))
        scale = e.Scale('ANC', 'Ancienneté', 'seniority', {'start_year': 2, 'start_rate': '0.02', 'step': '0.01', 'max_rate': '0.05'})
        for years, gross in ((1, 220000), (2, 224400), (4, 228800), (30, 231000)):
            self.assertEqual(pay(rubrics=[rubric], scales=SCALES + [scale], seniority_years=years)['totals']['gross'], gross)

    def test_invalid_scales_are_refused(self):
        for kind, params in (
                ('its', {'brackets': [[0, 100, 0], [200, None, '0.1']]}), ('its', {'brackets': []}),
                ('contribution', {'employee_rate': '6.3'}), ('contribution', {}), ('smig', {'monthly': 0}),
                ('contribution', {'employee_rate': '0.1', 'ceiling': 10, 'floor': 20})):
            with self.subTest(params), self.assertRaises((ValueError, KeyError)):
                e.check_parameters(kind, params)
