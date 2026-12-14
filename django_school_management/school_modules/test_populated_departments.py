from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department, AcademicSession, Batch
from django_school_management.students.models import Student
from .models import TeacherAssignment, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class PopulatedDepartmentsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.current_session = self.session
        self.institute.onboarding_completed = True
        self.institute.save()
        self.empty = Department.objects.create(name='6ème B', short_name='6B', code=602, institute=self.institute)
        self.batch_b = Batch.objects.create(department=self.empty, year=self.session, number=1)
        self.client.force_login(self.user)

    def test_dashboard_by_role_and_year(self):
        for role in ('admin', 'director', 'fondateur', 'directeur_general', 'directeur_etudes',
                     'academic_officer', 'educateur', 'secretaire'):
            with self.subTest(role=role):
                self.user.requested_role = role
                self.user.save()
                response = self.client.get('/dashboard/')
                self.assertEqual(response.context['total_departments'], 1)
        self.institute.current_session = AcademicSession.objects.create(year=2035)
        self.institute.save()
        self.assertEqual(self.client.get('/dashboard/').context['total_departments'], 0)

    def test_teacher_scope_and_timetable_only(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=self.batch_b)
        self.assertEqual(self.client.get('/dashboard/').context['total_departments'], 0)
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=self.batch)
        self.assertEqual(self.client.get('/dashboard/').context['total_departments'], 1)
        UserModulePermission.objects.create(user=self.other_user, allowed_modules=['emploi_du_temps'])
        response = self.client.get(reverse('school_modules:timetable_hub'))
        self.assertEqual(list(response.context['departments']), [self.department])
        self.assertFalse(response.context['space'].students.exists())
        Student.objects.filter(pk=self.student.pk).update(is_alumni=True)
        self.assertFalse(self.client.get(reverse('school_modules:timetable_hub')).context['departments'])

    def test_reporting_filters(self):
        for route in ('fee_invoice_list', 'recherche_globale', 'controle_desps'):
            with self.subTest(route=route):
                response = self.client.get(reverse('school_modules:' + route))
                self.assertEqual(list(response.context['departments']), [self.department])
        response = self.client.get(reverse('school_modules:finance_reports'))
        self.assertEqual(list(response.context['classes']), [self.batch])
