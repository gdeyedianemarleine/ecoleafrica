from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Enrollment
from .models import ClassCapacity, SchoolConfiguration, UserMenuPermission, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class CatalogueClassesTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.current_session = self.session
        self.institute.save()
        self.config = SchoolConfiguration.objects.create(
            institute=self.institute, enseignement='general', nommage='lettres', plan={'6ème': 1},
        )
        self.other = InstituteProfile.objects.create(name='Autre')
        self.elsewhere = Department.objects.create(name='6ème B', code=602, short_name='6B', institute=self.other)
        self.url = reverse('school_modules:classes')
        self.client.force_login(self.user)
        self.params = {'ecole': self.institute.pk, 'annee': self.session.pk}

    def test_open_scoped_class_and_ignore_stale_submission(self):
        params = dict(self.params, action='create_class', nom='6ème B')
        self.assertRedirects(self.client.post(self.url, params), self.url)
        self.client.post(self.url, params)
        self.config.refresh_from_db()
        self.assertEqual(self.config.plan, {'6ème': 2})
        self.assertEqual(self.institute.departments.count(), 2)
        self.assertTrue(self.institute.departments.filter(name=f'6ème B · {self.institute.pk}').exists())
        self.assertTrue(self.other.departments.filter(name='6ème B').exists())

    def test_numbers_and_reopening(self):
        self.config.nommage = 'chiffres'
        self.config.plan = {}
        self.config.save()
        before = self.institute.departments.count()
        self.client.post(self.url, dict(self.params, action='create_class', nom='6ème A'))
        self.assertEqual(self.institute.departments.count(), before)
        self.client.post(self.url, dict(self.params, action='create_class', nom='6ème 1'))
        self.assertTrue(self.institute.departments.filter(name='6ème 1').exists())
        self.config.nommage = 'lettres'
        self.config.save()
        self.client.post(self.url, dict(self.params, action='create_class', nom='6ème A'))
        self.assertEqual(self.institute.departments.count(), before + 1)
        self.config.refresh_from_db()
        self.assertEqual(self.config.plan, {'6ème': 1})

    def test_count_capacity_and_tenant(self):
        default = ClassCapacity.objects.create(department=self.department, max_students=4)
        response = self.client.get(self.url)
        self.assertEqual(response.context['count'], 1)
        self.assertEqual(response.context['rows'][0]['free'], 3)
        self.assertEqual(response.context['total'], 1)
        params = dict(self.params, action='set_capacity', classe=self.department.pk, places=1)
        self.assertEqual(self.client.post(self.url, dict(params, classe=self.elsewhere.pk)).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(params, ecole=self.other.pk)).status_code, 403)
        self.client.post(self.url, dict(params, annee=99999))
        self.assertEqual(ClassCapacity.objects.count(), 1)
        self.assertRedirects(self.client.post(self.url, params), self.url)
        self.assertContains(self.client.get(self.url, {'etat': 'pleines'}), 'Complète')
        self.assertEqual(self.client.get(self.url, {'etat':'libres'}).context['rows'], [])
        default.refresh_from_db()
        self.assertEqual(default.max_students, 4)
        self.client.post(self.url, dict(params, places=-1))
        self.assertEqual(ClassCapacity.objects.get(ac_session=self.session).max_students, 1)

    def test_occupied_places_include_confirmed_enrollments(self):
        for status in ['approved', 'completed', 'draft']:
            Enrollment.objects.create(
                institute=self.institute, academic_session=self.session, department=self.department,
                level='6eme', full_name='Élève', status=status,
            )
        self.assertEqual(self.client.get(self.url).context['count'], 2)
        params = dict(self.params, action='set_capacity', classe=self.department.pk, places=1)
        self.assertContains(self.client.post(self.url, params, follow=True), 'compte déjà 2 élèves')
        self.assertFalse(ClassCapacity.objects.exists())

    def test_read_only_and_denial(self):
        UserModulePermission.objects.create(
            user=self.user, allowed_modules=['profs', 'parametrage', 'inscription'], can_create=False, can_edit=False,
        )
        self.assertNotContains(self.client.get(self.url), 'Ouvrir aux inscriptions')
        self.assertEqual(self.client.post(self.url, dict(self.params, action='create_class', nom='5ème A')).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(self.params, action='set_capacity', classe=self.department.pk, places=5)).status_code, 403)
        UserMenuPermission.objects.create(institute=self.institute, user=self.user, menu_item='profs', granted=False)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_level_search_and_links_before_form(self):
        Department.objects.create(name='5ème C', code=503, short_name='5C', institute=self.institute)
        response = self.client.get(self.url, {'niveau': '6ème', 'q': '6eme a'})
        self.assertEqual([r['department'] for r in response.context['rows']], [self.department])
        self.assertContains(response, f'?classe={self.department.pk}#annuaire')
        self.assertContains(response, f'?classe={self.department.pk}#catalogue')
        html = response.content.decode()
        self.assertLess(html.index('id="liste"'), html.index('id="ouvrir"'))
