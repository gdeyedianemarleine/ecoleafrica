from datetime import time

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.institute.models import InstituteProfile
from django_school_management.teachers.models import Teacher

from .deadlines import deadline_state
from .models import TeacherGradeDeadline, TeacherAssignment
from .tests import SchoolModulesFixtureMixin


class DeadlineTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:teacher_deadlines')
        self.data = dict(trimestre='1', deadline_date='2027-04-02', deadline_time='16:02:03',
                         observation='Rattrapage', action='preview')

    def test_preview_apply_and_update(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject,
                                         department=self.department, semester=self.semester)
        response = self.client.post(self.url, self.data)
        self.assertContains(response, '2/2')
        self.assertContains(response, f'value="{self.teacher.pk}" checked')
        self.assertFalse(TeacherGradeDeadline.objects.exists())
        self.client.post(self.url, dict(self.data, action='apply', teacher=[self.teacher.pk]))
        deadline = TeacherGradeDeadline.objects.get()
        self.assertEqual(deadline.deadline_time, time(16, 2, 3))
        self.assertEqual(deadline.set_by, self.user)
        page = self.client.get(self.url)
        for value in ['16:02:03', self.other_user.username, self.user.username, 'Rattrapage']:
            self.assertContains(page, value)
        deadline.is_locked = True
        deadline.save()
        self.client.post(self.url, dict(self.data, action='single', teacher=self.teacher.pk, deadline_time=''))
        deadline.refresh_from_db()
        self.assertTrue(deadline.is_locked)
        self.assertIsNone(deadline.deadline_time)

    def test_invalid_and_mixed_school_selection(self):
        other = Teacher.objects.create(institute=InstituteProfile.objects.create(name='Autre école'),
                                       name='Hors périmètre', employee_id='EX', designation=self.designation)
        self.assertNotContains(self.client.post(self.url, self.data), other.name)
        data = dict(self.data, action='apply', teacher=[self.teacher.pk, other.pk])
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        for invalid in [dict(trimestre='4'), dict(deadline_time='26:00'), dict(deadline_date='2027-02-30')]:
            self.client.post(self.url, dict(data, teacher=[self.teacher.pk], **invalid))
        self.assertFalse(TeacherGradeDeadline.objects.exists())

    def test_expiration_second(self):
        now = timezone.localtime().replace(microsecond=0)
        deadline = TeacherGradeDeadline(deadline_date=now.date(), deadline_time=now.time())
        self.assertEqual(deadline_state(None, deadline, now), 'Expirée')
        deadline.deadline_time = None
        self.assertEqual(deadline_state(None, deadline, now), 'Ouverte')
