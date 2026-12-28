from rest_framework.test import APITestCase

from django_school_management.academics.models import Department, Subject
from django_school_management.institute.models import InstituteProfile

from .models import GradeDeadline, LevelCoefficient
from .tests import SchoolModulesFixtureMixin


class PedagogyAPITests(SchoolModulesFixtureMixin, APITestCase):
    coefficients = '/api/v1/modules/subject-coefficients/'
    deadlines = '/api/v1/modules/grade-deadlines/'

    def setUp(self):
        self.create_base_fixtures()
        self.client.force_authenticate(self.user)

    def second_school(self):
        other = InstituteProfile.objects.create(name='Autre école', active=True, school_code='BS002')
        self.other_user.institute = other
        self.other_user.save(update_fields=['institute'])
        return other

    def test_shared_calendar_read_only_for_multiple_schools(self):
        deadline, _ = GradeDeadline.objects.update_or_create(trimestre=1, defaults={'is_locked': False})
        detail = f'{self.deadlines}{deadline.pk}/'
        self.second_school()
        self.assertEqual(self.client.get(detail).status_code, 200)
        self.assertEqual(self.client.patch(detail, {'is_locked': True}).status_code, 403)
        self.assertEqual(self.client.post(self.deadlines, {'trimestre': 2}).status_code, 201)
        # L'échéance créée appartient à l'école : le calendrier commun reste intact.
        self.assertEqual(GradeDeadline.objects.get(institute=self.institute).trimestre, 2)
        self.assertEqual(self.client.delete(detail).status_code, 403)
        deadline.refresh_from_db()
        self.assertFalse(deadline.is_locked)

    def test_coefficient_non_negative_on_creation_and_update(self):
        payload = {'department': self.department.pk, 'subject': self.subject.pk}
        self.assertEqual(self.client.post(self.coefficients, dict(payload, coefficient=-1)).status_code, 400)
        response = self.client.post(self.coefficients, dict(payload, coefficient=2))
        self.assertEqual(response.status_code, 201)
        detail = f"{self.coefficients}{response.data['id']}/"
        self.assertEqual(self.client.patch(detail, {'coefficient': -1}).status_code, 400)
        self.assertEqual(LevelCoefficient.objects.get(institute=self.institute, level="6ème", subject=self.subject).coefficient, 2)
        self.assertEqual(self.client.patch(detail, {'coefficient': 0}).status_code, 200)

    def test_foreign_subject_and_department_excluded(self):
        other = self.second_school()
        department = Department.objects.create(
            name='6ème Z', short_name='6Z', code=626, institute=other, created_by=self.other_user,
        )
        subject = Subject.objects.create(
            name='Discipline privée', subject_code=456, theory_marks=20, practical_marks=0,
            created_by=self.other_user,
        )
        for dept, discipline in [(department, self.subject), (self.department, subject)]:
            with self.subTest(department=dept.pk, subject=discipline.pk):
                payload = {'department': dept.pk, 'subject': discipline.pk, 'coefficient': 2}
                self.assertEqual(self.client.post(self.coefficients, payload).status_code, 400)
                record = LevelCoefficient.objects.create(
                    institute=dept.institute, level='6ème', subject=discipline, coefficient=2)
                detail = f'{self.coefficients}{record.pk}/'
                self.assertEqual(self.client.get(detail).status_code, 404)
                self.assertEqual(self.client.delete(detail).status_code, 404)

    def test_level_before_class_creation(self):
        data = {'level': 'Tle C', 'subject': self.subject.pk, 'coefficient': '4.5'}
        response = self.client.post(self.coefficients, data)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['level'], 'Tle C')
        self.assertEqual(self.client.post(self.coefficients, data).status_code, 400)
        self.assertEqual(self.client.post(self.coefficients, dict(data, level='Tle D')).status_code, 201)
        self.assertEqual(self.client.post(self.coefficients, dict(data, level='Tle C 1')).status_code, 400)
