from datetime import date

from django.core.exceptions import ValidationError
from django.test import TestCase

from django_school_management.academics.models import AcademicSession
from django_school_management.school_modules.models import ClassCapacity
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin
from .enrollment_views import _create_student_from_enrollment
from .models import AdmissionStudent, Enrollment, Student


class EnrollmentConversionTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.data = dict(
            institute=self.institute, department=self.department, academic_session=self.session,
            full_name='Élève Exemple', gender='F', date_of_birth=date(2013, 5, 2), level='6eme',
            place_of_birth='Bouaké', assigned_status='Y', status='submitted',
        )
        self.record = Enrollment.objects.create(**self.data, matricule='INS-01')

    def test_actual_year_and_contacts_and_retry(self):
        self.record.academic_session = AcademicSession.objects.create(year=2031)
        self.record.save()
        self.record.guardians.create(full_name='Parent Exemple', phone='+2250102030405',
                                     relation='mother', is_primary=True)
        stale = Enrollment.objects.get(pk=self.record.pk)
        student = _create_student_from_enrollment(self.record, self.user)
        self.assertEqual(student, _create_student_from_enrollment(stale, self.user))
        self.assertEqual(Student.objects.count(), 2)
        self.assertEqual(student.registration_number, 'INS-01')
        self.assertEqual(student.batch.year, self.record.academic_session)
        self.assertEqual(student.ac_session, self.record.academic_session)
        self.assertEqual(student.admission_student.choosen_department, self.department)
        self.assertTrue(student.admission_student.assigned_as_student)
        self.assertEqual(student.admission_student.name, self.record.full_name)
        self.assertEqual(student.admission_student.date_of_birth, self.record.date_of_birth)
        self.assertEqual(student.guardian_mobile, '0102030405')
        self.assertEqual(student.extended_profile.contact_mere, '0102030405')
        self.assertEqual(student.extended_profile.statut_affecte, 'Affecté')
        self.assertEqual(student.extended_profile.lieu_naissance, 'Bouaké')

    def test_capacity_and_duplicate(self):
        limit = ClassCapacity.objects.create(department=self.department, ac_session=self.session, max_students=1)
        with self.assertRaisesMessage(ValidationError, 'maximum'):
            _create_student_from_enrollment(self.record, self.user)
        self.assertEqual(AdmissionStudent.objects.count(), 1)
        limit.delete()
        _create_student_from_enrollment(self.record, self.user)
        duplicate = Enrollment.objects.create(**self.data, matricule='INS-02')
        with self.assertRaisesMessage(ValidationError, 'déjà inscrit'):
            _create_student_from_enrollment(duplicate, self.user)
        self.assertEqual(AdmissionStudent.objects.count(), 2)

    def test_mismatched_batch_and_duplicate_registration(self):
        self.record.batch = self.batch
        self.record.academic_session = AcademicSession.objects.create(year=2031)
        self.record.save()
        with self.assertRaisesMessage(ValidationError, 'groupe'):
            _create_student_from_enrollment(self.record, self.user)
        self.record.batch = None
        self.record.matricule = self.student.registration_number
        self.record.save()
        with self.assertRaisesMessage(ValidationError, 'Matricule'):
            _create_student_from_enrollment(self.record, self.user)
        self.assertEqual(AdmissionStudent.objects.count(), 1)
