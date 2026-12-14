from django.test import TestCase
from django.urls import reverse

from django_school_management.students.models import Student
from .tests import SchoolModulesFixtureMixin


class EnrollmentSearchTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:inscription_hub')

    def test_search_reaches_older_records_and_keeps_filters(self):
        Student.objects.bulk_create([
            Student(admission_student=self.admission_student, roll=f'R{i}',
                    registration_number=f'REG{i}', ac_session=self.session,
                    semester=self.semester, batch=self.batch)
            for i in range(50)
        ])
        filters = dict(q='awa kone', department=self.department.pk, status='registered')
        page = self.client.get(self.url, filters)
        self.assertNotContains(page, 'MAT001')
        self.assertContains(page, 'status=registered&amp;page=2#student-list')
        self.assertContains(self.client.get(self.url, dict(filters, page=2)), 'MAT001')
        result = self.client.get(self.url, dict(q='mat001'))
        self.assertContains(result, 'data-reg="MAT001"')
        self.assertContains(result, 'maxlength="20"', count=2)
        self.assertNotContains(result, 'Inscrit (Payé)')

    def test_missing_registration_and_session(self):
        Student.objects.filter(pk=self.student.pk).update(registration_number=None, temporary_id='TEMP123')
        self.assertContains(self.client.get(self.url, {'status': 'no_reg', 'q': 'temp123'}), 'TEMP123')
        self.assertNotContains(self.client.get(self.url, {'status': 'registered'}), 'TEMP123')
        Student.objects.filter(pk=self.student.pk).update(ac_session=None)
        self.assertNotContains(self.client.get(self.url, {'q': 'temp123'}), 'TEMP123')
