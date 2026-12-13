from django.test import TestCase
from django.urls import reverse
from django_school_management.institute.models import InstituteProfile
from ..models import User


class ProfileRequestTests(TestCase):
    def setUp(self):
        self.school = InstituteProfile.objects.create(name='Collège Essai', school_code='TEST09')
        self.user = User.objects.create_user(username='test1', email='test1@example.org', institute=self.school)
        self.client.force_login(self.user)
        self.path = reverse('account:profile_complete')
        self.target = reverse('school_modules:impressions_hub') + '?document=bulletin&cycle=2'
        self.data = dict(next=self.target, requested_role='comptable', email='autre@example.org')

    def test_profile_submission_and_return(self):
        response = self.client.get(self.path, {'next': self.target})
        self.assertContains(response, 'Impressions')
        self.assertContains(response, 'Professeur')
        self.assertNotContains(response, 'Subscriber')
        self.assertNotContains(response, 'value="admin"')
        self.assertNotContains(response, 'value="editor"')
        response = self.client.post(self.path, self.data, follow=True)
        self.assertEqual(response.context['next_url'], self.target)
        self.assertEqual(response.context['role_label'], 'Comptable')
        self.client.post(self.path, {'requested_role': 'teacher'})
        self.user.refresh_from_db()
        self.assertEqual((self.user.approval_status, self.user.requested_role, self.user.email),
                         ('p', 'comptable', 'test1@example.org'))
        self.user.approval_status = 'a'
        self.user.save()
        self.assertEqual(self.client.get(self.path, {'next': self.target}).url, self.target)
        for path in ('//other.example', 'https://other.example', self.path):
            self.assertEqual(self.client.get(self.path, {'next': path}).url, reverse('index_view'))

    def test_invalid_role_and_school_review(self):
        for role in ('admin', 'director', 'superuser', 'fondateur', 'editor'):
            self.assertContains(self.client.post(self.path, {'requested_role': role}), 'Ce rôle ne peut pas')
        self.client.post(self.path, self.data)
        other = InstituteProfile.objects.create(name='Autre école', school_code='TEST10')
        admin = User.objects.create_user(username='admin2', institute=other, requested_role='admin', approval_status='a')
        self.client.force_login(admin)
        url = reverse('account:user_approval', args=(self.user.pk, 1))
        self.assertEqual(self.client.post(url).status_code, 404)
        admin.institute = self.school
        admin.save()
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url).status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.approval_status, 'a')
        self.assertFalse(self.user.is_staff)

    def test_rejection_and_updated_approval(self):
        self.client.post(self.path, self.data)
        admin = User.objects.create_user(username='review', institute=self.school,
                                         requested_role='admin', approval_status='a')
        self.client.force_login(admin)
        self.client.post(reverse('account:user_approval', args=(self.user.pk, 0)))
        self.user.refresh_from_db()
        self.assertEqual(self.user.approval_status, 'd')
        self.client.force_login(self.user)
        self.client.post(self.path, self.data)
        self.client.force_login(admin)
        url = reverse('account:approval_with_modification', args=(self.user.pk,))
        self.assertEqual(self.client.post(url, {'requested_role': 'teacher'}).status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual((self.user.requested_role, self.user.approval_status), ('teacher', 'a'))
