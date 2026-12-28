from django.test import TestCase
from django.urls import reverse

from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student
from .models import ClassCapacity, StudentExtendedProfile
from .tests import SchoolModulesFixtureMixin


class EnrollmentEdits(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:modif_inscription')
        self.profile, _ = StudentExtendedProfile.objects.update_or_create(
            student=self.student, defaults=dict(transport=True, cantine=True, lv2='Allemand'))

    def edit(self, **data):
        return self.client.post(self.url, dict(student_id=self.student.pk, action='update_profile', **data))

    def test_partial(self):
        self.assertContains(self.client.get(self.url), 'Transport scolaire')
        self.edit(matricule='mat234', cantine='off', lv2='aucune')
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.transport)
        self.assertFalse(self.profile.cantine)
        self.assertEqual(self.profile.lv2, '')
        self.assertEqual(self.profile.student.registration_number, 'MAT234')
        # Un droit d'examen payé passe désormais par le guichet : la fiche n'en change plus le montant.
        self.edit(droit_examen_paye='2000')
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.droit_examen_paye, 0)

    def test_move_and_capacity(self):
        self.edit(niveau_label='4ème', classe_indice='B')
        self.student.refresh_from_db()
        self.assertEqual(self.student.batch.department.name, '4ème B')
        ClassCapacity.objects.create(department=self.department, max_students=0)
        self.edit(niveau_label='6ème', classe_indice='A', gender='M')
        self.admission_student.refresh_from_db()
        self.assertEqual(self.admission_student.choosen_department.name, '4ème B')
        self.assertEqual(self.admission_student.gender, 'F')

    def test_invalid(self):
        self.edit(niveau_label='3ème', gender='M', droit_examen_paye='-1')
        self.admission_student.refresh_from_db()
        self.assertEqual(self.admission_student.choosen_department, self.department)
        self.assertEqual(self.admission_student.gender, 'F')

    def test_school(self):
        self.user.institute = InstituteProfile.objects.create(name='Autre école', active=True)
        self.user.save()
        self.assertEqual(self.edit(gender='M').status_code, 404)

    def test_contact(self):
        self.client.post(reverse('school_modules:inscription_complete'), dict(
            nom='TEST', prenoms='Élève', niveau_label='6ème', classe_indice='A', idsexe='F',
            date_naissance='2013-01-01', matricule='TEST12', contact_pere='0700000001',
            contact_mere='+225 0700000002', correspondant_type='MERE', telephonewh='0700000003'))
        student = Student.objects.get(registration_number='TEST12')
        self.assertEqual(student.guardian_mobile, '0700000002')
        self.assertEqual(student.admission_student.choosen_department, self.department)
