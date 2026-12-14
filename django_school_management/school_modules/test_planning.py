from datetime import time

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Batch, Department
from django_school_management.students.models import AdmissionStudent, Student
from django_school_management.institute.models import InstituteProfile
from .models import TeacherAssignment, TeacherUnavailability, TimetableSlot
from .tests import SchoolModulesFixtureMixin


def enroll_for_planning(case, department):
    admission = AdmissionStudent.objects.create(
        name='Élève du groupe', department_choice=department, choosen_department=department, admitted=True,
    )
    return Student.objects.create(
        admission_student=admission, semester=case.semester, ac_session=case.session, admitted_by=case.user,
        batch=Batch.objects.create(department=department, year=case.session, number=1),
    )


class WeeklyPlanningTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.profs = reverse('school_modules:profs_hub')
        self.url = reverse('school_modules:timetable_hub')
        self.second = Department.objects.create(
            name='6ème B', short_name='6B', code=602, institute=self.institute,
        )
        self.pupil = enroll_for_planning(self, self.second)
        self.data = dict(action='assign_bulk', teacher=self.teacher.pk,
                         department=[self.department.pk, self.second.pk], subjects=[self.subject.pk])

    def test_only_current_populated_group_is_available_in_same_class(self):
        from django_school_management.academics.models import AcademicSession

        previous = AcademicSession.objects.create(year=self.session.year - 1)
        old = Batch.objects.create(year=previous, number=1, department=self.department)
        empty = Batch.objects.create(year=self.session, number=2, department=self.department)
        for batch in (old, empty):
            TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=batch)
        self.assertEqual(self.client.get(self.url).context['courses'], [])
        data = dict(teacher=self.teacher.pk, subject=self.subject.pk, department=self.department.pk,
                    day_of_week=1, start_time='08:00', end_time='09:00')
        self.assertEqual(self.client.post('/api/v1/modules/timetable/', data).status_code, 400)
        current = TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=self.batch)
        self.assertEqual(self.client.get(self.url).context['courses'], [current])

    def test_previous_year_only_allows_assignment_setup_not_planning(self):
        from django_school_management.academics.models import AcademicSession

        previous = AcademicSession.objects.create(year=self.session.year - 1)
        Student.objects.filter(pk=self.pupil.pk).update(ac_session=previous)
        self.client.post(self.profs, self.data)
        self.assertEqual(TeacherAssignment.objects.count(), 2)
        self.assertContains(self.client.get(self.profs), 'Planning →', count=1)
        assignment = TeacherAssignment.objects.get(department=self.second)
        self.assertEqual(self.client.get(self.url, {'department': self.second.pk}).status_code, 404)
        preview = self.client.post(self.url, {'action': 'preview'})
        self.assertEqual([s.department for s in preview.context['proposals']], [self.department])
        data = dict(teacher=self.teacher.pk, subject=self.subject.pk, department=self.second.pk,
                    day_of_week=1, start_time='08:00', end_time='09:00')
        self.assertEqual(self.client.post('/api/v1/modules/timetable/', data).status_code, 400)
        self.client.post(self.url, dict(data, action='add_slot'))
        self.assertEqual(self.client.post(self.url, dict(data, action='add_slot', assignment=assignment.pk)).status_code, 404)
        self.assertFalse(TimetableSlot.objects.exists())

    def test_balanced_preview_and_idempotent_publication(self):
        self.client.post(self.profs, self.data)
        self.client.post(self.profs, self.data)
        self.assertEqual(TeacherAssignment.objects.count(), 2)
        data = dict(action='preview', target=2, duration=60)
        page = self.client.post(self.url, data)
        self.assertContains(page, 'Publier ces séances')
        self.assertFalse(TimetableSlot.objects.exists())
        data.update(action='publish', digest=page.context['digest'])
        self.client.post(self.url, data)
        self.client.post(self.url, data)
        self.assertEqual(TimetableSlot.objects.count(), 4)
        self.assertEqual(TimetableSlot.objects.values('day_of_week').order_by().distinct().count(), 4)
        page = self.client.get(self.url, {'teacher': self.teacher.pk, 'department': self.second.pk})
        self.assertEqual(page.context['slots_count'], 2)
        self.assertContains(self.client.get(self.profs), 'Planifier')

    def test_changed_preview_and_conflicts(self):
        self.client.post(self.profs, self.data)
        course = TeacherAssignment.objects.get(department=self.department)
        other = TeacherAssignment.objects.get(department=self.second)
        digest = self.client.get(self.url, {'assignment': course.pk}).context['digest']
        data = dict(action='add_slot', assignment=other.pk, room='B  1',
                    day_of_week=1, start_time='08:00', end_time='09:00')
        self.client.post(self.url, data)
        self.client.post(self.url, dict(action='publish', assignment=course.pk, digest=digest))
        self.client.post(self.url, dict(data, assignment=course.pk, room='A'))
        self.assertEqual(TimetableSlot.objects.count(), 1)
        self.client.post(self.profs, dict(action='delete_assignment', assignment_id=other.pk))
        self.assertTrue(TeacherAssignment.objects.filter(pk=other.pk).exists())
        TimetableSlot.objects.update(teacher=None)
        self.client.post(self.url, dict(data, assignment=course.pk, room='b 1'))
        self.assertEqual(TimetableSlot.objects.count(), 1)

    def test_school_and_assignment_boundaries(self):
        self.client.post(self.profs, dict(self.data, department=self.department.pk))
        self.client.post(self.url, dict(action='add_slot', teacher=self.teacher.pk, subject=self.subject.pk,
                                        department=self.second.pk, day_of_week=2, start_time='11:00', end_time='12:00'))
        self.assertFalse(TimetableSlot.objects.exists())
        self.second.institute = InstituteProfile.objects.create(name='Externe', school_code='1234')
        self.second.save()
        self.client.post(self.profs, self.data)
        self.assertEqual(TeacherAssignment.objects.count(), 1)
        self.assertEqual(self.client.get(self.url, {'department': self.second.pk}).status_code, 404)

    def test_individual_views(self):
        self.client.post(self.profs, self.data)
        for dept, teacher, room, hour in [(self.department, self.teacher, 'A11', 8),
                                          (self.department, None, 'A12', 9),
                                          (self.second, self.teacher, 'A13', 9)]:
            TimetableSlot.objects.create(department=dept, teacher=teacher, room=room, subject=self.subject,
                                         day_of_week=1, start_time=time(hour), end_time=time(hour + 1))
        with self.assertRaisesMessage(ValidationError, 'La classe est déjà occupée'):
            TimetableSlot.objects.create(department=self.department, teacher=None, room='A12', subject=self.subject,
                                         day_of_week=1, start_time=time(8), end_time=time(9))
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        page = self.client.get(self.url)
        self.assertContains(page, 'A13')
        self.assertNotContains(page, 'A12')
        self.assertEqual(self.client.post(self.url, {'action': 'publish'}).status_code, 403)
        self.other_user.requested_role = 'student'
        self.other_user.employee_or_student_id = self.student.registration_number
        self.other_user.save()
        page = self.client.get(self.url)
        self.assertNotContains(page, 'A13')
        self.assertContains(page, 'A12')
        self.assertNotContains(page, 'Publier ces séances')

    def test_api_scopes_reads_and_validates_writes(self):
        path = '/api/v1/modules/timetable/'
        assignments = '/api/v1/modules/teacher-assignments/'
        self.client.post(self.profs, self.data)
        data = dict(teacher=self.teacher.pk, department=self.department.pk, subject=self.subject.pk,
                    day_of_week=2, start_time='08:00', end_time='09:00')
        self.assertEqual(self.client.post(path, data).status_code, 201)
        self.assertEqual(self.client.post(path, data).status_code, 400)
        self.assertEqual(self.client.delete(assignments + str(
            TeacherAssignment.objects.get(department=self.department).pk) + '/').status_code, 400)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.post(path, data).status_code, 403)
        self.assertEqual(self.client.get(path).json()['count'], 0)
        self.assertEqual(self.client.get(assignments).status_code, 403)

    def test_api_creation_and_updates_follow_school_boundaries(self):
        path = '/api/v1/modules/teacher-assignments/'
        self.second.institute = InstituteProfile.objects.create(name='Externe', school_code='1234')
        self.second.save()
        data = dict(teacher=self.teacher.pk, department=self.department.pk, subject=self.subject.pk)
        response = self.client.post(path, data)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.client.post(path, data).status_code, 400)
        detail = path + str(response.json()['id']) + '/'
        response = self.client.patch(detail, {'department': self.second.pk}, content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(TeacherAssignment.objects.get().department, self.department)

    def test_unavailability_updates_preview_and_manual_checks(self):
        self.client.post(self.profs, dict(self.data, department=self.department.pk))
        course = TeacherAssignment.objects.get()
        digest = self.client.get(self.url, {'assignment': course.pk}).context['digest']
        data = dict(action='add_unavailability', teacher=self.teacher.pk,
                    day_of_week=1, start_time='08:00', end_time='10:00')
        response = self.client.post(self.url, data, follow=True)
        self.assertContains(response, 'Indisponibilité hebdomadaire enregistrée')
        self.assertEqual(TeacherUnavailability.objects.get().created_by, self.user)
        self.assertContains(self.client.post(self.url, data), 'Une indisponibilité existe déjà')
        response = self.client.post(self.url, dict(action='publish', assignment=course.pk, digest=digest))
        self.assertEqual(response.context['proposals'][0].start_time, time(10))
        self.assertFalse(TimetableSlot.objects.exists())
        manual = dict(action='add_slot', assignment=course.pk, day_of_week=1, start_time='09:30', end_time='11:00')
        self.assertContains(self.client.post(self.url, manual), 'Le professeur est indisponible')
        self.client.post(self.url, dict(manual, start_time='10:00'))
        self.assertEqual(TimetableSlot.objects.count(), 1)
        self.assertContains(self.client.post(self.url, dict(data, start_time='10:30', end_time='11:30')),
                            'Un cours est déjà prévu')

    def test_teacher_owns_only_personal_blocks_and_pupil_cannot_see_any(self):
        data = dict(teacher=self.teacher.pk, day_of_week=2, start_time='08:00', end_time='10:00')
        self.client.post(self.url, dict(data, action='add_unavailability'))
        block = TeacherUnavailability.objects.get()
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertContains(self.client.get(self.url), 'Horaire bloqué par la direction')
        self.assertEqual(self.client.post(self.url, dict(action='delete_unavailability', block_id=block.pk)).status_code, 403)
        path = '/api/v1/modules/teacher-unavailability/'
        self.assertEqual(self.client.delete(f'{path}{block.pk}/').status_code, 403)
        response = self.client.post(path, dict(data, day_of_week=3))
        self.assertEqual(response.status_code, 201, response.content)
        own = response.json()['id']
        self.assertEqual(self.client.post(self.url, dict(
            data, action='edit_unavailability', day_of_week=4, block_id=own)).status_code, 302)
        self.assertEqual(TeacherUnavailability.objects.get(pk=own).day_of_week, 4)
        self.assertEqual(self.client.delete(f'{path}{own}/').status_code, 204)
        self.other_user.requested_role = 'student'
        self.other_user.employee_or_student_id = self.student.registration_number
        self.other_user.save()
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertNotContains(self.client.get(self.url), 'Bloquer cet horaire')
        self.assertEqual(self.client.post(self.url, dict(data, action='add_unavailability')).status_code, 403)

    def test_api_unavailability_and_class_conflicts(self):
        path = '/api/v1/modules/teacher-unavailability/'
        self.client.post(self.profs, self.data)
        data = dict(teacher=self.teacher.pk, day_of_week=1, start_time='08:00', end_time='10:00')
        result = self.client.post(path, data)
        self.assertEqual(result.status_code, 201, result.content)
        detail = path + str(result.json()['id']) + '/'
        lesson = dict(data, subject=self.subject.pk, department=self.department.pk)
        self.assertEqual(self.client.post('/api/v1/modules/timetable/', lesson).status_code, 400)
        result = self.client.patch(detail, {'day_of_week': 2}, content_type='application/json')
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(self.client.post('/api/v1/modules/timetable/', lesson).status_code, 201)
        self.assertEqual(self.client.patch(detail, {'day_of_week': 1}, content_type='application/json').status_code, 400)
        self.assertEqual(self.client.post(path, dict(data, day_of_week=3, end_time='07:00')).status_code, 400)
        self.teacher.institute = InstituteProfile.objects.create(name='Externe', school_code='1234')
        self.teacher.save()
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.post(path, data).status_code, 400)
        self.assertEqual(self.client.get(path).json()['count'], 0)


class ContinuityTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:timetable_hub')
        self.query = dict(continuite=1, date='2026-12-14', absent=[self.teacher.pk])
        self.second = Department.objects.create(name='6ème B', short_name='6B', code=602, institute=self.institute)
        self.pupil = enroll_for_planning(self, self.second)
        self.lesson(self.teacher, self.department)
        self.backup = self.hire('Renfort')

    def hire(self, name, dept=None):
        teacher = type(self.teacher).objects.create(
            name=name, employee_id=name, institute=self.institute, designation=self.designation)
        TeacherAssignment.objects.create(teacher=teacher, subject=self.subject)
        if dept:
            # Connaît la classe grâce à une autre discipline.
            subject = type(self.subject).objects.create(
                name='Option ' + name, subject_code=900 + teacher.pk, theory_marks=20, practical_marks=0)
            TeacherAssignment.objects.create(teacher=teacher, subject=subject, department=dept)
        return teacher

    def lesson(self, teacher, dept, start=8):
        return TimetableSlot.objects.create(teacher=teacher, department=dept, subject=self.subject,
                                            start_time=time(start), end_time=time(start+1), day_of_week=1)

    def test_simultaneous_absences_never_double_book(self):
        other = self.hire('Autre')
        self.lesson(other, self.second)
        self.query['absent'].append(other.pk)
        page = self.client.get(self.url, self.query)
        self.assertEqual(page.context['covered'], 1)
        self.assertEqual(page.context['missing'], 1)
        self.assertEqual(page.context['minutes'], 60)
        self.assertEqual(TimetableSlot.objects.count(), 2)
        self.assertFalse(TimetableSlot.objects.filter(teacher=self.backup).exists())

    def test_unavailability_and_adjacent_slots(self):
        self.lesson(self.backup, self.second, 9)
        self.assertEqual(self.client.get(self.url, self.query).context['covered'], 1)
        TeacherUnavailability.objects.create(teacher=self.backup, day_of_week=1,
                                              start_time=time(7), end_time=time(8, 15))
        page = self.client.get(self.url, self.query)
        self.assertEqual(page.context['covered'], 0)
        self.assertContains(page, 'sont occupés')
        self.assertContains(self.client.get(self.url, dict(self.query, date='2026-12-13')), 'au samedi')

    def test_familiarity_and_workload(self):
        known = self.hire('Z', self.department)
        self.assertEqual(self.client.get(self.url, self.query).context['rows'][0][1], known)
        self.lesson(known, self.second, 10)
        lighter = self.hire('ZZ', self.department)
        self.assertEqual(self.client.get(self.url, self.query).context['rows'][0][1], lighter)

    def test_scope(self):
        self.backup.institute = InstituteProfile.objects.create(name='Externe', school_code='9876')
        self.backup.save()
        page = self.client.get(self.url, self.query)
        self.assertNotContains(page, self.backup.name)
        self.assertEqual(page.context['missing'], 1)
        self.assertEqual(self.client.get(self.url, dict(self.query, absent=self.backup.pk)).status_code, 403)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.url, self.query).status_code, 403)
