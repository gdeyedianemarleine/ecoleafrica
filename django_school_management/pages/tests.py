from django.apps import apps
from django.contrib import admin
from django.test import SimpleTestCase, TestCase
from django.urls import NoReverseMatch, Resolver404, resolve, reverse

from django_school_management.school_modules.tests import SchoolModulesFixtureMixin


class RetiredPublicRoutesTests(SimpleTestCase):
    def test_public_routes_removed_including_payment_callbacks(self):
        for path in (
            '/admission/', '/admission/payment/1/', '/admission/sslpayment/1/',
            '/admission/ssl-success/1/', '/admission/ssl-fail/1/', '/admission/ssl-cancel/1/',
            '/admission/stripepayment/1/', '/admission/stripe-success/1/', '/admission/stripe-cancel/1/',
            '/admission/paynow/1/', '/notices/', '/notices/1/', '/notices/dashboard/publish/',
            '/articles/', '/articles/manage/', '/articles/author/name/', '/api/v1/articles/', '/blog/',
        ):
            with self.subTest(path=path), self.assertRaises(Resolver404):
                resolve(path)
        for name in ('pages:online_admission', 'articles:home', 'notices:notices'):
            with self.subTest(name=name), self.assertRaises(NoReverseMatch):
                reverse(name)

    def test_historical_models_available_but_not_registered_in_admin(self):
        for model in apps.get_app_config('articles').get_models():
            with self.subTest(model=model):
                self.assertFalse(admin.site.is_registered(model))


class InternalNavigationTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.other_user.institute = self.institute
        self.other_user.save()

    def test_internal_announcement_links_and_profile(self):
        home = self.client.get('/')
        self.assertContains(home, reverse('account_login'))
        self.assertContains(home, reverse('parents:home'))
        self.assertContains(home, reverse('super_admin_portal'))
        self.client.force_login(self.user)
        dashboard = self.client.get(reverse('index_view'))
        self.assertContains(dashboard, reverse('school_modules:announcements'))
        for path in ('/articles/', '/notices/', '/admission/'):
            self.assertNotContains(dashboard, path)
        self.assertEqual(self.user.get_author_url(), reverse('school_modules:espace_personnel'))
        self.assertEqual(self.client.get(self.user.get_author_url()).status_code, 200)
        self.other_user.requested_role = 'student'
        self.other_user.employee_or_student_id = self.student.registration_number
        self.other_user.save()
        self.client.force_login(self.other_user)
        dashboard = self.client.get(reverse('index_view'))
        self.assertContains(dashboard, reverse('school_modules:student_inbox'))
        self.assertNotContains(dashboard, reverse('school_modules:announcements'))

    def test_user_change_returns_to_school_management(self):
        path = reverse('account:user_change', args=[self.other_user.pk])
        self.assertRedirects(self.client.get(path), reverse('account_login'), fetch_redirect_response=False)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(path), path)
        response = self.client.post(path, {
            'username': self.other_user.username, 'email': self.other_user.email,
            'requested_role': 'teacher', 'approval_status': 'a',
        })
        self.assertRedirects(response, reverse('school_modules:user_access'), fetch_redirect_response=False)

    def test_shared_workspace_styles_and_school_terminology(self):
        self.client.force_login(self.user)
        dashboard = self.client.get(reverse('index_view'))
        self.assertContains(dashboard, 'data-space="school"')
        self.assertContains(dashboard, 'css/workspaces.css')
        self.assertContains(dashboard, 'js/workspaces.js')
        self.assertEqual(dashboard.context['department_label_plural'], 'Classes')
        self.institute.institute_type = 'polytechnic'
        self.institute.save()
        dashboard = self.client.get(reverse('index_view'))
        self.assertEqual(dashboard.context['semester_label'], 'Semestre')
        self.assertEqual(dashboard.context['department_label_plural'], 'Départements')
