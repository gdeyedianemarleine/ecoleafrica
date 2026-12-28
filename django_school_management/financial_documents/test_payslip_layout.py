from io import BytesIO

from django.test import SimpleTestCase
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4, A5, landscape

from django_school_management.institute.models import InstituteProfile
from .models import DOC_TYPE_PAYSLIP, FinancialDocumentTemplate, PayrollEntry
from .pdf_engine import render_payslip_pdf
from .services import build_payslip_snapshot, build_sample_snapshot, template_to_style_dict


class PayslipLayoutTests(SimpleTestCase):
    def setUp(self):
        self.school = InstituteProfile(name='Collège fictif')
        self.template = FinancialDocumentTemplate(institute=self.school, doc_type=DOC_TYPE_PAYSLIP)
        self.style = template_to_style_dict(self.template)
        self.data = build_sample_snapshot(DOC_TYPE_PAYSLIP, self.school, self.template)

    def pages(self, **kwargs):
        raw = render_payslip_pdf(self.data, self.style, **kwargs)
        return PdfReader(BytesIO(raw)).pages

    def test_table_on_all_three_sheets(self):
        for code, dimensions in [('A4_PORTRAIT', A4), ('A4_LANDSCAPE', landscape(A4)),
                                 ('A5_LANDSCAPE', landscape(A5))]:
            with self.subTest(code=code):
                pages = self.pages(paper_format=code, verify_url='https://example.org/invalid')
                self.assertFalse(pages[0].images)
                self.assertEqual(len(pages), 1)
                page = pages[0]
                self.assertAlmostEqual(float(page.mediabox.width), dimensions[0], places=3)
                self.assertAlmostEqual(float(page.mediabox.height), dimensions[1], places=3)
                text = page.extract_text()
                for field in ('SPÉCIMEN', 'CNPS', '6,3 %', '15 750', '28 500', '54 750',
                              '195 250 F CFA', 'Part employeur', 'Taux salarié', 'Base / Qté'):
                    self.assertIn(field, text)
                blank = self.pages(paper_format=code, is_blank=True, verify_url='https://example.org/invalid')
                self.assertEqual(len(blank), 1)
                text = blank[0].extract_text()
                self.assertIn('MODÈLE VIERGE', text)
                for value in ('EMP-00042', 'KONÉ', '195 250', 'ORIGINAL', 'Collège fictif', 'Novembre'):
                    self.assertNotIn(value, text)
                self.assertFalse(blank[0].images)

    def test_no_hidden_income_and_long_notes(self):
        entry = PayrollEntry(employee_name='Exemple', base_salary=220000, overtime_amount=10000,
                             benefits_in_kind=8000, observations='Versement social : REF-25\n' + 'Ligne ' * 100 + 'fin.')
        entry.recompute_totals()
        self.data = build_payslip_snapshot(entry, self.school, self.template, 'DOC-12')
        self.assertEqual(self.data['in_kind_offset'], 8000)
        self.assertEqual(entry.net_to_pay, 230000 - entry.total_deductions)
        self.style['optional_fields'].update(show_overtime=False, show_benefits_in_kind=False)
        pages = self.pages(paper_format='A5_LANDSCAPE')
        self.assertGreater(len(pages), 1)
        text = pages[0].extract_text()
        self.assertIn('Heures supplémentaires', text)
        self.assertIn('Avantages en nature', text)
        self.assertIn('fin.', pages[-1].extract_text())
        self.assertIn('REF-25', pages[1].extract_text())

    def test_older_snapshot_no_new_bases_or_rates(self):
        for key in ('cnps_base', 'cnps_rate_label', 'taxable_salary', 'its_rate_label'):
            self.data.pop(key)
        self.data['cnps_employee'] = 13860
        text = self.pages(badge_text='DUPLICATA')[0].extract_text()
        self.assertIn('13 860', text)
        self.assertNotIn('6,3 %', text)
