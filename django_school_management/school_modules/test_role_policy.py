from django.test import TestCase

from django_school_management.institute.models import InstituteProfile
from .models import PermissionAuditLog, UserMenuPermission, UserModulePermission, UserSchoolMembership
from .tests import SchoolModulesFixtureMixin
from .test_workspace import url


class SchoolRolesTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.other_user.institute = self.institute
        self.other_user.requested_role = 'teacher'
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.user)
        self.page = url('permission_matrix')
        self.change = dict(action='toggle_permission', user_id=self.other_user.pk,
                           menu_item='notes', granted='true', role='teacher', ecole=self.institute.pk)

    def test_teacher_ceiling_and_read_only_summary(self):
        page = self.client.get(self.page, {'role': 'teacher'})
        self.assertContains(page, 'Cours, notes et appel')
        self.assertNotContains(page, 'name="menu_item" value="payroll"')
        self.assertEqual(self.client.post(self.page, dict(self.change, menu_item='payroll')).status_code, 403)
        self.assertEqual(self.client.post(url('user_privileges'), self.change).status_code, 403)
        self.assertFalse(PermissionAuditLog.objects.exists())

    def test_active_membership_overrides_primary_role_and_stale_forms(self):
        UserSchoolMembership.objects.create(user=self.other_user, institute=self.institute, role='educator')
        page = self.client.get(self.page, {'role': 'educateur'})
        self.assertContains(page, 'Vie scolaire · élèves')
        self.assertNotContains(self.client.get(self.page, {'role': 'teacher'}), 'prof_qa')
        self.assertEqual(self.client.post(self.page, self.change).status_code, 403)
        self.client.force_login(self.other_user)
        for name in ('daily_attendance', 'student_directory'):
            self.assertEqual(self.client.get(url(name)).status_code, 200, name)
        for name in ('notes_hub', 'finance_reports', 'permission_matrix', 'user_access'):
            self.assertEqual(self.client.get(url(name)).status_code, 403, name)

    def test_it_configuration_without_school_administration(self):
        self.other_user.requested_role = 'informaticien'
        self.other_user.save()
        self.client.force_login(self.other_user)
        for name in ('configuration', 'desps'):
            self.assertEqual(self.client.get(url(name)).status_code, 200, name)
        for name in ('notes_hub', 'finance_reports', 'permission_matrix', 'user_access'):
            self.assertEqual(self.client.get(url(name)).status_code, 403, name)

    def test_global_and_individual_restrictions_win(self):
        UserMenuPermission.objects.create(user=self.other_user, menu_item='notes', granted=False)
        self.assertEqual(self.client.post(self.page, self.change).status_code, 403)
        UserModulePermission.objects.create(user=self.other_user, allowed_modules=['personnel'])
        self.assertEqual(self.client.post(self.page, dict(self.change, menu_item='communication')).status_code, 403)
        self.assertContains(self.client.get(self.page), 'Limité par le profil')

    def test_shared_agent_only_allows_local_changes(self):
        other = InstituteProfile.objects.create(name='Autre école', school_code='B077', active=True)
        UserSchoolMembership.objects.create(user=self.other_user, institute=other, role='teacher')
        self.assertEqual(self.client.post(url('user_access'), {
            'action': 'toggle_active', 'user_id': self.other_user.pk,
        }).status_code, 404)
        self.assertEqual(self.client.post(self.page, dict(self.change, granted='false')).status_code, 302)
        self.assertEqual(UserMenuPermission.objects.get().institute, self.institute)
