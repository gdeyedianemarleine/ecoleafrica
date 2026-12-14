from datetime import time

from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department, Semester
from django_school_management.institute.models import InstituteProfile
from .models import TeacherAssignment, TeacherUnavailability, TimetableSlot, UserModulePermission
from .tests import SchoolModulesFixtureMixin
from .test_planning import enroll_for_planning


class TeacherScheduleTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.base = reverse('school_modules:teacher_schedule')
        self.url = f'{self.base}?teacher={self.teacher.pk}'
        self.second = Department.objects.create(name='6ème B', short_name='6B', code=602, institute=self.institute)
        self.pupil = enroll_for_planning(self, self.second)
        self.first_course = TeacherAssignment.objects.create(
            teacher=self.teacher, subject=self.subject, department=self.department, semester=self.semester)
        self.second_course = TeacherAssignment.objects.create(
            teacher=self.teacher, subject=self.subject, department=self.second)
        self.data = dict(action='add_lesson', teacher=self.teacher.pk, ecole=self.institute.pk,
                         assignment=self.first_course.pk, day_of_week=2, duration=90, period='08:00', room='B12')

    def test_teacher_then_class_and_custom_hours(self):
        self.assertContains(self.client.get(self.base), self.teacher.name)
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject,
                                         department=self.department, semester=Semester.objects.create(number=2))
        page = self.client.get(self.url)
        self.assertEqual(len(page.context['groups']), 2)
        self.assertContains(page, 'name="assignment"', count=2)
        self.assertRedirects(self.client.post(self.url, self.data), self.url)
        slot = TimetableSlot.objects.get()
        self.assertEqual((slot.day_of_week, slot.start_time, slot.end_time), (2, time(8), time(9, 30)))
        self.assertEqual(slot.department, self.department)
        self.assertContains(self.client.get(self.url), 'Séance 2 · 90 min')
        self.assertEqual(slot.teacher, self.teacher)
        self.assertEqual(slot.subject, self.subject)
        data = dict(self.data, assignment=self.second_course.pk, period='', duration=55,
                    start_time='09:30', end_time='10:25')
        self.assertRedirects(self.client.post(self.url, data), self.url)
        self.assertEqual(TimetableSlot.objects.filter(department=self.second).count(), 1)
        week = self.client.get(reverse('school_modules:timetable_hub'), {'teacher': self.teacher.pk})
        self.assertEqual(week.context['slots_count'], 2)

    def test_conflicts_and_unavailability(self):
        self.client.post(self.url, self.data)
        conflict = dict(self.data, assignment=self.second_course.pk, period='09:00')
        self.assertContains(self.client.post(self.url, conflict), 'déjà un cours')
        TeacherUnavailability.objects.create(teacher=self.teacher, day_of_week=4,
                                             start_time=time(8), end_time=time(10))
        self.assertContains(self.client.post(self.url, dict(conflict, day_of_week=4)), 'indisponible')
        self.assertEqual(TimetableSlot.objects.count(), 1)

    def test_invalid_times_or_stale_assignment(self):
        for changes in [dict(period=''), dict(start_time='08:30'), dict(duration=0),
                        dict(end_time='10:00'), dict(period='', start_time='23:59'), dict(day_of_week=7)]:
            response = self.client.post(self.url, dict(self.data, **changes))
            self.assertTrue(response.context['form'].errors)
        self.first_course.delete()
        self.assertTrue(self.client.post(self.url, self.data).context['form'].errors)
        self.assertFalse(TimetableSlot.objects.exists())

    def test_school_and_role_scope(self):
        for change in [dict(teacher=999), dict(ecole=999)]:
            self.assertEqual(self.client.post(self.url, dict(self.data, **change)).status_code, 403)
        rights = UserModulePermission.objects.create(user=self.user, allowed_modules=['emploi_du_temps'],
                                                     can_create=False)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        rights.can_create = True
        rights.can_edit = False
        rights.save()
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.teacher.institute = InstituteProfile.objects.create(name='Externe', school_code='9911')
        self.teacher.save()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.other_user.institute = self.institute
        self.other_user.requested_role = 'teacher'
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.base).status_code, 403)
        self.assertFalse(TimetableSlot.objects.exists())

    def test_empty_class_cannot_be_planned_from_a_stale_assignment(self):
        type(self.pupil).objects.filter(pk=self.pupil.pk).update(is_alumni=True)
        self.assertNotContains(self.client.get(self.url), self.second.name)
        response = self.client.post(self.url, dict(self.data, assignment=self.second_course.pk))
        self.assertTrue(response.context['form'].errors)
        self.assertFalse(TimetableSlot.objects.exists())
