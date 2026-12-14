from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Batch, Department
from django_school_management.result.models import SubjectGroup
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin


class ActiveClassesTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.empty = Department.objects.create(name='6ème Vide', short_name='6V', institute=self.institute, code=670)
        Batch.objects.create(year=self.session, department=self.empty, number=4)
        for dept in (self.empty, self.department):
            SubjectGroup.objects.create(department=dept, semester=self.semester)

    def test_operational_views_and_configuration(self):
        for route in ('result:result_entry', 'result:result_home', 'result:subject_groups',
                      'academics:batch_list', 'students:student_list', 'students:all_student'):
            with self.subTest(route=route):
                page = self.client.get(reverse(route))
                self.assertContains(page, self.department.name)
                self.assertNotContains(page, self.empty.name)
        for route in ('academics:create_batch', 'result:create_subject_group'):
            self.assertContains(self.client.get(reverse(route)), self.empty.name)

    def test_no_active_student(self):
        url = reverse('students:students_by_dept', args=[self.department.pk])
        report = reverse('students:counsel_monthly_report_typed', args=['json'])
        self.assertContains(self.client.get(url), self.department.name)
        self.assertEqual(list(self.client.get(report).json()['data']['departmental_records']), [self.department.name])
        self.student.is_dropped = True
        self.student.save()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(report).json()['data']['departmental_records'], {})
        for route in ('result:result_home', 'academics:batch_list', 'students:student_list'):
            self.assertNotContains(self.client.get(reverse(route)), self.department.name)

    def test_analytics_and_archive_filters(self):
        self.assertNotContains(self.client.get(reverse('students:alumnus')), self.empty.name)
        for route in ('students_api:student-analytics', 'students_api:admission-statistics'):
            page = self.client.get(reverse(route))
            self.assertEqual(page.status_code, 200)
            self.assertIn(self.department.name, str(page.json()))
            self.assertNotIn(self.empty.name, str(page.json()))

    def test_current_api_list_follows_the_last_enrollment(self):
        endpoint = reverse('students_api:student-list')
        self.assertContains(self.client.get(endpoint), self.student.registration_number)
        self.student.is_dropped = True
        self.student.save()
        self.assertNotContains(self.client.get(endpoint), self.student.registration_number)
        data = self.client.get(reverse('students_api:admission-statistics')).json()
        self.assertEqual(data['department_stats'], [])
