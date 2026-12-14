from django.contrib import messages
from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import AcademicSession
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student

from .models import UserModulePermission
from .tests import SchoolModulesFixtureMixin


class HubMatriculeTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:inscription_hub')

    def update(self, **values):
        data = {'student_id': self.student.pk, 'action': 'update_matricule', **values}
        return self.client.post(self.url, data)

    def assert_unchanged(self):
        self.student.refresh_from_db()
        self.assertEqual((self.student.registration_number, self.student.roll), ('MAT001', '001'))

    def test_partial_update_and_own_identifiers(self):
        response = self.update(registration_number=' 25ci-123a ', roll=' ')
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.student.refresh_from_db()
        self.assertEqual(self.student.registration_number, '25CI-123A')
        self.assertEqual(self.student.roll, '001')
        self.update(registration_number='25ci-123a', roll='0012')
        self.student.refresh_from_db()
        self.assertEqual(self.student.roll, '0012')

    def test_invalid_inputs(self):
        for data in ({}, {'student_id': 'abc'}, {'student_id': '9' * 50},
                     {'registration_number': 'X' * 21}, {'registration_number': 'MAT2', 'roll': 'x' * 21},
                     {'registration_number': '<script>'}, {'roll': 'abc\x00'}):
            with self.subTest(data=data):
                response = self.update(**data)
                self.assertRedirects(response, self.url, fetch_redirect_response=False)
                self.assertEqual(list(messages.get_messages(response.wsgi_request))[-1].level, messages.ERROR)
                self.assert_unchanged()

    def test_archived_duplicates_reject_entire_change(self):
        Student.objects.create(admission_student=self.admission_student, registration_number='old-ID',
                               semester=self.semester, batch=self.batch, ac_session=self.session,
                               roll='002', is_dropped=True)
        for registration, roll in [('OLD-ID', '003'), ('MAT2', '002')]:
            with self.subTest(registration=registration):
                response = self.update(registration_number=registration, roll=roll)
                self.assertEqual(response.status_code, 302)
                self.assert_unchanged()

    def test_other_school(self):
        self.user.institute = InstituteProfile.objects.create(name='Autre école', active=True, current_session=self.session)
        self.user.save(update_fields=['institute'])
        self.assertEqual(self.update(roll='008').status_code, 404)
        self.assert_unchanged()

    def test_previous_year(self):
        self.institute.current_session = AcademicSession.objects.create(year=2026, created_by=self.user)
        self.institute.save(update_fields=['current_session'])
        self.assertEqual(self.update(roll='008').status_code, 404)
        self.assert_unchanged()

    def test_read_only(self):
        UserModulePermission.objects.update_or_create(user=self.user, defaults={'can_edit': False})
        self.assertEqual(self.update(roll='008').status_code, 403)
        self.assert_unchanged()
