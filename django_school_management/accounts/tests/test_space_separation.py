"""
Séparation stricte des espaces ÉCOLE et SUPER-ADMIN.

- Un Super-Administrateur ne peut ni s'authentifier ni naviguer dans
  l'espace école.
- Un utilisateur école ne peut ni s'authentifier (backend Super-Admin)
  ni naviguer dans l'espace Super-Admin (console plateforme,
  administration Django), même s'il a `is_staff=True`.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from django_school_management.accounts.backends import (
    SchoolCodeBackend,
    SuperAdminBackend,
)
from django_school_management.institute.models import InstituteProfile

User = get_user_model()
MOT_DE_PASSE = 'Xy9!LongPassword2026#'  # noqa: S105


class SpaceSeparationTests(TestCase):
    def setUp(self):
        self.school = InstituteProfile.objects.create(
            name='Collège Espace Test',
            school_code='ESP001',
            active=True,
        )
        self.super_admin = User.objects.create_superuser(
            username='boss',
            email='boss@example.com',
            password=MOT_DE_PASSE,
        )
        self.ecole_user = User.objects.create_user(
            username='enseignant1',
            email='enseignant1@example.com',
            password=MOT_DE_PASSE,
        )
        self.ecole_user.approval_status = 'a'
        self.ecole_user.requested_role = 'teacher'
        self.ecole_user.institute = self.school
        self.ecole_user.is_staff = True  # même staff école : aucun accès admin
        self.ecole_user.save()

    def test_approved_staff_reaches_dashboard_without_school_logo(self):
        self.client.force_login(self.ecole_user)
        response = self.client.get(reverse('account:profile_complete'))
        self.assertRedirects(response, reverse('index_view'))

    def test_author_profile_without_school_logo(self):
        self.client.force_login(self.ecole_user)
        response = self.client.get(self.ecole_user.get_author_url())
        self.assertContains(response, self.school.name)

    # -- Backends cloisonnés -------------------------------------------

    def test_backend_ecole_refuse_superuser(self):
        backend = SchoolCodeBackend()
        self.assertFalse(backend.user_can_authenticate(self.super_admin))
        self.assertTrue(backend.user_can_authenticate(self.ecole_user))

    def test_backend_superadmin_refuse_non_superuser(self):
        backend = SuperAdminBackend()
        self.assertFalse(backend.user_can_authenticate(self.ecole_user))
        self.assertTrue(backend.user_can_authenticate(self.super_admin))

    def test_backend_superadmin_authentifie_superuser(self):
        backend = SuperAdminBackend()
        user = backend.authenticate(
            None, email='boss@example.com', password=MOT_DE_PASSE
        )
        self.assertEqual(user, self.super_admin)
        user2 = backend.authenticate(
            None, email='enseignant1@example.com', password=MOT_DE_PASSE
        )
        self.assertIsNone(user2)

    # -- Écran de connexion école ---------------------------------------

    def test_superuser_refuse_sur_login_ecole(self):
        response = self.client.post(
            reverse('account_login'),
            {
                'login': 'boss@example.com',
                'password': MOT_DE_PASSE,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Ce compte est un compte Super-Administrateur',
        )
        # Aucune session authentifiée ne doit subsister
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_utilisateur_ecole_refuse_sur_portail_superadmin(self):
        response = self.client.post(
            '/super-admin/',
            {
                'identifier': 'enseignant1@example.com',
                'password': MOT_DE_PASSE,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'strictement réservé aux Super-Administrateurs',
        )
        self.assertNotIn('_auth_user_id', self.client.session)

    # -- Middleware : superuser hors de l'espace école ------------------

    def test_superuser_redirige_hors_espace_ecole(self):
        self.client.force_login(self.super_admin)
        response = self.client.get('/dashboard/')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/platform/', response.url)

    def test_superuser_accede_a_la_console_superadmin(self):
        self.client.force_login(self.super_admin)
        response = self.client.get('/platform/')
        self.assertEqual(response.status_code, 200)

    # -- Middleware : utilisateur école hors de l'espace Super-Admin ----

    def test_utilisateur_ecole_bloque_console_plateforme(self):
        self.client.force_login(self.ecole_user)
        response = self.client.get('/platform/')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('index_view'))

    def test_utilisateur_ecole_staff_bloque_administration_django(self):
        self.client.force_login(self.ecole_user)
        response = self.client.get(reverse('admin:index'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('index_view'))
