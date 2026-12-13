from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from .models import StudentExtendedProfile, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class EffectifsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:statistiques_hub')
        self.second = Department.objects.create(
            name='6ème B', short_name='6B', code=602, institute=self.institute,
        )
        Department.objects.create(name='Tle D 1 · 345', short_name='TD1', code=901, institute=self.institute)
        other = InstituteProfile.objects.create(name='Autre école')
        Department.objects.create(name='6ème Z', short_name='6Z', code=699, institute=other)

    def test_roster_and_empty_scoped_classes(self):
        page = self.client.get(self.url, {'niveau': '6ème'})
        self.assertContains(page, 'Koné Awa')
        self.assertEqual(page.context['divisions'], [('6ème A', 1), ('6ème B', 0)])
        self.assertEqual(page.context['levels'], [
            '6ème', '5ème', '4ème', '3ème', '2nde A', '2nde C', '1ère A', '1ère C',
            '1ère D', 'Tle A', 'Tle C', 'Tle D',
        ])
        page = self.client.get(self.url, {'niveau': 'Tle D'})
        self.assertEqual(page.context['divisions'], [('Tle D 1', 0)])
        self.assertNotContains(page, 'Koné Awa')
        for name in ['6ème B', '6ème Z']:
            self.assertNotContains(self.client.get(self.url, {'classe': name}), 'Koné Awa')

    def test_search_and_reports_share_status_and_division(self):
        StudentExtendedProfile.objects.create(student=self.student, niveau_label='6ème', classe_indice='A',
                                              statut_affecte='Affecté')
        for value in ['kone awa', 'mat001']:
            page = self.client.get(self.url, {'niveau': '6ème', 'classe': '6ème A', 'q': value})
            self.assertContains(page, 'Koné Awa')
            self.assertTrue(page.context['page'][0]['assigned'])
        self.assertNotContains(self.client.get(self.url, {'q': 'inconnu'}), 'MAT001')
        for tab in ('niveau_statut', 'classe_statut'):
            report = self.client.get(self.url, {'tab': tab, 'niveau': '6ème'})
            self.assertEqual(report.context['classe_totals']['a_f'], 1)
            self.assertEqual(report.context['niveau_rows'][0]['label'], '6ème')
            self.assertContains(report, 'Liste des élèves')

    def test_legacy_class_index_and_numeric_order(self):
        self.department.name = '6ème'
        self.department.save()
        StudentExtendedProfile.objects.create(student=self.student, niveau_label='6ème', classe_indice='10')
        self.second.name = '6ème 2'
        self.second.save()
        page = self.client.get(self.url, {'niveau': '6ème', 'classe': '6ème 10'})
        self.assertContains(page, 'MAT001')
        self.assertEqual(page.context['divisions'][-2:], [('6ème 2', 0), ('6ème 10', 1)])

    def test_no_listing_for_denied_module_or_archived_student(self):
        self.student.is_dropped = True
        self.student.save()
        self.assertNotContains(self.client.get(self.url), 'Koné Awa')
        UserModulePermission.objects.create(user=self.user, allowed_modules=['notes'])
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_search_and_dossier_links_in_both_lists(self):
        directory = reverse('school_modules:student_directory')
        detail = reverse('school_modules:student_dossier', args=[self.student.pk])
        self.student.temporary_id = 'PROV-582'
        self.student.roll = 'R-753'
        self.student.save()
        for url in (self.url, directory):
            for query in ('awa kone', 'PROV-582', 'R-753', 'mat001'):
                with self.subTest(url=url, query=query):
                    response = self.client.get(url, {'q': query})
                    self.assertContains(response, detail)
                    self.assertContains(response, 'Réinitialiser')
            self.assertNotContains(self.client.get(url, {'q': 'inconnu'}), detail)
        self.assertNotContains(self.client.get(directory, {'department': self.second.pk}), detail)

    def test_enrollment_only_directory(self):
        UserModulePermission.objects.create(user=self.user, allowed_modules=['inscription'], can_create=False)
        response = self.client.get(reverse('school_modules:student_directory'))
        self.assertContains(response, reverse('school_modules:student_dossier', args=[self.student.pk]))
        self.assertNotContains(response, 'Inscrire un élève')
        self.assertEqual(self.client.get(self.url).status_code, 403)
