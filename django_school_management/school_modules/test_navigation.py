"""Le menu ne montre que des pages ouvertes, et aucune page de l'école ne lui échappe."""
from django.urls import NoReverseMatch, reverse

from django_school_management.accounts.models import User as Account
from .access import MODULE
from .models import UserMenuPermission, UserModulePermission
from .navigation import MODULES
from .test_modules_ecole import SchoolCase

# Pages atteintes depuis une autre page ou réservées à un usage technique.
ELSEWHERE = {
    'toggle_conduite_moyenne', 'sms_bulk_send', 'mark_read', 'timetable_pdf', 'school_code_self_service',
    'regenerate_school_access_code', 'manage_school_invitations', 'fee_schedule_create', 'fee_invoice_create',
    'cash_register_open', 'import_assigned', 'programme_lycee', 'teacher_schedule',
}
ROLES = [key for key, _ in Account.REQUESTED_ACCOUNT_TYPE_CHOICES if key not in ('parent', 'editor', 'subscriber')]


class NavigationTests(SchoolCase):
    def menu(self, user):
        self.client.force_login(user)
        return self.client.get(reverse('account:dashboard'), follow=True).context['school_menu']

    def test_every_link_opens_for_every_role(self):
        refused = []
        for role in ROLES:
            menu = self.menu(self.agent('r_' + role, role))
            links = [item for module in menu['modules'] for item in module['links']]
            self.assertTrue(links, role)
            for item in links:
                page = self.client.get(item['url'])
                if page.status_code != 200:
                    refused.append((role, item['label'], page.status_code, getattr(page, 'url', '')))
        self.assertEqual(refused, [])

    def test_no_page_is_lost(self):
        listed = {route for module in MODULES for item in module.items for route in (item.route, *item.also.split())}
        lost = []
        for name in MODULE:
            try:
                reverse('school_modules:' + name)
            except NoReverseMatch:
                continue
            if name not in listed | ELSEWHERE:
                lost.append(name)
        self.assertEqual(lost, [])

    def test_restrictions_apply(self):
        agent = self.agent('limite', 'director')
        UserMenuPermission.objects.create(user=agent, institute=self.institute, menu_item='comptabilite', granted=False)
        labels = [module['label'] for module in self.menu(agent)['modules']]
        self.assertNotIn('Comptabilité', labels)
        self.assertIn('Notes et moyennes', labels)
        reader = self.agent('lecteur', 'secretaire')
        UserModulePermission.objects.create(user=reader, allowed_modules=['archives'], archive_sessions=['2025 - 2026'])
        self.assertEqual([module['label'] for module in self.menu(reader)['modules']], ['Archives'])

    def test_current_module_bar(self):
        page = self.client.get(reverse('school_modules:payment_history'))
        self.assertEqual(page.context['school_menu']['current']['label'], 'Comptabilité')
        self.assertContains(page, 'class="module-nav"', count=1)
        self.assertContains(page, 'href="%s" aria-current="page"' % reverse('school_modules:payment_history'))
        # Une rubrique d'une seule page n'a pas de barre.
        self.assertNotContains(self.client.get(reverse('school_modules:statistiques_hub')), 'class="module-nav"')
