"""Moyennes, résultats annuels, réinscription et spécimens : cas hors du parcours nominal."""
from decimal import Decimal
from io import BytesIO

from django.core.exceptions import ValidationError
from django.urls import reverse
from pypdf import PdfReader

from django_school_management.academics.models import AcademicSession, Semester
from django_school_management.financial_documents.models import IssuedFinancialDocument
from django_school_management.financial_documents.pdf_engine import render_payslip_pdf, render_receipt_pdf
from django_school_management.result.models import Result
from .models import AnnualAcademicResult, PromotionRuleConfig, SchoolModuleSettings, StudentConductAbsence
from .services_reinscription import compute_and_sync_annual_results, evaluate_student_reenrollment
from .test_modules_ecole import SchoolCase, url


class AnnualCoherenceTests(SchoolCase):
    def setUp(self):
        super().setUp()
        for number in (1, 2, 3):
            semester, _ = Semester.objects.get_or_create(number=number, defaults={'created_by': self.user})
            Result.objects.create(student=self.student, subject=self.subject, semester=semester, theory_marks=12)

    def sync(self, **options):
        compute_and_sync_annual_results(self.institute, self.session, self.user, **options)
        return AnnualAcademicResult.objects.get(student=self.student, academic_session=self.session)

    def test_conduct_counts_only_for_its_own_year(self):
        settings = SchoolModuleSettings.for_school(self.institute)
        settings.include_conduite_in_average = True
        settings.save()
        year = self.session.year
        for month, score in ((f'{year - 1}-11', 2), (f'{year}-11', 18), (f'{year + 1}-11', 1)):
            StudentConductAbsence.objects.create(
                student=self.student, trimestre=1, month_label=month, conduct_score=score)
        result = self.sync()
        self.assertEqual((result.avg_t1, result.avg_t2), (15, 12))
        # La pondération annuelle est réglée ailleurs : la conduite du T1 doit seulement y peser.
        self.assertTrue(12 < result.mga < 15)

    def test_a_missing_mark_is_not_a_zero(self):
        Result.objects.filter(semester__number=3).update(theory_marks=None, total_marks=None)
        result = self.sync(publish=True)
        # Circulaire n° 3027 : pas de moyenne annuelle au secondaire général sans les trois trimestres.
        self.assertEqual((result.avg_t1, result.avg_t3, result.mga), (12, None, None))
        self.assertEqual(result.validation_status, AnnualAcademicResult.STATUS_INCOMPLETE)

    def test_repeated_years_are_counted(self):
        past = AcademicSession.objects.create(year=self.session.year - 1, created_by=self.user)
        level = self.sync().level_code
        AnnualAcademicResult.objects.create(
            institute=self.institute, student=self.student, academic_session=past, level_code=level, mga=8)
        self.assertEqual(self.sync().repeat_count, 1)

    def test_unknown_level_never_opens_a_higher_class(self):
        self.department.name = 'CAP Couture'
        self.department.save()
        profile = getattr(self.student, 'extended_profile', None)
        if profile:
            profile.niveau_label = ''
            profile.save()
        self.assertEqual(self.sync(publish=True).level_code, 'CAP Couture')
        following = AcademicSession.objects.create(year=self.session.year + 1, created_by=self.user)
        evaluation = evaluate_student_reenrollment(self.student, self.institute, following, self.session)
        self.assertFalse(evaluation.can_reenroll)
        self.assertEqual(evaluation.blocking_code, 'NEXT_LEVEL_UNKNOWN')

    def test_invalid_rules_and_silent_corrections_are_refused(self):
        page = url('reinscription_admin')
        config = PromotionRuleConfig.for_institute(self.institute)
        for data in ({'passing_threshold': '25'}, {'passing_threshold': 'abc'}, {'max_repeats_per_level': '0'}):
            answer = self.client.post(page, dict(data, action='save_config'), follow=True)
            self.assertContains(answer, 'Règles non enregistrées', count=1)
            config.refresh_from_db()
            self.assertEqual((config.passing_threshold, config.max_repeats_per_level), (Decimal('10'), 2))
        result = self.sync(publish=True)
        data = dict(action='upsert_result', student_id=self.student.pk, session_id=self.session.pk, mga='14',
                    level_code=result.level_code, council_closed='on', validation_status='validated',
                    avg_t1='14', avg_t2='14', avg_t3='14')
        self.assertContains(self.client.post(page, data, follow=True), 'Ce résultat est publié', count=1)
        result.refresh_from_db()
        self.assertEqual((result.mga, result.version), (12, 1))
        self.client.post(page, dict(data, correction_reason='Copie relue'))
        result.refresh_from_db()
        self.assertEqual((result.mga, result.version, result.validation_status), (14, 2, 'corrected'))


class SpecimenTests(SchoolCase):
    def test_previews_are_marked_and_cannot_be_issued(self):
        from django_school_management.financial_documents.services import build_sample_snapshot, template_to_style_dict
        from django_school_management.financial_documents.models import FinancialDocumentTemplate

        for kind, render in (('receipt', render_receipt_pdf), ('payslip', render_payslip_pdf)):
            template = FinancialDocumentTemplate.get_or_create_default(self.institute, kind)
            sample = build_sample_snapshot(kind, self.institute, template)
            formats = ('A5_LANDSCAPE', 'A4_PORTRAIT', *(('THERMAL_58', 'THERMAL_80') if kind == 'receipt' else ()))
            for paper in formats:
                # Même demandé comme original, un exemple garde son filigrane et n'a pas de code de vérification.
                raw = render(sample, template_to_style_dict(template), paper_format=paper, badge_text='ORIGINAL',
                             verify_url='https://exemple.test/verifier/1')
                page = PdfReader(BytesIO(raw)).pages[0]
                text = page.extract_text()
                self.assertGreaterEqual(text.count('SPÉCIMEN'), 2, (kind, paper))
                self.assertNotIn('ORIGINAL', text)
                self.assertFalse(page.images)
            with self.assertRaises(ValidationError):
                IssuedFinancialDocument.objects.create(
                    institute=self.institute, doc_type=kind, document_number='X-1', amount_total=1,
                    recipient_name='X', snapshot_data=sample)
        self.assertFalse(IssuedFinancialDocument.objects.exists())
        response = self.client.get(reverse('financial_documents:preview_pdf'), {'type': 'receipt'})
        self.assertIn('SPÉCIMEN', PdfReader(BytesIO(response.content)).pages[0].extract_text())
