from .family_test_utils import force_parent
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import AcademicSession
from django_school_management.students.models import Student
from .models import FamilyLink, SchoolInvitation, UserSchoolMembership, UserMenuPermission
from .tests import SchoolModulesFixtureMixin


class FamilyTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.parent = get_user_model().objects.create_user(
            username='responsable', email='parent@example.org', institute=self.institute, approval_status='a',
            requested_role='parent', employee_or_student_id=self.student.registration_number)
        self.home = reverse('parents:home')
        self.admin_url = reverse('school_modules:family_links')
        self.data = dict(action='attach', student=self.student.pk, parent=self.parent.pk, verified='on')
        self.client.force_login(self.user)

    def test_verified_links_only_and_revocation(self):
        self.assertContains(self.client.get(self.admin_url), 'Associer un enfant')
        self.assertEqual(self.client.post(self.admin_url, dict(self.data, verified='')).status_code, 200)
        force_parent(self.client, self.parent)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertContains(self.client.get(self.home), 'Aucun enfant rattaché')
        self.assertEqual(self.client.get(self.home, {'enfant': self.student.pk}).status_code, 404)
        self.assertEqual(self.client.post(self.admin_url, self.data).status_code, 302)
        self.assertEqual(self.client.get(reverse('school_modules:impressions_hub')).status_code, 302)
        self.client.force_login(self.user)
        self.assertRedirects(self.client.post(self.admin_url, self.data), self.admin_url)
        link = FamilyLink.objects.get()
        self.assertEqual(link.updated_by, self.user)
        force_parent(self.client, self.parent)
        for tab in ('accueil', 'paiements', 'notes', 'devoirs', 'absences', 'planning',
                    'informations', 'messages', 'reunions'):
            with self.subTest(tab=tab):
                response = self.client.get(self.home, {'onglet': tab})
                self.assertContains(response, self.admission_student.name)
                self.assertIn('no-store', response['Cache-Control'])
        self.client.force_login(self.user)
        self.client.post(self.admin_url, {'action': 'revoke', 'id': link.pk})
        force_parent(self.client, self.parent)
        self.assertEqual(self.client.get(self.home, {'enfant': self.student.pk}).status_code, 404)

    def test_second_child_and_restricted_sections(self):
        other = Student.objects.create(admission_student=self.admission_student, registration_number='AUTRE',
                                       semester=self.semester, batch=self.batch, ac_session=self.session)
        self.client.post(self.admin_url, self.data)
        self.client.post(self.admin_url, dict(self.data, student=other.pk))
        force_parent(self.client, self.parent)
        response = self.client.get(self.home, {'enfant': other.pk})
        self.assertEqual(response.context['student'], other)
        self.assertEqual(len(response.context['children']), 2)
        UserMenuPermission.objects.create(institute=self.institute, user=self.parent,
                                          menu_item='communication', granted=False)
        self.assertEqual(self.client.get(self.home, {'onglet': 'messages'}).status_code, 403)
        UserSchoolMembership.objects.create(institute=self.institute, user=self.parent, role='parent', is_active=False)
        self.assertEqual(self.client.get(self.home).status_code, 403)

    def test_invitation_single_use_and_server_chosen_child(self):
        self.client.post(self.admin_url, dict(self.data, parent='', email='invited@example.org'))
        invite = SchoolInvitation.objects.get()
        url = reverse('parents:invite', args=[invite.token])
        self.assertContains(self.client.get(self.admin_url), url)
        self.client.logout()
        body = dict(username='invite', password='Test#2567d9', password_confirm='Test#2567d9',
                    student='98765', role='admin')
        result = self.client.post(url, body, follow=True)
        self.assertContains(result, self.admission_student.name)
        link = FamilyLink.objects.get()
        self.assertEqual(link.student, self.student)
        self.assertEqual(link.parent.requested_role, 'parent')
        self.client.logout()
        self.client.post(url, body)
        self.assertEqual(FamilyLink.objects.count(), 1)

    def test_only_parent_role_and_current_school(self):
        self.client.post(self.admin_url, dict(self.data, parent=self.user.pk))
        self.assertFalse(FamilyLink.objects.exists())
        self.assertEqual(self.client.get(self.home).status_code, 302)
        self.assertEqual(self.client.post(self.admin_url, self.data).status_code, 302)
        force_parent(self.client, self.parent)
        self.assertEqual(self.client.get(self.home, {'enfant': 'xxx'}).status_code, 404)
        self.assertEqual(self.client.get(self.home, {'onglet': '../finance'}).status_code, 403)

    def test_staff_email_cannot_be_reassigned_by_invitation(self):
        self.user.email = 'direction@example.org'
        self.user.save(update_fields=['email'])
        response = self.client.post(self.admin_url, dict(self.data, parent='', email='Direction@example.org'))
        self.assertContains(response, 'autre profil')
        self.assertFalse(SchoolInvitation.objects.exists())

    def test_class_on_parent_dashboard_is_current(self):
        self.client.post(self.admin_url, self.data)
        force_parent(self.client, self.parent)
        self.assertContains(self.client.get(self.home), self.department.name)
        self.institute.current_session = AcademicSession.objects.create(year=2026)
        self.institute.save()
        for tab in ('accueil', 'planning', 'devoirs'):
            response = self.client.get(self.home, {'onglet': tab})
            self.assertContains(response, self.admission_student.name)
            self.assertNotContains(response, self.department.name)
