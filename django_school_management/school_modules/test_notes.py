from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import Department, Semester, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result
from .models import GradeDeadline, LevelCoefficient, SubjectCoefficient, TeacherAssignment, TeacherGradeDeadline
from .tests import SchoolModulesFixtureMixin


class GradeScopeTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.school = InstituteProfile.objects.create(name='Autre école', active=True)
        self.external = Department.objects.create(name='6ème H', code=999, short_name='6H', institute=self.school)
        self.notes = reverse('school_modules:notes_hub')
        self.coeffs = reverse('school_modules:subject_coefficients')
        self.data = dict(action='save_single', semester=self.semester.pk, student=self.student.pk,
                         subject=self.subject.pk, raw_score='15')
        self.other_subject = Subject.objects.create(name='Géométrie', subject_code=202,
                                                   theory_marks=20, practical_marks=0, created_by=self.user)

    def test_coefficients_scope_and_defaults(self):
        outside = SubjectCoefficient.objects.create(department=self.external, subject=self.subject, coefficient=9)
        self.assertNotContains(self.client.get(self.coeffs), self.external.name)
        self.assertEqual(self.client.post(self.coeffs, dict(action='delete_one', coeff_id=outside.pk)).status_code, 404)
        self.assertEqual(self.client.post(self.coeffs, dict(department=self.external.pk, subject=self.subject.pk,
                                                           coefficient=8)).status_code, 404)
        self.client.post(self.coeffs, {'action': 'apply_mena_defaults'})
        outside.refresh_from_db()
        self.assertEqual(outside.coefficient, 9)
        self.assertEqual(LevelCoefficient.objects.get(institute=self.institute, level="6ème", subject=self.subject).coefficient, 3)

    def test_overview_school_scope(self):
        response = self.client.get(self.notes, dict(department=self.external.pk,
            semester=self.semester.pk, subject=self.subject.pk))
        self.assertEqual(response.status_code, 403)

    def test_teacher_scope_and_deadline(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject,
                                         department=self.department, semester=self.semester)
        other_term = Semester.objects.create(number=2)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.post(self.notes, dict(self.data, semester=other_term.pk)).status_code, 403)
        self.assertEqual(self.client.post(self.notes, dict(self.data, subject=self.other_subject.pk)).status_code, 403)
        self.client.post(self.notes, self.data)
        result = Result.objects.get(student=self.student)
        TeacherGradeDeadline.objects.create(teacher=self.teacher, trimestre=1,
                                            deadline_date=timezone.localdate()-timedelta(days=1))
        self.client.post(self.notes, dict(self.data, raw_score='2'))
        self.client.post(self.notes, dict(action='delete_grade', result_id=result.pk))
        result.refresh_from_db()
        self.assertEqual(result.total_marks, 15)
        self.assertNotContains(self.client.get(self.notes), self.other_subject.name)

    def test_weighted_averages_and_shared_lock(self):
        SubjectCoefficient.objects.create(department=self.department, subject=self.subject, coefficient=3)
        self.client.post(self.notes, self.data)
        self.client.post(self.notes, dict(self.data, subject=self.other_subject.pk, raw_score='5'))
        row = self.client.get(self.notes).context['annual_rows'][0]
        self.assertEqual(row['t1'], Decimal('12.50'))
        # Le verrou commun s'applique tant que l'école n'a pas le sien.
        GradeDeadline.objects.update_or_create(trimestre=1, defaults=dict(is_locked=True))
        result = Result.objects.get(student=self.student, subject=self.subject)
        self.client.post(self.notes, dict(action='delete_grade', result_id=result.pk))
        self.assertTrue(Result.objects.filter(pk=result.pk).exists())
        # L'école déverrouille sa propre période sans modifier le calendrier commun.
        self.client.post(self.notes, dict(action='toggle_lock_trimestre', trimestre=1))
        self.assertTrue(GradeDeadline.objects.get(institute=None, trimestre=1).is_locked)
        self.client.post(self.notes, dict(action='delete_grade', result_id=result.pk))
        self.assertFalse(Result.objects.filter(pk=result.pk).exists())
