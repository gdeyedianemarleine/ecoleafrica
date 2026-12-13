"""
Inscription utilisateur publique (espace école) depuis la page de
connexion : formulaire « création de compte personnel » accessible sans
compte, rattaché à l'établissement sélectionné (code à 4 chiffres),
compte en attente de validation. La page de connexion ne doit plus
exposer ni « Changer d'établissement » ni « Espace Super-Admin ».
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from django_school_management.accounts.tests.test_staff_account_creation import (
    payload,
)
from django_school_management.institute.models import InstituteProfile

User = get_user_model()


class PublicRegistrationTests(TestCase):
    def setUp(self):
        self.school = InstituteProfile.objects.create(
            name='Collège Inscription Test',
            school_code='ESP001',
            active=True,
        )
        self.url = reverse('account:register')

    def _select_school(self, client):
        response = client.post(
            reverse('account:verify_school_code_api'),
            {'school_code': 'ESP001'},
        )
        self.assertEqual(response.status_code, 200)

    def test_redirige_vers_login_sans_etablissement_selectionne(self):
        response = self.client.get(self.url)
        self.assertRedirects(
            response, reverse('account_login'),
            fetch_redirect_response=False,
        )

    def test_page_inscription_affichee_apres_selection_ecole(self):
        self._select_school(self.client)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Inscription utilisateur')
        self.assertContains(response, 'Collège Inscription Test')

    def test_post_valide_cree_un_compte_en_attente(self):
        self._select_school(self.client)
        response = self.client.post(self.url, payload())
        self.assertRedirects(
            response, reverse('account_login'),
            fetch_redirect_response=False,
        )
        utilisateur = User.objects.get(username='mkouadio')
        self.assertEqual(utilisateur.approval_status, 'p')
        self.assertEqual(utilisateur.institute, self.school)
        self.assertFalse(utilisateur.is_superuser)
        self.assertFalse(utilisateur.is_staff)

    def test_post_fonction_privilegiee_refusee_en_auto_inscription(self):
        self._select_school(self.client)
        response = self.client.post(
            self.url, payload(fonction='fondateur')
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username='mkouadio').exists())

    def test_page_login_sans_changer_etablissement_ni_superadmin(self):
        response = self.client.get(reverse('account_login'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Changer d')
        self.assertNotContains(response, 'Espace Super-Admin')
        self.assertContains(response, self.url)

    def test_demande_sans_matiere_pour_comptable(self):
        self._select_school(self.client)
        data = payload(fonction='comptable', date_naissance='1995-03-12', quartier='Bouaké, Air France')
        for key in ('jour', 'mois', 'annee', 'matiere'):
            data.pop(key)
        response = self.client.post(self.url, data)
        self.assertRedirects(response, reverse('account_login'), fetch_redirect_response=False)
        user = User.objects.get(username='mkouadio')
        self.assertEqual(user.approval_status, 'p')
        self.assertFalse(user.matiere)

    def test_formulaire_limite_aux_fonctions_autorisees(self):
        self._select_school(self.client)
        response = self.client.get(self.url)
        self.assertContains(response, 'type="date"')
        self.assertNotContains(response, 'value="fondateur"')
        self.assertNotContains(response, 'value="directeur_general"')
        data = payload(date_naissance='1995-02-31', password='Court7', matiere='')
        response = self.client.post(self.url, data)
        for key in ('date_naissance', 'password', 'matiere'):
            self.assertIn(key, response.context['form'].errors)
        self.assertNotContains(response, 'Court7')
        self.assertFalse(User.objects.filter(username='mkouadio').exists())

    def test_pages_publiques_retirees(self):
        for path in ('/accounts/signup/', '/accounts/password/reset/', '/password-reset/',
                     '/articles/', '/blog/', '/admission/', '/notices/'):
            with self.subTest(path=path):
                self.assertIn(self.client.get(path).status_code, (404, 410))
