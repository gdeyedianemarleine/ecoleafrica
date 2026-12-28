"""Secondaire général : circulaires n° 3027, 3029 et 3034 du 11/09/2026."""
from decimal import Decimal as D
from io import BytesIO

from django.urls import reverse
from pypdf import PdfReader

from django_school_management.academics.models import Department, Semester, Subject
from django_school_management.result.models import Result
from .bulletins import annual_cards
from .models import (AnnualAcademicResult as Annual, EvaluationMark, LevelCoefficient, PromotionRuleConfig,
                     SchoolConfiguration, StudentExtendedProfile)
from .referentiel_secondaire import COEFFICIENTS, FRENCH_PARTS, official, rhythm
from .secondaire import Rules
from .services_reinscription import compute_and_sync_annual_results, evaluate_student_reenrollment
from .test_modules_ecole import SchoolCase


class SecondaryCase(SchoolCase):
    def setUp(self):
        super().setUp()
        self.page = reverse('school_modules:reinscription_admin')
        self.terms = [Semester.objects.get_or_create(number=n, defaults={'created_by': self.user})[0] for n in (1, 2, 3)]

    def classroom(self, name):
        self.department.name = name
        self.department.save()
        self.student.refresh_from_db()

    def marks(self, *values, subject=None):
        for term, value in zip(self.terms, values):
            if value is not None:
                Result.objects.create(student=self.student, semester=term, subject=subject or self.subject,
                                      theory_marks=value)

    def subject_named(self, name, code):
        return Subject.objects.create(name=name, subject_code=code, theory_marks=20, practical_marks=0,
                                      created_by=self.user)

    def repeating(self):
        StudentExtendedProfile.objects.update_or_create(student=self.student, defaults={'est_redoublant': True})
        self.student.refresh_from_db()

    def sync(self, publish=True):
        compute_and_sync_annual_results(self.institute, self.session, self.user, publish=publish)
        return Annual.objects.get(student=self.student)

    def cards(self):
        from types import SimpleNamespace
        self.student.section = ''
        return annual_cards(SimpleNamespace(school=self.institute), [self.student])


class ReferenceTests(SecondaryCase):
    def test_totals_match_the_official_table(self):
        totals = {'6ème': 19, '5ème': 19, '4ème': 21, '3ème': 21, '2nde A': 23, '2nde C': 23, '1ère A': 22, '1ère C': 25,
                  '1ère D': 25, 'Tle A': 24, 'Tle C': 24, 'Tle D': 24}  # série A : hors mathématiques (A1 ou A2)
        for level, table in COEFFICIENTS.items():
            one_each = {k: v for k, v in table.items() if k not in FRENCH_PARTS | {110, 115}}
            self.assertEqual(sum(one_each.values()), totals[level], level)
            if level in ('6ème', '5ème', '4ème', '3ème'):
                self.assertEqual(sum(table[code] for code in FRENCH_PARTS), table[101])

    def test_french_is_never_counted_twice(self):
        parts = [self.subject_named('Orthographe/Grammaire', 903), self.subject_named('Composition Française', 902)]
        french = self.subject_named('Français', 901)
        subjects = [french, *parts]
        self.assertEqual(official('4ème', subjects), {french.pk: 4})
        self.assertEqual(official('4ème', subjects, {p.pk for p in parts}), {parts[0].pk: 1, parts[1].pk: 2})
        self.assertEqual(official('4ème', subjects, {s.pk for s in subjects}), {})
        craft = self.subject_named('Travaux manuels', 904)
        self.assertEqual(official('6ème', [craft]), {craft.pk: 0})
        self.assertEqual(official('CM2', subjects), {})

    def test_official_values_need_confirmation_to_replace(self):
        url = reverse('school_modules:subject_coefficients')
        maths = self.subject_named('Mathématiques', 905)
        LevelCoefficient.objects.create(institute=self.institute, level='6ème', subject=maths, coefficient=7)
        page = self.client.get(url, {'level': '6ème'})
        self.assertEqual(page.context['gaps'], 1)
        self.assertContains(page, 'Officiel : 3')
        data = dict(action='apply_official', level='6ème', ecole=self.institute.pk)
        self.client.post(url, data)
        self.assertEqual(LevelCoefficient.objects.get(subject=maths).coefficient, 7)
        self.client.post(url, dict(data, action='apply_mena_defaults'))
        self.assertEqual(LevelCoefficient.objects.get(subject=maths).coefficient, 7)
        self.client.post(url, dict(data, confirmer='oui'))
        self.assertEqual(LevelCoefficient.objects.get(subject=maths).coefficient, 3)
        self.assertFalse(LevelCoefficient.objects.exclude(institute=self.institute).exists())
        self.assertEqual(self.client.post(url, dict(data, ecole=self.other.pk)).status_code, 403)


class AnnualAverageTests(SecondaryCase):
    def test_same_average_everywhere(self):
        self.marks(10, 13, 16)
        row = self.sync()
        self.assertEqual(row.mga, D('13.60'))
        self.assertEqual(self.cards()[0]['average'], D('13.60'))
        notes = self.client.get(reverse('school_modules:notes_hub')).context['annual_rows'][0]
        self.assertEqual(notes['annual_avg'], D('13.60'))
        from .family_study import _grades
        self.assertEqual(_grades(self.institute, self.student, self.department.pk, False)['study_average'], D('13.60'))

    def test_school_choice_and_closed_results(self):
        self.marks(10, 13, 16)
        PromotionRuleConfig.objects.create(institute=self.institute, annual_weighting='111')
        self.assertEqual(self.sync().mga, D('13'))
        self.assertEqual(self.cards()[0]['average'], D('13'))
        PromotionRuleConfig.objects.update(annual_weighting='122')
        self.assertEqual(self.sync().mga, D('13'))  # validé : intact
        # Modifier la décision d'un résultat publié ne touche pas à sa moyenne.
        base = dict(action='upsert_result', student_id=self.student.pk, session_id=self.session.pk,
                    council_decision='admis', council_closed='on', validation_status='validated')
        self.client.post(self.page, base)
        self.client.post(self.page, dict(base, avg_t1='18'))
        row = Annual.objects.get()
        self.assertEqual((row.mga, row.avg_t1), (D('13'), D('10')))
        self.client.post(self.page, dict(base, mga='14', correction_reason='Erreur de report'))
        self.assertEqual(Annual.objects.get().mga, 14)

    def test_missing_term_is_not_zero(self):
        self.marks(15, None, 15)
        row = self.sync()
        self.assertEqual((row.mga, row.validation_status, row.council_closed), (None, 'incomplete', False))
        self.assertIsNone(self.cards()[0]['average'])

    def test_primary_and_technical_keep_their_rule(self):
        self.classroom('CM1')
        self.assertEqual(Rules(self.institute).weights('CM1'), (1, 1, 1))
        for label in ('2nde AB', '1ère G2', 'Tle F1', '1ère B', 'BT 1'):
            self.assertFalse(Rules(self.institute).applies(label), label)
        for label in ('6ème F', '2nde C', '1ère A2', 'Tle D 1', 'Terminale C'):
            self.assertTrue(Rules(self.institute).applies(label), label)
        SchoolConfiguration.objects.create(institute=self.institute, enseignement='technique', nommage='lettres')
        self.assertFalse(Rules(self.institute).applies('2nde C'))


class DecisionTests(SecondaryCase):
    def test_official_table(self):
        rules = Rules(self.institute)
        cases = [('5ème', False, '10', 'admis'), ('5ème', False, '9.99', 'avis'), ('5ème', False, '9.50', 'avis'),
                 ('5ème', False, '9.49', 'redoublant'), ('5ème', False, '8.50', 'redoublant'),
                 ('5ème', False, '8.49', 'exclu'), ('5ème', True, '10', 'admis'), ('5ème', True, '9.99', 'exclu'),
                 ('1ère', False, '9.60', 'avis'), ('3ème', False, '12', 'en_attente')]
        for level, repeating, mga, expected in cases:
            self.assertEqual(rules.propose(level, '', repeating, D(mga)).decision, expected, (level, repeating, mga))
        for level in ('3ème', 'Terminale'):
            for repeating, mga, mention in ((False, '8.50', 'redouble'), (False, '8.49', 'exclu'), (True, '9.9', 'exclu')):
                self.assertEqual(rules.propose(level, '', repeating, D(mga)).mention, mention)
        self.assertEqual(rules.propose('2nde', 'C', False, D(12), science=D(11)).serie, 'C')
        self.assertEqual(rules.propose('2nde', 'C', True, D(12), science=D('10.99')).serie, 'D')
        self.assertTrue(rules.propose('2nde', 'C', False, D(12)).hold)

    def test_customised_threshold_is_respected(self):
        config = PromotionRuleConfig.objects.create(institute=self.institute, passing_threshold=D(12))
        rules = Rules(self.institute)
        for mga in ('11.9', '9.7', '5'):
            self.assertEqual(rules.propose('6ème', '', False, D(mga)).decision, 'redoublant')
        config.council_threshold = D(11)
        config.save()
        self.assertEqual(Rules(self.institute).propose('6ème', '', False, D('11.9')).decision, 'avis')

    def test_nobody_is_excluded_by_a_calculation(self):
        self.marks(5, 5, 5)
        row = self.sync()
        self.assertEqual((row.proposed_decision, row.council_decision, row.validation_status, row.council_closed),
                         ('exclu', 'en_attente', 'draft', False))
        self.assertContains(self.client.get(self.page), 'Exclusion de l’établissement')
        data = dict(action='decide_result', result_id=row.pk, decision='redoublant')
        self.client.post(self.page, data)
        row.refresh_from_db()
        self.assertFalse(row.council_closed)
        self.client.post(self.page, dict(data, reason='Maladie au deuxième trimestre'))
        row.refresh_from_db()
        self.assertEqual((row.council_decision, row.council_closed, row.validated_by), ('redoublant', True, self.user))
        self.assertIn('Maladie au deuxième trimestre', row.council_reason)
        self.assertEqual(self.sync().council_decision, 'redoublant')

    def test_council_admits_and_reenrolment_follows(self):
        from django_school_management.academics.models import AcademicSession
        self.marks(9, 10, 9)
        StudentExtendedProfile.objects.get_or_create(student=self.student)
        row = self.sync()
        self.assertEqual((row.mga, row.proposed_decision), (D('9.40'), 'redoublant'))
        Annual.objects.update(mga=D('9.60'), council_decision='en_attente')
        after = AcademicSession.objects.create(year=self.session.year + 1, created_by=self.user)
        Department.objects.create(name='5ème A', short_name='5A', code=551, institute=self.institute)
        evaluate = lambda: evaluate_student_reenrollment(self.student, self.institute, after, self.session)  # noqa: E731
        self.assertEqual(evaluate().blocking_code, 'COUNCIL_DECISION_REQUIRED')
        Annual.objects.update(council_decision='admis')
        self.assertEqual((evaluate().status_badge, evaluate().authorized_level), ('ADMIS', '5ème'))
        Annual.objects.update(mga=D('7'))
        self.assertEqual(evaluate().blocking_code, 'CONTRADICTORY_RESULTS')
        Annual.objects.update(council_reason='Motif du conseil')
        self.assertEqual(evaluate().status_badge, 'ADMIS')

    def test_second_c_orientation(self):
        self.classroom('2nde C')
        self.marks(12, 12, 12, subject=self.subject_named('Mathématiques', 905))
        self.marks(9, 9, 9, subject=self.subject_named('Physique-Chimie', 906))
        row = self.sync()
        self.assertEqual((row.council_decision, row.oriented_level, row.oriented_serie), ('admis', '1ère', 'D'))
        self.assertEqual(self.cards()[0]['decision'], 'Admis en classe supérieure — 1ère D')

    def test_exam_mention_on_reports(self):
        self.classroom('3ème A')
        self.session.year = 2026
        self.session.save()
        self.repeating()
        self.marks(9, 9, 9)
        row = self.sync()
        self.assertEqual((row.exam_mention, row.council_closed), ('exclu', False))
        self.client.post(self.page, dict(action='decide_result', result_id=row.pk, decision='en_attente', mention='report'))
        self.assertFalse(Annual.objects.get().council_closed)
        self.client.post(self.page, dict(action='decide_result', result_id=row.pk, decision='en_attente', mention='exclu'))
        for extra in ({}, {'modele': 'trimestriel', 'trimestre': '3'}):
            pdf = self.client.get(reverse('school_modules:print_document', args=['bulletin']), {
                'student': self.student.pk, 'trimestre': 'annuel', 'format': 'pdf', **extra})
            text = ' '.join(PdfReader(BytesIO(pdf.content)).pages[0].extract_text().split())
            self.assertIn('Élève exclu(e) de l’établissement en cas d’échec', text)
        Annual.objects.update(exam_mention='')
        self.assertIn('à préciser par le conseil', self.cards()[0]['decision'])

    def test_other_school_and_thresholds_order(self):
        foreign = Annual.objects.create(institute=self.other, student=self.foreign, academic_session=self.session,
                                        level_code='6ème', mga=D(5), proposed_decision='exclu')
        response = self.client.post(self.page, dict(action='decide_result', result_id=foreign.pk, decision='exclu'))
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(self.client.get(self.page), 'Étranger')
        data = dict(action='save_config', passing_threshold='10', annual_weighting='111')
        self.client.post(self.page, dict(data, council_threshold='8', exclusion_threshold='9'))
        self.assertEqual(PromotionRuleConfig.objects.get(institute=self.institute).annual_weighting, '122')
        self.client.post(self.page, dict(data, council_threshold='9', exclusion_threshold='8'))
        self.assertEqual(Rules(self.institute).council, 9)


class RhythmTests(SecondaryCase):
    def test_expected_numbers(self):
        self.assertEqual(rhythm('3ème', 'Mathématiques', 4, 3)['quizzes_expected'], 4)
        self.assertEqual(rhythm('6ème', 'Français', 6, 4)['reached'], True)
        self.assertEqual(rhythm('Tle D', 'EPS', 0, 5)['expected'], 6)
        self.assertIsNone(rhythm('Tle A', 'SVT', 1, 1))
        self.assertIsNone(rhythm('CM2', 'Français', 1, 1))

    def test_follow_up_page(self):
        maths = self.subject_named('Mathématiques', 905)
        result = Result.objects.create(student=self.student, semester=self.terms[0], subject=maths, theory_marks=12)
        for day, scale in (('2025-10-02', 40), ('2025-10-09', 20), ('2025-10-16', 10)):
            EvaluationMark.objects.create(result=result, evaluated_on=day, scale=scale, score=5)
        url = reverse('school_modules:suivi_evaluations')
        page = self.client.get(url, {'classe': self.department.pk, 'trimestre': '1'})
        row = page.context['rows'][0]
        self.assertEqual((row['tests'], row['tests_expected'], row['quizzes'], row['reached']), (1, 4, 2, False))
        self.assertContains(page, 'À compléter')
        self.assertEqual(self.client.get(url, {'classe': self.foreign_department.pk}).status_code, 404)
        sheet = self.client.get(reverse('school_modules:notes_hub'), dict(
            tab='evaluations', department=self.department.pk, semester=self.terms[0].pk, subject=maths.pk))
        self.assertContains(sheet, '1 devoir sur 4')
        self.client.force_login(self.agent(role='teacher'))
        self.assertEqual(self.client.get(url).status_code, 403)
