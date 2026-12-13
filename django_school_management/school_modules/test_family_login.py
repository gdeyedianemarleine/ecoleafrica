from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import FamilyLink, SchoolAccessCode
from .tests import SchoolModulesFixtureMixin


class FamilyLoginTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        cache.clear()
        self.addCleanup(cache.clear)
        self.parent = self.other_user
        self.parent.institute = self.institute
        self.parent.requested_role = 'parent'
        self.parent.set_password('parent-fixture')
        self.parent.save()
        self.link = FamilyLink.objects.create(institute=self.institute, student=self.student, parent=self.parent)
        self.url = reverse('parents:login')
        self.data = dict(code='QA001', matricule='mat001', password='parent-fixture')

    def test_login(self):
        self.assertContains(self.client.get(self.url), 'Matricule')
        response = self.client.post(self.url, self.data, follow=True)
        self.assertContains(response, self.admission_student.name)
        self.assertEqual(response.wsgi_request.user, self.parent)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_fail_closed(self):
        for change in [dict(matricule='autre'), dict(code='0000000'), dict(password='invalide')]:
            self.assertContains(self.client.post(self.url, dict(self.data, **change)), 'Connexion impossible')
        self.link.active = False
        self.link.save()
        self.assertContains(self.client.post(self.url, self.data), 'Connexion impossible')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_school_suspended(self):
        SchoolAccessCode.objects.update_or_create(institute=self.institute,
                                                  defaults=dict(access_code='0081', status='suspended'))
        for code in ['QA001', '0081']:
            self.assertContains(self.client.post(self.url, dict(self.data, code=code)), 'Connexion impossible')

    def test_parallel_sessions_and_independent_logout(self):
        from django.conf import settings
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        school_key = client.cookies[settings.SESSION_COOKIE_NAME].value
        page = client.get(self.url)
        self.assertContains(page, 'Matricule')
        csrf = 'parents_' + settings.CSRF_COOKIE_NAME
        session = 'parents_' + settings.SESSION_COOKIE_NAME
        self.assertEqual(page.cookies[csrf]['path'], '/parents/')
        login = client.post(self.url, self.data, HTTP_X_CSRFTOKEN=client.cookies[csrf].value)
        self.assertEqual(login.cookies[session]['path'], '/parents/')
        self.assertEqual(client.get(reverse('parents:home')).wsgi_request.user, self.parent)
        self.assertEqual(client.get(reverse('index_view')).wsgi_request.user, self.user)
        logout = client.post(reverse('parents:logout'), HTTP_X_CSRFTOKEN=client.cookies[csrf].value)
        self.assertRedirects(logout, self.url)
        self.assertEqual(client.cookies[settings.SESSION_COOKIE_NAME].value, school_key)
        self.assertEqual(client.get(reverse('index_view')).wsgi_request.user, self.user)
        self.assertEqual(client.get(reverse('parents:home')).status_code, 302)

    def test_cross_space_cookie_rejected_and_staff_school_hidden(self):
        from django.conf import settings
        from django_school_management.institute.models import InstituteProfile
        from .models import UserSchoolMembership
        other = InstituteProfile.objects.create(name='École employeur', school_code='B900', active=True)
        UserSchoolMembership.objects.create(user=self.parent, institute=other, role='teacher')
        self.client.post(self.url, self.data)
        page = self.client.get(reverse('parents:home'))
        self.assertNotContains(page, other.name)
        self.assertEqual(self.client.post(reverse('parents:switch'), {'institute_id':other.pk}).status_code, 403)
        name = settings.SESSION_COOKIE_NAME
        self.client.cookies[name] = self.client.cookies['parents_' + name].value
        self.assertEqual(self.client.get(reverse('index_view')).status_code, 403)

    def test_legacy_and_school_form(self):
        self.assertRedirects(self.client.get('/modules/parents/?onglet=notes'), '/parents/?onglet=notes',
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get('/modules/parents/connexion/'), self.url)
        response = self.client.post(reverse('account_login'), dict(school_code='QA001',
                                    login=self.parent.username, password='parent-fixture'))
        self.assertContains(response, 'Utilisez l’espace Parents')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_parent_invitation_for_existing_employee(self):
        from django_school_management.accounts.views_school_auth import get_user_authorized_schools
        from django_school_management.institute.models import InstituteProfile
        from .models import SchoolInvitation
        employer = InstituteProfile.objects.create(name='Employeur', school_code='EMP', active=True)
        self.user.institute = employer
        self.user.is_staff = False
        self.user.requested_role = "teacher"
        self.user.email = 'employee@example.org'
        self.user.set_password('fixture-employee')
        self.user.save()
        self.client.force_login(self.user)
        invitation = SchoolInvitation.objects.create(institute=self.institute, student=self.student,
            email=self.user.email, role='parent', invited_by=self.other_user)
        page = reverse('parents:invite', args=[invitation.token])
        self.assertRedirects(self.client.get(reverse('account:accept_invitation', args=[invitation.token])), page)
        self.assertContains(self.client.post(page, {'password':'wrong'}), 'Impossible de confirmer')
        self.assertFalse(FamilyLink.objects.filter(parent=self.user).exists())
        self.assertRedirects(self.client.post(page, {'password':'fixture-employee'}), reverse('parents:home'))
        self.assertEqual(list(get_user_authorized_schools(self.user)), [employer])
        self.assertEqual(self.client.get(reverse('parents:home')).context['space'].school, self.institute)
        self.assertEqual(self.client.get(reverse('index_view')).wsgi_request.user, self.user)
