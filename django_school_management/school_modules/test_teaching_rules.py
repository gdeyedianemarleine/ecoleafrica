from datetime import time

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import AcademicSession, Department, Subject
from django_school_management.teachers.models import Teacher
from .models import ProfesseurPrincipal, TeacherAssignment, TimetableSlot
from .tests import SchoolModulesFixtureMixin


class TeachingRulesTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.current_session = self.session
        self.institute.save()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:profs_hub')
        self.second = Department.objects.create(name='6ème B', short_name='6B', code=602, institute=self.institute)
        self.other = Teacher.objects.create(name='Autre', employee_id='EMP-002', institute=self.institute,
                                            designation=self.designation)
        self.pp = dict(action='assign_pp', teacher=self.teacher.pk, department=self.department.pk,
                       classe_indice='A', ac_session=self.session.pk)

    def test_principal_no_silent_replacement_or_second_class(self):
        # Ancien mode où un niveau regroupe des divisions indiquées séparément.
        self.department.name = '6ème'
        self.department.save(update_fields=['name'])
        self.client.post(self.url, self.pp)
        for changes in (dict(teacher=self.other.pk), dict(classe_indice='B'), dict(department=self.second.pk),
                        dict(teacher=self.other.pk, classe_indice='', ac_session='')):
            result = self.client.post(self.url, dict(self.pp, **changes), follow=True)
            self.assertContains(result, 'déjà')
            self.assertEqual(ProfesseurPrincipal.objects.get().teacher_id, self.teacher.pk)
        self.client.post(self.url, dict(self.pp, classe_indice='B', teacher=self.other.pk))
        self.assertEqual(ProfesseurPrincipal.objects.count(), 2)

    def test_api_implicit_year_and_patch(self):
        path = '/api/v1/modules/professeurs-principaux/'
        data = dict(department=self.department.pk, teacher=self.teacher.pk)
        result = self.client.post(path, data)
        self.assertEqual(result.status_code, 201, result.content)
        self.assertEqual(result.json()['ac_session'], self.session.pk)
        result = self.client.post(path, dict(data, teacher=self.other.pk, department=self.second.pk))
        self.assertEqual(result.status_code, 201)
        detail = path + str(result.json()['id']) + '/'
        for changes in (dict(teacher=self.teacher.pk), dict(department=self.department.pk)):
            self.assertEqual(self.client.patch(detail, changes, content_type='application/json').status_code, 400)
        year = AcademicSession.objects.create(year=2026)
        self.assertEqual(self.client.post(path, dict(data, department=self.second.pk, ac_session=year.pk)).status_code, 201)

    def test_batch_conflict_rolls_back_whole_selection(self):
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.second)
        result = self.client.post(self.url, dict(action='assign_bulk', teacher=self.other.pk,
                                  department=[self.department.pk, self.second.pk], subjects=[self.subject.pk]), follow=True)
        self.assertContains(result, 'Aucune affectation du lot')
        self.assertFalse(self.other.class_assignments.exists())

    def test_subject_alias_batch_and_semester(self):
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=self.batch)
        alias = Subject.objects.create(name=' MATHÉMATIQUES ', subject_code=902, theory_marks=20, practical_marks=0,
                                       created_by=self.user)
        for subject in (alias, self.subject):
            response = self.client.post('/api/v1/modules/teacher-assignments/', dict(
                teacher=self.other.pk, subject=subject.pk, department=self.department.pk, semester=self.semester.pk))
            self.assertEqual(response.status_code, 400)
        self.assertEqual(TeacherAssignment.objects.count(), 1)

    def test_overlaps_and_contiguous_lessons(self):
        def lesson(dept, start, end, teacher=None):
            return TimetableSlot(department=dept, teacher=teacher or self.teacher, subject=self.subject,
                                 day_of_week=1, start_time=start, end_time=end)

        with self.assertRaises(ValidationError):
            TimetableSlot.objects.bulk_create([lesson(self.department, time(8), time(9)),
                                               lesson(self.second, time(8, 45), time(10))])
        self.assertFalse(TimetableSlot.objects.exists())
        lesson(self.department, time(8), time(9)).save()
        lesson(self.second, time(9), time(10)).save()
        with self.assertRaises(ValidationError):
            lesson(self.department, time(11), time(12), self.other).save()
        with self.assertRaises(ValidationError):
            TeacherAssignment.objects.create(teacher=self.other, subject=self.subject, department=self.department)

    def test_active_count_and_legacy_conflict(self):
        from .teaching_rules import current_principals
        self.client.post(self.url, self.pp)
        future = AcademicSession.objects.create(year=2027)
        # La page gère uniquement l’année courante. Simuler une seconde année déjà enregistrée.
        ProfesseurPrincipal.objects.create(department=self.second, teacher=self.teacher, ac_session=future)
        self.assertEqual(ProfesseurPrincipal.objects.count(), 2)
        self.assertEqual(current_principals(self.institute).get().department, self.department)
        self.assertEqual(self.client.get(self.url).context['active_pp_count'], 1)
        with self.assertRaises(ValidationError):
            ProfesseurPrincipal.objects.all().update(ac_session=self.session)

    def test_legacy_instructor_cannot_override_assignment(self):
        TeacherAssignment.objects.create(teacher=self.other, subject=self.subject, department=self.department)
        lesson = dict(subject=self.subject.pk, teacher=self.teacher.pk, department=self.department.pk,
                      start_time='10:00', end_time='11:00', day_of_week=1)
        response = self.client.post('/api/v1/modules/timetable/', lesson)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(TimetableSlot.objects.exists())

    def test_bulletin_uses_student_year(self):
        self.client.post(self.url, dict(self.pp, classe_indice=''))
        other_year = AcademicSession.objects.create(year=2028)
        self.client.post(self.url, dict(self.pp, classe_indice='', teacher=self.other.pk, ac_session=other_year.pk))
        response = self.client.get(reverse('school_modules:print_document', args=['bulletin']),
                                   {'student': self.student.pk})
        self.assertEqual(response.context['student_cards'][0]['prof_principal'].teacher, self.teacher)
