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
