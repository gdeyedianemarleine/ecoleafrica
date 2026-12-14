from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Subject
from django_school_management.accounts.services.user_creation import MATIERES
from django_school_management.curriculum.models import SubjectTemplate
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import SubjectGroup

from .disciplines import DISCIPLINES, SECONDARY, discipline_name
from .models import SubjectCoefficient, TeacherAssignment
from .planning import school_subjects
from .shared_subjects import populate_subjects
from .tests import SchoolModulesFixtureMixin


class SharedCatalogueTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:matieres')

    def test_seed_preserves_local_subject_and_is_idempotent(self):
        other = InstituteProfile.objects.create(name='Autre école', active=True)
        self.subject.name = 'Maths'
        self.subject.theory_marks = 15
        self.subject.practical_marks = 5
        self.subject.save()
        catalog, created = populate_subjects()
        self.assertEqual(created, 19)
        self.assertEqual(len(SECONDARY), 14)
        self.assertEqual(set(MATIERES) - {'NEANT'}, set(catalog))
        self.assertNotEqual(catalog['Français'].subject_code, self.subject.subject_code)
        self.assertEqual(populate_subjects(), (catalog, 0))
        self.assertEqual(SubjectTemplate.objects.filter(code__startswith="EA-CI-SEC-").count(), 19)
        self.assertEqual(set(school_subjects(other)), set(catalog.values()))
        self.assertEqual(set(school_subjects(self.institute)),
                         set(catalog.values()) - {catalog['Mathématiques']} | {self.subject})
        self.subject.refresh_from_db()
        self.assertEqual((self.subject.name, self.subject.theory_marks, self.subject.practical_marks),
                         ('Maths', 15, 5))
        for model in (SubjectGroup, SubjectCoefficient, TeacherAssignment):
            self.assertFalse(model.objects.exists())

    def test_reuse_existing_shared_alias_and_search(self):
        svt = Subject.objects.create(name='S.V.T.', subject_code=301, theory_marks=10, practical_marks=10)
        catalog, created = populate_subjects()
        self.assertEqual(created, 18)
        self.assertEqual(catalog['SVT'], svt)
        self.assertEqual(catalog['SVT'].theory_marks, 10)
        for query, name in [('sciences de la vie', 'SVT'), ('E.P.S.', 'EPS'), ('TICE', 'Informatique'),
                            ('HG', 'Histoire-Géographie'), ('citoyenneté', 'EDHC')]:
            response = self.client.get(self.url, {'q': query})
            self.assertEqual(response.context['subjects'], [catalog[name]], query)
        response = self.client.get(self.url, {'famille': 'Composantes du français'})
        self.assertEqual(len(response.context['subjects']), 3)
        self.assertEqual(len(self.client.get(self.url).context['subjects']), len(DISCIPLINES))

    def test_long_names_are_duplicates_but_french_components_are_distinct(self):
        populate_subjects()
        for name in ('Éducation physique et sportive', 'S.V.T.', 'Physique Chimie', 'Histoire Géographie'):
            response = self.client.post(self.url, dict(action='create_subject', ecole=self.institute.pk,
                                                      nom=name, theorie=20, pratique=0))
            self.assertContains(response, 'existe déjà')
        self.assertNotEqual(discipline_name('Français'), discipline_name('Composition française'))
