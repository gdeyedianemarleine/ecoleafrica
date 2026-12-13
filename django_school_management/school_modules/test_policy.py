from django.core.management import call_command, CommandError
from django.test import TestCase
from django.urls import reverse

from .models import SchoolPolicy, UserMenuPermission, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class PolicyTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:configuration')
        self.data = {'sector': 'prive', 'official_code': 'ci0042', 'finance_mode': 'closed'}

    def test_close_reopen(self):
        self.assertRedirects(self.client.post(self.url, self.data), self.url)
        self.assertEqual(SchoolPolicy.objects.get(institute=self.institute).official_code, 'CI0042')
        for name in ('payroll', 'record_payment', 'fee_schedule_create'):
            url = reverse('school_modules:' + name)
            self.assertEqual(self.client.post(url).status_code, 403)
            self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(self.url, dict(self.data, finance_mode='open'))
        self.assertEqual(SchoolPolicy.objects.get(institute=self.institute).finance_mode, 'open')

    def test_denied_direct_access(self):
        UserMenuPermission.objects.create(user=self.user, institute=self.institute, menu_item='parametrage', granted=False)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        with self.assertRaises(CommandError):
            call_command('configurer_ecole', utilisateur=self.user.username, ecole=self.institute.pk, sector='public')

    def test_read_only(self):
        UserModulePermission.objects.create(user=self.user, allowed_modules=['parametrage'], can_edit=False)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, dict(self.data, action='export')).status_code, 403)
        self.assertEqual(self.client.get(reverse('school_modules:payroll')).status_code, 403)

    def test_configuration_command(self):
        self.user.requested_role = 'informaticien'
        self.user.save()
        call_command('configurer_ecole', utilisateur=self.user.username, ecole=self.institute.pk, sector='public')
        self.assertEqual(SchoolPolicy.objects.get(institute=self.institute).sector, 'public')
        self.assertEqual(self.client.get(reverse('school_modules:payroll')).status_code, 403)
