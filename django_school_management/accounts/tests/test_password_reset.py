"""Mot de passe oublié : demande, courriel, nouveau mot de passe, connexion."""
import re

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from django_school_management.institute.models import InstituteProfile

User = get_user_model()


class PasswordResetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.school = InstituteProfile.objects.create(name='Collège du Lac', active=True, school_code='4411')
        self.user = User.objects.create_user('awa', 'awa@lac.test', 'Ancien-mdp-1', institute=self.school,
                                             requested_role='secretaire', approval_status='a')
        self.url = reverse('password_reset')

    def ask(self, email='awa@lac.test'):
        return self.client.post(self.url, {'email': email}, follow=True)

    def test_complete_path(self):
        self.assertContains(self.ask(), 'Consultez votre messagerie')
        message, = mail.outbox
        self.assertEqual(message.subject, 'Votre nouveau mot de passe École Pro Africa')
        self.assertIn('Collège du Lac', message.body)
        self.assertIn('Votre identifiant : awa', message.body)
        # Le lien mène à l'application, pas au domaine d'exemple du module « sites ».
        link = re.search(r'http://testserver(/\S+)', message.body)[1]
        page = self.client.get(link, follow=True)
        self.assertContains(page, 'Nouveau mot de passe')
        done = self.client.post(page.request['PATH_INFO'], {
            'new_password1': 'Mangue-verte-92', 'new_password2': 'Mangue-verte-92'}, follow=True)
        self.assertEqual(done.status_code, 200)
        self.assertContains(done, reverse('account_login'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Mangue-verte-92'))
        used = self.client.get(link, follow=True)
        self.assertEqual(used.status_code, 200)
        self.assertNotContains(used, 'new_password1')

    def test_unknown_address_gets_the_same_answer(self):
        self.assertContains(self.ask('inconnu@lac.test'), 'Consultez votre messagerie')
        self.assertEqual(mail.outbox, [])

    def test_platform_account_is_not_recoverable_here(self):
        User.objects.create_superuser('racine', 'racine@lac.test', 'Racine-mdp-1')
        self.ask('racine@lac.test')
        self.assertEqual(mail.outbox, [])

    def test_repeated_requests_are_limited(self):
        for _ in range(5):
            self.ask()
        self.assertContains(self.ask(), 'Trop de demandes')
        self.assertEqual(len(mail.outbox), 5)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.dummy.EmailBackend')
    def test_says_so_when_no_mail_can_leave(self):
        self.assertContains(self.client.get(self.url), 'Demandez un nouveau mot de passe à la direction')
        self.assertContains(self.ask(), 'Demandez un nouveau mot de passe à la direction')

    def test_old_addresses_and_invalid_link(self):
        for old in ('/accounts/password/reset/', '/account/auth/password_reset/'):
            self.assertRedirects(self.client.get(old), self.url)
        page = self.client.get(reverse('password_reset_confirm', args=['x', 'x']))
        self.assertContains(page, self.url)

    def test_change_password_when_signed_in(self):
        self.client.force_login(self.user)
        page = self.client.post(reverse('account:password_change'), {
            'old_password': 'Ancien-mdp-1', 'new_password1': 'Mangue-verte-92',
            'new_password2': 'Mangue-verte-92'}, follow=True)
        self.assertContains(page, 'Votre nouveau mot de passe est enregistré')
