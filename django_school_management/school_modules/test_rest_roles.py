from datetime import time

from rest_framework.test import APITestCase

from django_school_management.institute.models import InstituteProfile
from .models import (
    AutoReminderSchedule, SchoolModuleSettings, StaffAttendance, TeacherAssignment, TimetableSlot, UserMenuPermission,
    UserModulePermission,
)
from .tests import SchoolModulesFixtureMixin


class RestRoleTests(SchoolModulesFixtureMixin, APITestCase):
    base = '/api/v1/modules/'

    def setUp(self):
        self.create_base_fixtures()
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_authenticate(self.other_user)

    def test_teacher_needs_matching_assignment_to_read_slot(self):
        slot = TimetableSlot.objects.create(
            department=self.department, teacher=self.teacher, subject=self.subject,
            day_of_week=1, start_time=time(8), end_time=time(9),
        )
        detail = self.base + f'timetable/{slot.pk}/'
        self.assertEqual(self.client.get(detail).status_code, 404)
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, batch=self.batch)
        self.assertEqual(self.client.get(detail).status_code, 200)
        self.assertEqual(self.client.patch(detail, {'room': 'B'}).status_code, 403)

    def test_staff_flag_does_not_grant_marks_or_management(self):
        self.other_user.is_staff = True
        for role in ('teacher', 'educator', 'educateur', 'informaticien'):
            self.other_user.requested_role = role
            self.other_user.save()
            for resource in ('grade-scales', 'deleted-grades', 'annual-results', 'memberships', 'expenses'):
                with self.subTest(role=role, resource=resource):
                    self.assertEqual(self.client.get(self.base + resource + '/').status_code, 403)

    def test_read_only_staff_time(self):
        self.other_user.requested_role = 'informaticien'
        self.other_user.save()
        UserModulePermission.objects.create(
            user=self.other_user, allowed_modules=['staff_time'], can_create=False, can_edit=False, can_delete=False,
        )
        attendance = StaffAttendance.objects.create(user=self.user)
        url = self.base + 'staff-attendance/'
        detail = url + f'{attendance.pk}/'
        self.assertEqual(self.client.get(detail).status_code, 200)
        self.assertEqual(self.client.post(url, {'user': self.other_user.pk}).status_code, 403)
        self.assertEqual(self.client.patch(detail, {}).status_code, 403)
        self.assertEqual(self.client.delete(detail).status_code, 403)

    def test_management_create_restriction(self):
        self.client.force_authenticate(self.user)
        UserModulePermission.objects.create(
            user=self.user, allowed_modules=['parametrage', 'inscription', 'droits'], can_create=False,
        )
        for resource in ('memberships', 'access-codes', 'invitations', 'reinscription/collective-execute'):
            self.assertEqual(self.client.post(self.base + resource + '/', {}).status_code, 403)

    def test_global_catalogs_and_local_reminders(self):
        self.client.force_authenticate(self.user)
        self.other_user.institute = InstituteProfile.objects.create(name='Autre', school_code='9812', active=True)
        self.other_user.save()
        self.assertEqual(self.client.post(self.base + 'quartiers/', {}).status_code, 403)
        settings_url = self.base + 'settings/'
        self.assertEqual(self.client.post(settings_url, {'institute': self.other_user.institute.pk}).status_code, 400)
        shared = SchoolModuleSettings.get_solo()
        self.assertEqual(self.client.patch(f'{settings_url}{shared.pk}/', {'bulletin_cycle': '1'}).status_code, 404)
        self.assertEqual(self.client.post(settings_url, {'institute': self.institute.pk}).status_code, 201)
        foreign = AutoReminderSchedule.objects.create(created_by=self.other_user, title='Externe')
        url = self.base + 'reminders/'
        self.assertEqual(self.client.get(url + f'{foreign.pk}/').status_code, 404)
        response = self.client.post(url, {'title': 'Local', 'created_by': self.other_user.pk})
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data['created_by'], self.user.pk)

    def test_explicit_denials_apply_to_related_resources(self):
        self.client.force_authenticate(self.user)
        for menu, endpoint in (
            ('historique_connexions', 'login-history'), ('dates_profs', 'teacher-deadlines'),
            ('notes', 'annual-results'),
        ):
            url = self.base + endpoint + '/'
            self.assertEqual(self.client.get(url).status_code, 200)
            UserMenuPermission.objects.create(user=self.user, institute=self.institute, menu_item=menu, granted=False)
            self.assertEqual(self.client.get(url).status_code, 403)
