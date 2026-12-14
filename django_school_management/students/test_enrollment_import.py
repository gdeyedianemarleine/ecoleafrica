from io import BytesIO

from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import UserModulePermission, UserSchoolMembership
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin
from .enrollment_import import COLUMNS
from .models import Enrollment


class EnrollmentImportTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('students:enrollment_import_excel')
        self.row = ['0012', 'Exemple', 'Nouvelle inscription', 'Approuvé', '6ème',
                    self.department.name, str(self.session)]

    def upload(self, *rows, headers=COLUMNS):
        stream = BytesIO()
        book = Workbook()
        book.active.append(headers)
        for row in rows:
            book.active.append(row)
        book.save(stream)
        return self.client.post(self.url, {'file': SimpleUploadedFile('import.xlsx', stream.getvalue())})

    def test_permissions_and_method(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        permission = UserModulePermission.objects.create(
            user=self.user, allowed_modules=['inscription'], can_create=False)
        self.assertEqual(self.upload(self.row).status_code, 403)
        permission.can_create = True
        permission.allowed_modules = ['notes']
        permission.save()
        self.assertEqual(self.upload(self.row).status_code, 403)
        self.client.force_login(self.other_user)
        self.assertEqual(self.upload(self.row).status_code, 403)
        self.assertFalse(Enrollment.objects.exists())

    def test_selected_school_and_draft(self):
        other = InstituteProfile.objects.create(name='Autre école', current_session=self.session, active=True)
        dept = Department.objects.create(name='6ème Z', short_name='6Z', code=903, institute=other)
        other_row = [*self.row[:5], dept.name, self.session.year]
        self.upload(other_row)
        self.assertFalse(Enrollment.objects.exists())
        UserSchoolMembership.objects.create(user=self.user, institute=other, role='admin')
        session = self.client.session
        session['selected_school_id'] = other.pk
        session.save()
        self.upload(self.row)
        self.assertFalse(Enrollment.objects.exists())
        self.upload(other_row)
        draft = Enrollment.objects.get()
        self.assertEqual(draft.institute, other)
        self.assertEqual(draft.department, dept)
        self.assertEqual(draft.status, 'draft')
        self.assertEqual(draft.created_by, self.user)
        self.assertEqual(draft.matricule, '0012')

    def test_validation_is_atomic(self):
        for index, value in enumerate(('x' * 31, '=1+1', '?', '?', '?', 'Inconnu', '2025 - 2030')):
            row = ['002', *self.row[1:]]
            row[index] = value
            self.upload(self.row, row)
            self.assertFalse(Enrollment.objects.exists())
        self.upload(self.row, headers=(*COLUMNS, 'Nom'))
        self.upload(self.row, self.row)
        self.client.post(self.url, {'file': SimpleUploadedFile('bad.xlsx', b'invalid')})
        self.assertFalse(Enrollment.objects.exists())

    def test_existing_identifier_rolls_back_without_database_details(self):
        self.upload(self.row)
        self.assertEqual(Enrollment.objects.count(), 1)
        response = self.upload(['002', *self.row[1:]], self.row)
        self.assertEqual(Enrollment.objects.count(), 1)
        notice = str(list(get_messages(response.wsgi_request))[-1])
        self.assertIn('Import annulé', notice)
        self.assertNotIn('UNIQUE', notice)
        self.assertNotIn('0012', notice)
