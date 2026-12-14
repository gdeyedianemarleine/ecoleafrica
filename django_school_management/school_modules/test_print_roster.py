from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import AcademicSession
from django_school_management.students.models import Student
from .models import UserModulePermission
from .tests import SchoolModulesFixtureMixin


class PrintRosterTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.menu = reverse('school_modules:impressions_hub')
        self.xlsx = reverse('school_modules:excel_students')
        self.legacy = reverse('school_modules:exports_excel_hub')
        self.pdf = reverse('school_modules:print_document', args=['bulletin'])
        self.group = f'{self.department.pk}:'
        self.filters = dict(classe=self.group, trimestre='1', format='pdf')

    def next_year(self):
        self.institute.current_session = AcademicSession.objects.create(year=2026, created_by=self.user)
        self.institute.save(update_fields=['current_session'])

    def assert_empty(self):
        for url in (self.menu, self.xlsx, self.legacy):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).context['classes'], [])
        self.assertFalse(self.client.get(self.legacy, {'autres': 1}).context['departments'])
        self.assertEqual(self.client.post(self.legacy, {'department': self.department.pk}).status_code, 400)
        for slug in ('bulletin', 'liste_classe', 'certificat_scolarite', 'badges_eleves'):
            url = reverse('school_modules:print_document', args=[slug])
            self.assertEqual(self.client.get(url, self.filters).status_code, 400)
            self.assertEqual(self.client.get(url, {'student': self.student.pk}).status_code, 400)
        response = self.client.get(self.xlsx, {'type': 'eleves_classe', 'classe': self.group})
        self.assertNotIn('Content-Disposition', response)

    def test_no_fallback_to_previous_year(self):
        self.next_year()
        self.assert_empty()
        year = self.session.pk
        self.assertTrue(self.client.get(self.menu, {'year': year, 'cycle': 'all'}).context['classes'])
        self.assertTrue(self.client.get(self.xlsx, {'year': year}).context['classes'])
        self.assertEqual(self.client.get(self.pdf, dict(self.filters, year=year))['Content-Type'], 'application/pdf')
        response = self.client.post(self.legacy, {'year': year, 'department': self.department.pk})
        self.assertIn('Content-Disposition', response)

    def test_dropped_last_pupil(self):
        Student.objects.filter(pk=self.student.pk).update(is_dropped=True)
        self.assert_empty()

    def test_archive_permissions_apply_to_direct_requests(self):
        self.next_year()
        UserModulePermission.objects.update_or_create(user=self.user, defaults={'archive_sessions': [], 'allowed_modules': ['impressions', 'notes', 'archives', 'exports_excel']})
        year = self.session.pk
        self.assertEqual(self.client.get(self.pdf, dict(self.filters, year=year)).status_code, 400)
        self.assertFalse(self.client.get(self.xlsx, {'year': year}).context['classes'])
        self.assertEqual(self.client.post(self.legacy, {'year': year}).status_code, 400)
