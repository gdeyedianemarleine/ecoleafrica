from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from django_school_management.institute.models import InstituteProfile
from .models import UserSchoolMembership

User = get_user_model()


class SchoolAgentAccessTests(TestCase):
    def setUp(self):
        self.school = InstituteProfile.objects.create(
            name='École fictive', active=True, school_code='0348', onboarding_completed=True
        )
        self.manager = User.objects.create_user(
            username='direction', institute=self.school, approval_status='a', requested_role='admin'
        )
        self.client.force_login(self.manager)
        self.url = reverse('school_modules:user_access')
        self.data = {
            'action': 'create_user', 'username': 'agent_fictif', 'requested_role': 'teacher',
            'user_type': 'enseignant', 'password': ' Exemple-fictif-42! ',
        }

    def test_create_with_valid_profile_preserves_password_spaces(self):
        self.assertContains(self.client.get(self.url), 'id="agent-role"')
        self.client.post(self.url, self.data)
        agent = User.objects.get(username='agent_fictif')
        self.assertTrue(agent.check_password(self.data['password']))
        self.assertEqual(agent.institute, self.school)
        self.assertEqual(agent.module_permission.user_type, 'enseignant')
        self.assertEqual(agent.requested_role, 'teacher')
        self.assertIn('notes', agent.module_permission.allowed_modules)
        self.assertNotIn('payroll', agent.module_permission.allowed_modules)
        self.assertContains(self.client.get(self.url), 'Rôle de agent_fictif')

    @override_settings(AUTH_PASSWORD_VALIDATORS=[
        {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
        {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
    ])
    def test_password_policy_uses_agent_details(self):
        for password in ('Court', '12345678910', 'agent_fictif'):
            with self.subTest(password=password):
                self.client.post(self.url, dict(self.data, password=password))
                self.assertFalse(User.objects.filter(username='agent_fictif').exists())

    def test_reserved_or_unknown_roles_are_not_assigned(self):
        for changes in ({'requested_role': 'admin'}, {'requested_role': 'inconnu'},
                        {'user_type': 'super_admin'}, {'user_type': 'chef_etab'}):
            with self.subTest(changes=changes):
                self.client.post(self.url, dict(self.data, **changes))
                self.assertFalse(User.objects.filter(username='agent_fictif').exists())

    def test_role_changes_respect_scope_and_preserve_membership(self):
        self.client.post(self.url, self.data)
        agent = User.objects.get(username='agent_fictif')
        membership = UserSchoolMembership.objects.create(user=agent, institute=self.school, role='teacher')
        change = {'user_id': agent.pk, 'action': 'update_role', 'requested_role': 'educateur'}
        self.assertEqual(self.client.post(self.url, dict(change, user_id=self.manager.pk)).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(change, requested_role='fondateur')).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(change, action='save_privileges', user_type='super_admin')).status_code, 403)
        self.client.post(self.url, change)
        membership.refresh_from_db()
        agent.refresh_from_db()
        self.assertEqual(membership.role, 'educateur')
        self.assertEqual(agent.requested_role, 'educateur')
        self.assertEqual(agent.module_permission.user_type, 'enseignant')
