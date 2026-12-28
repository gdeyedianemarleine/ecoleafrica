from decimal import Decimal
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from pypdf import PdfReader

from django_school_management.academics.models import Semester, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result
from django_school_management.students.models import Student
from .models import (GradeScaleRecord, StudentConductAbsence, StudentExtendedProfile,
                     SubjectCoefficient)
from .tests import SchoolModulesFixtureMixin


class BulletinTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:print_document', args=['bulletin'])
        self.menu = reverse('school_modules:impressions_hub')
        self.params = dict(year=self.session.pk, trimestre='1', format='pdf')

    def peer(self, n):
        return Student(admission_student=self.admission_student, registration_number=f'QA{n}',
                       roll=f'R{n}', semester=self.semester, batch=self.batch, ac_session=self.session)

    def pdf(self, **selection):
        response = self.client.get(self.url, dict(self.params, **selection))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('no-store', response['Cache-Control'])
        return PdfReader(BytesIO(response.content))

    def test_individual_term_scale_conduct_and_class_rank(self):
        peer = self.peer(1)
        peer.save()
        second = Semester.objects.create(number=2)
        result = Result.objects.create(student=self.student, subject=self.subject, semester=self.semester,
                                       theory_marks=26)
        GradeScaleRecord.objects.create(result=result, raw_score=26, scale=40, normalized_20=13)
        SubjectCoefficient.objects.create(subject=self.subject, department=self.department, coefficient=4)
        Result.objects.create(student=peer, subject=self.subject, semester=self.semester, theory_marks=15)
        Result.objects.create(student=self.student, subject=self.subject, semester=second, theory_marks=0)
        StudentConductAbsence.objects.create(student=self.student, trimestre=1, absence_hours=4, conduct_score=16)
        StudentConductAbsence.objects.create(student=self.student, trimestre=2, absence_hours=9)
        page = self.pdf(idee='mat001').pages[0]
        self.assertAlmostEqual(float(page.mediabox.width), 595.28)
        self.assertAlmostEqual(float(page.mediabox.height), 841.89)
        content = page.extract_text()
        for expected in ('MAT001', '13,00 / 20', '52,00', '2 / 2', 'Absences : 4 h', '16,00 / 20'):
            self.assertIn(expected, content)
        next_term = self.pdf(student=self.student.pk, trimestre=2).pages[0].extract_text()
        self.assertIn('0,00 / 20', next_term)
        self.assertNotIn('13,00', next_term)
        self.assertIn('Non classé', self.pdf(idee='001', trimestre=3).pages[0].extract_text())

    def test_class_above_100_and_section(self):
        Student.objects.bulk_create([self.peer(i) for i in range(101)])
        StudentExtendedProfile.objects.update_or_create(student=self.student, defaults={'classe_indice': 'B'})
        doc = self.pdf(classe=f'{self.department.pk}:')
        self.assertEqual(len(doc.pages), 101)
        self.assertEqual(len(self.pdf(classe=f'{self.department.pk}:B').pages), 1)

    def test_equal_rank_and_alpha_sort(self):
        peer = self.peer(2)
        peer.save()
        for student in (peer, self.student):
            Result.objects.create(student=student, semester=self.semester, subject=self.subject, theory_marks=12)
        response = self.client.get(self.url, dict(department=self.department.pk, sort='alpha'))
        self.assertEqual([(c['rank'], c['average']) for c in response.context['student_cards']],
                         [(1, Decimal(12)), (1, Decimal(12))])

    def test_filters_and_invalid_input(self):
        self.assertContains(self.client.get(self.menu, {'cycle': '1'}), 'Ouvrir les bulletins PDF')
        self.assertContains(self.client.get(self.menu, {'cycle': '9'}), 'Aucune classe pour ce filtre.')
        for bad in ({}, {'trimestre': 5, 'idee': 'MAT001'}, {'idee': 'MAT00'}, {'classe': 'invalid'},
                    {'idee': 'MAT001', 'student': self.student.pk}, {'year': 987, 'idee': 'MAT001'}):
            self.assertEqual(self.client.get(self.url, dict(self.params, **bad)).status_code, 400)

    def test_school_boundary_and_teacher_access(self):
        self.department.institute = InstituteProfile.objects.create(name='Externe', school_code='XYZ')
        self.department.save()
        self.assertEqual(self.client.get(self.url, dict(self.params, idee='MAT001')).status_code, 400)
        self.assertNotContains(self.client.get(self.menu), 'MAT001')
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.url, dict(self.params, idee='MAT001')).status_code, 403)

    def test_continuation_preserves_every_discipline(self):
        for i in range(22):
            sub = Subject.objects.create(name=f'Option {i:02}', subject_code=200+i, theory_marks=20,
                                         practical_marks=0, created_by=self.user)
            Result.objects.create(student=self.student, semester=self.semester, subject=sub, theory_marks=12)
        doc = self.pdf(idee='MAT001')
        self.assertEqual(len(doc.pages), 2)
        self.assertIn('Option 21', doc.pages[1].extract_text())
        self.assertIn('12,00 / 20', doc.pages[1].extract_text())

    def three_terms(self):
        for term, mark in ((self.semester, 10), (Semester.objects.create(number=2), 13),
                           (Semester.objects.create(number=3), 16)):
            Result.objects.create(student=self.student, semester=term, subject=self.subject, theory_marks=mark)

    def test_annual_class_rank_and_decision(self):
        from .models import AnnualAcademicResult
        self.three_terms()
        peer = self.peer(5)
        peer.save()
        for term in Semester.objects.all():
            Result.objects.create(student=peer, semester=term, subject=self.subject, theory_marks=18)
        council = AnnualAcademicResult.objects.create(
            institute=self.institute, academic_session=self.session, student=self.student,
            level_code='6ème', council_decision='admis', validation_status='validated', council_closed=False)
        data = dict(idee='MAT001', trimestre='annuel')
        provisional = self.pdf(**data).pages[0].extract_text()
        self.assertIn('En attente', provisional)
        self.assertNotIn('Admis en', provisional)
        council.council_closed = True
        council.save()
        text = self.pdf(**data).pages[0].extract_text()
        for expected in ('BILAN ANNUEL', '10,00', '13,60 / 20', '16,00', '2 / 2', 'Admis en classe supérieure'):
            self.assertIn(expected, text)
        council.validation_status = 'corrected'
        council.mga = Decimal('19.5')
        council.save()
        text = self.pdf(**data).pages[0].extract_text()
        self.assertIn('19,50 / 20', text)
        self.assertIn('1 / 2', text)

    def test_annual_missing_mark_and_tie(self):
        self.three_terms()
        for i in (1, 2):
            peer = self.peer(i)
            peer.save()
            for semester in Semester.objects.filter(number__lte=4-i):
                Result.objects.create(student=peer, semester=semester, subject=self.subject, theory_marks=13)
        report = self.pdf(classe=f'{self.department.pk}:', trimestre='annuel')
        self.assertEqual(len(report.pages), 3)
        for page in report.pages[:2]:
            self.assertIn('1 / 2', page.extract_text())
        self.assertIn('Incomplet', report.pages[2].extract_text())
        self.assertIn('Non classé', report.pages[2].extract_text())

    def test_print_catalog_and_scope(self):
        from .conseil_models import CouncilSettings
        from .models import StudentConductAbsence
        from .printing import DOCUMENTS
        self.three_terms()
        self.assertEqual(len(DOCUMENTS), 11)
        CouncilSettings.objects.create(institute=self.institute, tableau_honneur=12)
        StudentConductAbsence.objects.create(student=self.student, trimestre=3, conduct_score=15)
        for slug, (label, _) in DOCUMENTS.items():
            with self.subTest(slug=slug):
                self.assertContains(self.client.get(self.menu, {'document': slug}), label)
                url = reverse('school_modules:print_document', args=[slug])
                result = self.client.get(url, dict(self.params, classe=f'{self.department.pk}:', trimestre=3))
                self.assertEqual(result.status_code, 200)
                if slug == 'resultats_trimestriels':
                    self.assertEqual(result.context['student_cards'][0]['average'], 16)
                if slug == 'fiche_inscription':
                    self.assertContains(result, 'Tarif à vérifier')
        honors = reverse('school_modules:print_document', args=['tableau_honneur'])
        # Le seuil vient de l'école : l'ancien 12/20 n'était fondé sur aucun texte.
        CouncilSettings.objects.all().delete()
        response = self.client.get(honors, dict(self.params, student=self.student.pk))
        self.assertContains(response, 'Réglez d’abord le seuil', status_code=400)

    def test_council_entry_without_manual_annual_average(self):
        from .models import AnnualAcademicResult
        url = reverse('school_modules:reinscription_admin')
        data = dict(action='upsert_result', student_id=self.student.pk, session_id=self.session.pk,
                    avg_t1='10', avg_t2='12', avg_t3='14', council_decision='admis',
                    council_closed='on', validation_status='validated')
        self.assertEqual(self.client.post(url, data).status_code, 302)
        record = AnnualAcademicResult.objects.get(student=self.student)
        self.assertEqual(record.mga, Decimal('12.4'))  # (10 + 2×12 + 2×14) / 5
        text = self.pdf(idee='MAT001', trimestre='annuel').pages[0].extract_text()
        self.assertIn('12,40 / 20', text)
        self.assertIn('Admis en classe supérieure', text)
        self.client.post(url, dict(data, avg_t1='25'))
        record.refresh_from_db()
        self.assertEqual(record.avg_t1, Decimal('10'))

    def test_quarterly_layout_and_recap(self):
        self.three_terms()
        self.assertContains(self.client.get(self.menu), 'Avec bilans par discipline')
        params = dict(idee='MAT001', modele='trimestriel', ponderation='122')
        for term in (1, 2, 3):
            page = self.pdf(**params, trimestre=term).pages[0]
            self.assertEqual((page.mediabox.width, page.mediabox.height), (595, 841))
            text = page.extract_text()
            self.assertIn('TOTAUX', text)
            self.assertIn('Assiduité', text)
            self.assertEqual('Rappel Moyenne 1er Trimestre' in text, term > 1)
            self.assertEqual('Moyenne Annuelle' in text, term == 3)
        self.assertIn('Moyenne Annuelle: 13.6', text)
        self.assertIn('Rang Annuel: 1/1', text)
        self.assertIn('En attente de validation', text)
        self.assertIn('13,60 / 20', self.pdf(**params, trimestre='annuel').pages[0].extract_text())

    def test_reference_weighting_and_empty_class_results(self):
        from .bulletins import annual_mean
        values = list(map(Decimal, ('10.60', '11.29', '12.38')))
        self.assertEqual(annual_mean(values, True), Decimal('11.59'))
        page = self.pdf(classe=f'{self.department.pk}:', modele='trimestriel', trimestre=3).pages[0]
        self.assertIn('Moyenne Annuelle: NC', page.extract_text())
        self.assertIn('Non classé', page.extract_text())

    def test_quarterly_pagination_and_french_subtotal(self):
        names = ['Composition Française', 'Expression orale', 'Orthographe', 'Anglais']
        for i, name in enumerate(names + [f'Option {i:02}' for i in range(30)]):
            subject = Subject.objects.create(name=name, subject_code=300+i, theory_marks=20,
                                             practical_marks=0, created_by=self.user)
            Result.objects.create(student=self.student, semester=self.semester, subject=subject, theory_marks=12)
        doc = self.pdf(idee='MAT001', modele='trimestriel')
        self.assertEqual(len(doc.pages), 2)
        first, second = (page.extract_text() for page in doc.pages)
        self.assertIn('Bilan Français', first)
        self.assertIn('BILAN LETTRES', first)
        self.assertNotIn('TOTAUX', first)
        self.assertIn('Option 29', second)
        self.assertIn('408', second)
