from rest_framework.test import APITestCase

from django_school_management.institute.models import InstituteProfile
from .models import SchoolAccessCode, SchoolInvitation, UserSchoolMembership
from .tests import SchoolModulesFixtureMixin


class SchoolAccessTests(SchoolModulesFixtureMixin, APITestCase):
    base = '/api/v1/modules/'

    def setUp(self):
        self.create_base_fixtures()
        self.other = InstituteProfile.objects.create(name='Autre école', school_code='4872', active=True)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_authenticate(self.user)

    def test_local_management_not_staff_flag(self):
        self.other_user.is_staff = True
        self.other_user.save()
        self.client.force_authenticate(self.other_user)
        for resource in ('access-codes', 'memberships', 'invitations', 'reinscription/collective-preview'):
            self.assertEqual(self.client.get(self.base + resource + '/').status_code, 403)
        self.client.force_authenticate(self.user)
        UserSchoolMembership.objects.create(user=self.user, institute=self.other, role='teacher')
        session = self.client.session
        session['selected_school_id'] = self.other.pk
        session.save()
        self.assertEqual(self.client.get(self.base + 'memberships/').status_code, 403)

    def test_membership_roles_and_revocation(self):
        url = self.base + 'memberships/'
        data = {'user': self.other_user.pk, 'role': 'teacher'}
        for invalid in ({'user': self.user.pk}, {'role': 'director'}, {'institute': self.other.pk}):
            self.assertEqual(self.client.post(url, {**data, **invalid}).status_code, 400)
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 201, response.content)
        detail = url + str(response.data['id']) + '/'
        self.assertEqual(self.client.patch(detail, {'role': 'admin'}).status_code, 400)
        self.assertEqual(self.client.delete(detail).status_code, 204)
        self.assertFalse(UserSchoolMembership.objects.get().is_active)

    def test_invitation_roles_and_account_protection(self):
        url = self.base + 'invitations/'
        data = {'email': 'new@example.org', 'role': 'teacher'}
        for invalid in ({'email': self.user.email}, {'role': 'admin'}, {'institute': self.other.pk}):
            self.assertEqual(self.client.post(url, {**data, **invalid}).status_code, 400)
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 201, response.content)
        invitation = SchoolInvitation.objects.get()
        self.assertEqual(invitation.invited_by, self.user)
        self.assertEqual(invitation.institute, self.institute)
        self.assertEqual(response.data['token'], invitation.token)
        self.assertNotContains(self.client.get(url), invitation.token)
        self.assertEqual(self.client.patch(url + str(invitation.pk) + '/', {'role': 'director'}).status_code, 400)

    def test_code_scope_and_regeneration(self):
        url = self.base + 'access-codes/'
        other = SchoolAccessCode.objects.create(institute=self.other, access_code='4872')
        self.assertEqual(self.client.get(url + str(other.pk) + '/').status_code, 404)
        response = self.client.post(url, {})
        self.assertEqual(response.status_code, 201, response.content)
        detail = url + str(response.data['id']) + '/'
        self.assertEqual(self.client.post(detail + 'regenerate/').status_code, 200)
        self.institute.refresh_from_db()
        current = SchoolAccessCode.objects.get(institute=self.institute)
        self.assertEqual(current.access_code, self.institute.school_code)
        current.status = 'revoked'
        current.save()
        self.assertEqual(self.client.post(detail + 'regenerate/').status_code, 403)
        self.assertEqual(self.client.post(detail + 'reactivate/').status_code, 403)
