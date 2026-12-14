from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result
from .coefficients import weights_for
from .family_study import _grades
from .models import LevelCoefficient, SubjectCoefficient, UserModulePermission
from .services_reinscription import compute_student_trimester_averages
from .tests import SchoolModulesFixtureMixin


class LevelWeightsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:subject_coefficients')
        self.other = InstituteProfile.objects.create(name='Autre établissement', active=True)
        self.second = self.add_class('6ème B')
        self.field = f'coef_{self.subject.pk}'
        self.payload = dict(action='save_grid', ecole=self.institute.pk, level='6ème')

    def add_class(self, name):
        return Department.objects.create(name=name, short_name='Z', code=912, institute=self.institute)

    def test_same_level_current_and_future_classes_but_not_other_series(self):
        self.assertRedirects(self.client.post(self.url, {**self.payload, self.field:'2,5'}),
                             self.url + '?level=6%C3%A8me')
        for dept in [self.department, self.second, self.add_class('6ème 3 · 17')]:
            self.assertEqual(weights_for(self.institute, dept.pk)[self.subject.pk], Decimal('2.5'))
        self.client.post(self.url, {**self.payload, 'level':'1ère C', self.field:'5'})
        c, d = self.add_class('1ère C 2'), self.add_class('1ère D 2')
        self.assertEqual(weights_for(self.institute, c.pk)[self.subject.pk], 5)
        self.assertEqual(weights_for(self.institute, d.pk), {})
        self.assertEqual(weights_for(self.other), {})
        self.assertEqual(LevelCoefficient.objects.count(), 2)

    def test_resolve_legacy_conflict_and_restore(self):
        for dept, value in [(self.department, 2), (self.second, 3)]:
            SubjectCoefficient.objects.create(department=dept, subject=self.subject, coefficient=value)
        self.assertContains(self.client.get(self.url, {'level':'6ème'}), 'Écart à résoudre')
        self.client.post(self.url, {**self.payload, self.field:'0'})
        self.assertEqual(set(weights_for(self.institute).values()), {Decimal(0)})
        self.client.post(self.url, dict(self.payload, action='delete_level', subject=self.subject.pk))
        self.assertEqual(set(weights_for(self.institute).values()), {Decimal(2), Decimal(3)})
        self.assertEqual(SubjectCoefficient.objects.count(), 2)

    def test_batch_is_atomic_and_stale_submission_rejected(self):
        alt = Subject.objects.create(name='Anglais', subject_code=955, theory_marks=20, practical_marks=0)
        self.client.post(self.url, {**self.payload, self.field:'3', f'coef_{alt.pk}':'-1'})
        self.assertFalse(LevelCoefficient.objects.exists())
        revision = self.client.get(self.url).context['revision']
        self.client.post(self.url, {**self.payload, self.field:'4'})
        self.client.post(self.url, {**self.payload, 'revision':revision, self.field:'9'})
        self.assertEqual(LevelCoefficient.objects.get().coefficient, 4)

    def test_family_bulletin_and_annual_calculation_agree(self):
        alt = Subject.objects.create(name='Anglais', subject_code=955, theory_marks=20, practical_marks=0)
        for subject, mark in [(self.subject, 16), (alt, 8)]:
            Result.objects.create(student=self.student, semester=self.semester, subject=subject,
                                  theory_marks=mark, practical_marks=0)
        self.client.post(self.url, {**self.payload, self.field:'3', f'coef_{alt.pk}':'1'})
        family = _grades(self.institute, self.student, self.department.pk, False)
        self.assertEqual(family['study_average'], 14)
        self.assertEqual(compute_student_trimester_averages(self.student)[3], 14)
        page = self.client.get(reverse('school_modules:print_document', args=['bulletin']), {'student': self.student.pk})
        self.assertEqual(page.context['student_cards'][0]['average'], 14)
        self.assertEqual(self.client.get(reverse('school_modules:notes_hub')).context['annual_rows'][0]['annual_avg'], 14)

    def test_school_and_permissions(self):
        self.assertEqual(self.client.post(self.url, dict(self.payload, ecole=self.other.pk)).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(self.payload, level='6ème B')).status_code, 404)
        UserModulePermission.objects.create(user=self.user, allowed_modules=['parametrage'], can_edit=False)
        self.assertEqual(self.client.post(self.url, {**self.payload, self.field:'4'}).status_code, 403)
        self.assertFalse(LevelCoefficient.objects.exists())
