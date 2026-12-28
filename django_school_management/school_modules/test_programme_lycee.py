from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import SubjectGroup
from .models import SubjectCoefficient, UserModulePermission
from .programme_lycee import LEVELS
from .shared_subjects import populate_subjects
from .tests import SchoolModulesFixtureMixin


class ProgrammeLyceeTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.catalog, _ = populate_subjects()
        self.classes = {k: Department.objects.create(
            name=f'{v} 1', short_name=k[:5], code=800+i, institute=self.institute
        ) for i, (k, v) in enumerate(LEVELS.items())}
        self.url = reverse('school_modules:programme_lycee')
        self.path = self.url + '?niveau=1ereC'
        self.data = dict(action='add_lycee', ecole=self.institute.pk, niveau='1ereC',
                         classes=[self.classes['1ereC'].pk], trimestres=[1, 2, 3],
                         matieres=[self.subject.pk, self.catalog['Philosophie'].pk])

    def test_models_and_divisions(self):
        self.assertEqual(len(self.classes), 9)
        Department.objects.create(name='2nde AB 1', code=951, short_name='AB', institute=self.institute)
        for key, department in self.classes.items():
            self.add_pupil(department)
            response = self.client.get(self.url, {'niveau': key})
            self.assertEqual(response.context['classes'], [department])
            names = [item.choice_label for item in response.context['core']]
            self.assertEqual('Philosophie' in names, not key.startswith('2nde'))
            self.assertEqual('Physique-Chimie' in names, key != 'TleA')
            self.assertIn('SVT', names)
            self.assertNotIn('EDHC', names)
            self.assertNotIn('Espagnol', names)
            self.assertContains(response, 'Espagnol')
        self.assertEqual(self.client.get(self.url, {'niveau': 'TleB'}).status_code, 404)

    def test_local_seconde_d_is_listed_in_roster(self):
        response = self.client.get(reverse('school_modules:statistiques_hub'), {'niveau': '2nde D'})
        self.assertIn('2nde D', response.context['levels'])
        self.assertEqual(response.context['divisions'], [])

    def test_batch_respects_selection_and_existing_alias(self):
        first = self.classes['1ereC']
        second = Department.objects.create(name='1ère C B · 99', code=928, short_name='CB', institute=self.institute)
        self.add_pupil(first)
        self.add_pupil(second)
        alias = Subject.objects.create(name='Maths', subject_code=987, created_by=self.user,
                                       theory_marks=20, practical_marks=0)
        group = SubjectGroup.objects.create(department=first, semester=self.semester)
        group.subjects.add(self.subject, self.catalog['Anglais'])
        SubjectCoefficient.objects.create(department=first, subject=alias, coefficient=4)
        payload = dict(self.data, classes=[first.pk, second.pk], trimestres=[1, 3],
                       matieres=[alias.pk, self.catalog['Espagnol'].pk])
        for _ in range(2):
            self.assertRedirects(self.client.post(self.path, payload), self.path)
        self.assertEqual(SubjectGroup.objects.count(), 4)
        self.assertEqual(SubjectGroup.objects.filter(subjects=self.catalog['Espagnol']).count(), 4)
        self.assertEqual(group.subjects.count(), 3)
        self.assertFalse(group.subjects.filter(pk=alias.pk).exists())
        self.assertEqual(SubjectGroup.objects.filter(subjects=alias).count(), 3)
        self.assertEqual(SubjectCoefficient.objects.get().coefficient, 4)
        self.assertFalse(SubjectGroup.objects.filter(semester__number=2).exists())

    def test_mismatched_scope_or_subject_cannot_write(self):
        school = InstituteProfile.objects.create(name='Autre école', active=True)
        outside = Department.objects.create(name='1ère C 2', code=907, short_name='C2', institute=school)
        for changes in [dict(classes=[outside.pk]), dict(classes=[self.classes['1ereD'].pk]),
                        dict(matieres=[self.catalog['EDHC'].pk]), dict(trimestres=[4])]:
            response = self.client.post(self.path, dict(self.data, **changes))
            self.assertTrue(response.context['form'].errors)
        for changes in [dict(ecole=school.pk), dict(niveau='TleA')]:
            self.assertEqual(self.client.post(self.path, dict(self.data, **changes)).status_code, 403)
        self.assertFalse(SubjectGroup.objects.exists())

    def test_permissions(self):
        UserModulePermission.objects.create(user=self.user, allowed_modules=['profs'], can_create=False)
        self.assertContains(self.client.get(self.path), 'Consultation seule')
        self.assertEqual(self.client.post(self.path, self.data).status_code, 403)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.path).status_code, 403)
