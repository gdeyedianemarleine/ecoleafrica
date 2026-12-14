"""Les imports et l’ORM doivent appliquer les règles des pages de gestion."""
from datetime import time

from django.core.exceptions import ValidationError
from django.test import TestCase

from django_school_management.academics.models import AcademicSession, Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.teachers.models import Teacher
from .models import (
    ProfesseurPrincipal, SchoolConfiguration, TeacherAssignment, TeacherUnavailability, TimetableSlot,
)
from .tests import SchoolModulesFixtureMixin


class TeachingIntegrityTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.second = Department.objects.create(name='6ème B', short_name='6B', code=602, institute=self.institute)
        self.colleague = Teacher.objects.create(employee_id='T002', name='Koffi', institute=self.institute,
                                                 designation=self.designation)
        self.lesson = dict(department=self.department, teacher=self.teacher, subject=self.subject, room='Salle 1',
                           day_of_week=1, start_time=time(8), end_time=time(9))

    def test_generated_class_and_institute_year(self):
        AcademicSession.objects.create(year=2032)
        SchoolConfiguration.objects.create(institute=self.institute, enseignement='general',
                                           nommage='lettres', plan={'6ème': 2})
        principal = ProfesseurPrincipal.objects.create(department=self.department, teacher=self.teacher, classe_indice='a')
        self.assertEqual(principal.ac_session_id, self.session.pk)
        self.assertEqual(principal.class_label, '6ème A')
        for index in ('', 'A', 'B'):
            with self.subTest(index=index), self.assertRaises(ValidationError):
                ProfesseurPrincipal.objects.create(department=self.department, teacher=self.colleague, classe_indice=index)
        with self.assertRaises(ValidationError):
            ProfesseurPrincipal.objects.create(department=self.second, teacher=self.teacher)

    def test_named_division_without_plan_and_series_without_index(self):
        from .teaching_rules import has_class_index
        self.assertTrue(has_class_index(self.department))
        first = ProfesseurPrincipal.objects.create(teacher=self.teacher, department=self.department, classe_indice='A')
        self.assertEqual(first.classe_indice, '')
        with self.assertRaises(ValidationError):
            ProfesseurPrincipal.objects.create(teacher=self.colleague, department=self.department, classe_indice='B')
        for name, expected in [('Tle A', False), ('Tle A 2 · 42', True), ('1ère C', False),
                               ('2nde C Z', True), ('6ème 26', True), ('6e B', True), ('CP1', False)]:
            self.assertEqual(has_class_index(Department(name=name)), expected)

    def test_batch_and_accent_variants(self):
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=self.batch)
        alias = Subject.objects.create(name=' MATHEMATIQUES ', subject_code=420, theory_marks=20,
                                       practical_marks=0, created_by=self.user)
        for teacher in (self.teacher, self.colleague):
            with self.subTest(teacher=teacher), self.assertRaises(ValidationError):
                TeacherAssignment.objects.create(teacher=teacher, subject=alias, department=self.department)
        self.assertEqual(TeacherAssignment.objects.count(), 1)

    def test_selecting_subject_and_alias_invalidates_preview(self):
        from types import SimpleNamespace
        from .planning import BulkAssignmentForm
        from .workspace import workspace
        alias = Subject.objects.create(name='Mathematiques', subject_code=413, theory_marks=20, practical_marks=0)
        form = BulkAssignmentForm({'department':[self.department.pk], 'subjects':[self.subject.pk, alias.pk]},
                                  space=workspace(SimpleNamespace(user=self.user, session={})), teacher=self.teacher)
        self.assertFalse(form.is_valid())
        self.assertIn('même discipline', str(form.errors['subjects']))

    def test_room_conflict_same_school_only(self):
        first = TimetableSlot.objects.create(**self.lesson)
        first.save()
        concurrent = dict(self.lesson, department=self.second, teacher=self.colleague, room=' salle   1 ')
        with self.assertRaisesMessage(ValidationError, 'salle'):
            TimetableSlot.objects.create(**concurrent)
        TimetableSlot.objects.create(**dict(concurrent, start_time=time(9), end_time=time(10)))
        school = InstituteProfile.objects.create(name='Autre établissement')
        dept = Department.objects.create(name='6ème C', short_name='6C', code=603, institute=school)
        other_subject = Subject.objects.create(name='Physique', subject_code=421, theory_marks=20, practical_marks=0)
        TimetableSlot.objects.create(**dict(concurrent, department=dept, teacher=None, subject=other_subject))
        with self.assertRaisesMessage(ValidationError, 'matière'):
            TimetableSlot.objects.create(**dict(concurrent, day_of_week=2, department=dept, teacher=None))

    def test_timetable_excludes_previous_session_and_transferred_subjects(self):
        from types import SimpleNamespace
        from .planning import visible_slots
        from .workspace import workspace

        def slots(user):
            return visible_slots(workspace(SimpleNamespace(user=user, session={})))

        self.other_user.institute = self.institute
        self.other_user.requested_role = 'student'
        self.other_user.employee_or_student_id = self.student.registration_number
        self.other_user.save()
        subject = Subject.objects.create(name='Arts', subject_code=490, theory_marks=20, practical_marks=0,
                                         created_by=self.other_user)
        TimetableSlot.objects.create(**dict(self.lesson, subject=subject))
        self.assertTrue(slots(self.other_user).exists())
        self.institute.current_session = AcademicSession.objects.create(year=2030)
        self.institute.save()
        self.assertFalse(slots(self.other_user).exists())
        self.assertFalse(slots(self.user).exists())
        self.institute.current_session = self.session
        self.institute.save()
        self.assertTrue(slots(self.user).exists())
        self.other_user.institute = InstituteProfile.objects.create(name='Autre établissement')
        self.other_user.save()
        self.assertFalse(slots(self.user).exists())

    def test_unavailability_conflicts_both_ways(self):
        block = dict(teacher=self.teacher, day_of_week=1, start_time=time(8, 30), end_time=time(9))
        TeacherUnavailability.objects.create(**block)
        with self.assertRaisesMessage(ValidationError, 'indisponible'):
            TimetableSlot.objects.create(**self.lesson)
        TimetableSlot.objects.create(**dict(self.lesson, start_time=time(9), end_time=time(10)))
        with self.assertRaisesMessage(ValidationError, 'cours'):
            TeacherUnavailability.objects.create(**dict(block, start_time=time(9), end_time=time(10)))
        with self.assertRaises(ValidationError):
            TeacherUnavailability.objects.update(end_time=time(11))
        with self.assertRaises(ValidationError):
            TimetableSlot.objects.update(room='Salle 2')

    def test_distinct_terms_one_teacher_and_last_assignment_protected(self):
        from django_school_management.academics.models import Semester
        second = Semester.objects.create(number=2, created_by=self.user)
        values = dict(department=self.department, teacher=self.teacher, subject=self.subject)
        first_term = TeacherAssignment.objects.create(**values, semester=self.semester)
        next_term = TeacherAssignment.objects.create(**values, semester=second)
        with self.assertRaises(ValidationError):
            TeacherAssignment.objects.create(**values)
        with self.assertRaises(ValidationError):
            TeacherAssignment.objects.create(**dict(values, teacher=self.colleague), semester=second)
        TimetableSlot.objects.create(**self.lesson)
        self.client.force_login(self.user)
        path = '/api/v1/modules/teacher-assignments/'
        self.assertEqual(self.client.delete(f'{path}{first_term.pk}/').status_code, 204)
        self.assertEqual(self.client.delete(f'{path}{next_term.pk}/').status_code, 400)
        self.assertEqual(TeacherAssignment.objects.get().pk, next_term.pk)

    def test_api_read_only_for_assignment_and_timetable(self):
        from .models import UserModulePermission
        self.client.force_login(self.user)
        UserModulePermission.objects.create(user=self.user, allowed_modules=['notes', 'profs', 'emploi_du_temps'],
                                            can_create=False, can_edit=False, can_delete=False)
        assignment = TeacherAssignment.objects.create(department=self.department, teacher=self.teacher, subject=self.subject)
        lesson = TimetableSlot.objects.create(**self.lesson)
        for name, obj in [('teacher-assignments', assignment), ('timetable', lesson)]:
            path = f'/api/v1/modules/{name}/'
            detail = f'{path}{obj.pk}/'
            with self.subTest(name=name):
                self.assertEqual(self.client.get(detail).status_code, 200)
                self.assertEqual(self.client.post(path, {}).status_code, 403)
                self.assertEqual(self.client.patch(detail, {}, content_type='application/json').status_code, 403)
                self.assertEqual(self.client.delete(detail).status_code, 403)

    def test_subject_specialty_alone_never_opens_student_records(self):
        from types import SimpleNamespace
        from .workspace import workspace
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject)
        space = workspace(SimpleNamespace(user=self.other_user, session={}))
        self.assertFalse(space.students.exists())
        self.assertFalse(space.departments.exists())
