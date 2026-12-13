from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import TeacherAssignment
from .tests import SchoolModulesFixtureMixin
from .vie_models import AnnouncementReceipt, DailyAttendance, SchoolAnnouncement


def url(name, *args):
    return reverse('school_modules:' + name, args=args)


class SchoolLifeTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()

    def test_search_and_teacher_scope(self):
        directory = url('student_directory')
        detail = url('student_dossier', self.student.pk)
        self.assertContains(self.client.get(directory, {'q': 'MAT001'}), detail)
        self.assertNotContains(self.client.get(directory, {'q': 'MAT002'}), detail)
        self.assertContains(self.client.get(detail), self.admission_student.guardian_mobile_number)
        self.client.force_login(self.other_user)
        self.assertNotContains(self.client.get(directory), detail)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.client.post(url('announcements'), {
            'departments': [self.department.pk], 'title': 'Test', 'body': 'Hors affectation',
        })
        self.assertFalse(SchoolAnnouncement.objects.exists())
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=self.batch)
        self.assertContains(self.client.get(directory, {'q': 'Awa'}), detail)

    def test_register_rejects_unexpected_ids_and_updates_in_place(self):
        path = url('daily_attendance')
        today = timezone.localdate()
        filters = {'department': self.department.pk, 'day': today.isoformat()}
        key = f'status_{self.student.pk}'
        self.assertContains(self.client.get(path, filters), key)
        data = {**filters, key: 'absent'}
        self.client.post(path, {**data, 'status_99999': 'present'})
        self.client.post(path, dict(data, day=(today + timedelta(days=1)).isoformat()))
        self.assertFalse(DailyAttendance.objects.exists())
        self.assertEqual(self.client.post(path, data).status_code, 302)
        self.assertEqual(DailyAttendance.objects.get().status, 'absent')
        self.client.post(path, {**data, key: 'late'})
        self.assertEqual(DailyAttendance.objects.get().status, 'late')
        self.assertContains(self.client.get(url('student_dossier', self.student.pk)), 'En retard')

    def test_student_receipt_is_private_and_idempotent(self):
        path = url('announcements')
        self.assertContains(self.client.get(path), self.department.name)
        sent = self.client.post(path, {
            'departments': [self.department.pk], 'title': 'Orientation', 'body': 'Rendez-vous lundi',
        }, follow=True)
        self.assertContains(sent, 'En attente')
        receipt = AnnouncementReceipt.objects.get()
        mark = url('mark_read', receipt.pk)
        self.assertEqual(self.client.post(mark).status_code, 403)
        self.other_user.requested_role = 'student'
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.get(url('daily_attendance')).status_code, 403)
        self.assertEqual(self.client.get(url('student_directory')).status_code, 403)
        self.assertEqual(self.client.post(mark).status_code, 404)
        self.other_user.employee_or_student_id = self.student.registration_number
        self.other_user.save()
        self.assertContains(self.client.get(url('student_inbox')), 'Rendez-vous lundi')
        self.assertEqual(self.client.get(mark).status_code, 405)
        self.assertContains(self.client.post(mark, follow=True), 'Lecture confirmée')
        receipt.refresh_from_db()
        self.assertIsNotNone(receipt.read_at)
        self.client.post(mark)
        self.assertEqual(AnnouncementReceipt.objects.get().read_at, receipt.read_at)
