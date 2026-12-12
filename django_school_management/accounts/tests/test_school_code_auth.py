"""
Tests pour l'authentification par school_code (ECOLE_PRO_AFRICA)
"""

from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model
from django.http import HttpRequest
from unittest.mock import patch

from django_school_management.institute.models import InstituteProfile
from django_school_management.accounts.services.auth import SchoolCodeAuthService
from django_school_management.accounts.forms_school_code import SchoolCodeAuthenticationForm

User = get_user_model()


class SchoolCodeAuthServiceTest(TestCase):
    """Tests pour le service d'authentification par school_code."""

    @classmethod
    def setUpTestData(cls):
        """Créer les données de test."""
        cls.institute = InstituteProfile.objects.create(
            name="École Test",
            school_code="ECD001",
            active=True,
        )

        cls.user = User.objects.create_user(
            username="testuser",
            email="test@example.com",
            password="testpassword123",
            institute=cls.institute,
            approval_status='a',  # approuvé
        )

    def test_is_school_code_format_valid(self):
        """Tester la validation du format school_code valide."""
        self.assertTrue(SchoolCodeAuthService._is_school_code_format("ECD001"))
        self.assertTrue(SchoolCodeAuthService._is_school_code_format("SCH002"))
        self.assertTrue(SchoolCodeAuthService._is_school_code_format("ABC123"))

    def test_is_school_code_format_invalid(self):
        """Tester la validation du format school_code invalide."""
        self.assertFalse(SchoolCodeAuthService._is_school_code_format("ec001"))  # minuscule
        self.assertFalse(SchoolCodeAuthService._is_school_code_format("EC001"))   # 2 lettres
        self.assertFalse(SchoolCodeAuthService._is_school_code_format("ECD01"))   # 2 chiffres
        self.assertFalse(SchoolCodeAuthService._is_school_code_format("test"))
        self.assertFalse(SchoolCodeAuthService._is_school_code_format("ECD"))
        self.assertFalse(SchoolCodeAuthService._is_school_code_format(""))
        self.assertFalse(SchoolCodeAuthService._is_school_code_format(None))

    def test_authenticate_by_school_code_success(self):
        """Tester l'authentification réussie par school_code."""
        user = SchoolCodeAuthService.authenticate_by_school_code(
            "ECD001", "testpassword123"
        )
        self.assertEqual(user, self.user)

    def test_authenticate_by_school_code_wrong_password(self):
        """Tester l'authentification avec un mot de passe incorrect."""
        user = SchoolCodeAuthService.authenticate_by_school_code(
            "ECD001", "wrongpassword"
        )
        self.assertIsNone(user)

    def test_authenticate_by_school_code_nonexistent_school(self):
        """Tester l'authentification avec un school_code qui n'existe pas."""
        user = SchoolCodeAuthService.authenticate_by_school_code(
            "XYZ999", "somepassword"
        )
        self.assertIsNone(user)

    def test_authenticate_by_school_code_empty_credentials(self):
        """Tester l'authentification avec des identifiants vides."""
        self.assertIsNone(SchoolCodeAuthService.authenticate_by_school_code("", "password"))
        self.assertIsNone(SchoolCodeAuthService.authenticate_by_school_code("ECD001", ""))
        self.assertIsNone(SchoolCodeAuthService.authenticate_by_school_code(None, "password"))


class SchoolCodeAuthenticationFormTest(TestCase):
    """Tests pour le formulaire d'authentification par school_code."""

    @classmethod
    def setUpTestData(cls):
        """Créer les données de test."""
        cls.institute = InstituteProfile.objects.create(
            name="École Test Form",
            school_code="FOR001",
            active=True,
        )

        cls.user = User.objects.create_user(
            username="formuser",
            email="form@example.com",
            password="formpassword123",
            institute=cls.institute,
            approval_status='a',
        )

        cls.factory = RequestFactory()

    def _create_request(self):
        """Créer une requête HTTP pour les tests."""
        return self.factory.post('/login/', {})

    def test_form_valid_with_school_code(self):
        """Tester le formulaire valide avec school_code."""
        request = self._create_request()
        form = SchoolCodeAuthenticationForm(
            data={
                'login': 'FOR001',
                'password': 'formpassword123',
            },
            request=request
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_form_invalid_with_wrong_password(self):
        """Tester le formulaire avec mot de passe incorrect."""
        request = self._create_request()
        form = SchoolCodeAuthenticationForm(
            data={
                'login': 'FOR001',
                'password': 'wrongpassword',
            },
            request=request
        )
        self.assertFalse(form.is_valid())

    def test_form_invalid_nonexistent_school(self):
        """Tester le formulaire avec un school_code inexistant."""
        request = self._create_request()
        form = SchoolCodeAuthenticationForm(
            data={
                'login': 'NON001',
                'password': 'somepassword',
            },
            request=request
        )
        self.assertFalse(form.is_valid())

    def test_form_fallback_to_email_authentication(self):
        """Tester que le formulaire fonctionne aussi avec email standard."""
        request = self._create_request()
        form = SchoolCodeAuthenticationForm(
            data={
                'login': 'form@example.com',
                'password': 'formpassword123',
            },
            request=request
        )
        # Le formulaire doit authentifier via allauth (email)
        # Note: allauth utilise la recherche par email pour l'authentification
        self.assertTrue(form.is_valid(), form.errors)


class TwoStepSchoolAuthFlowTest(TestCase):
    """Tests E2E de l'authentification des écoles en 2 étapes."""

    @classmethod
    def setUpTestData(cls):
        cls.school_a = InstituteProfile.objects.create(
            name="Collège Espoir A",
            school_code="ESP001",
            active=True,
        )
        cls.school_b = InstituteProfile.objects.create(
            name="Lycée Horizon B",
            school_code="HOR002",
            active=False,
        )
        cls.user_a = User.objects.create_user(
            username="user_a",
            email="user_a@espoir.ci",
            password="Password123!",
            institute=cls.school_a,
            approval_status='a',
        )
        cls.user_b = User.objects.create_user(
            username="user_b",
            email="user_b@horizon.ci",
            password="Password123!",
            institute=cls.school_b,
            approval_status='a',
        )
        cls.superuser = User.objects.create_superuser(
            username="super_admin",
            email="super@ecolepro.ci",
            password="SuperPassword123!",
        )

    def test_verify_school_code_api_get_valid_and_invalid(self):
        res_ok = self.client.get('/account/api/verify-school-code/', {'school_code': 'esp001'})
        self.assertEqual(res_ok.status_code, 200)
        data = res_ok.json()
        self.assertTrue(data['valid'])
        self.assertEqual(data['school_code'], 'ESP001')
        self.assertEqual(data['name'], 'Collège Espoir A')

        res_bad = self.client.get('/account/api/verify-school-code/', {'school_code': 'ZZZ999'})
        self.assertFalse(res_bad.json()['valid'])

        res_inactive = self.client.get('/account/api/verify-school-code/', {'school_code': 'HOR002'})
        self.assertFalse(res_inactive.json()['valid'])

    def test_two_step_login_success_and_reset(self):
        step1 = self.client.post('/account/api/verify-school-code/', {'school_code': 'ESP001'})
        self.assertEqual(step1.status_code, 200)
        self.assertTrue(step1.json()['valid'])
        self.assertEqual(self.client.session.get('selected_school_code'), 'ESP001')

        step2 = self.client.post('/accounts/login/', {
            'school_code': 'ESP001',
            'login': 'user_a@espoir.ci',
            'password': 'Password123!',
        })
        self.assertEqual(step2.status_code, 302)
        self.assertEqual(int(self.client.session.get('_auth_user_id', 0)), self.user_a.pk)

        reset = self.client.post('/account/school-auth/reset/', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(reset.status_code, 200)
        self.assertIsNone(self.client.session.get('selected_school_code'))

    def test_two_step_login_rejects_user_from_other_school(self):
        self.client.post('/account/api/verify-school-code/', {'school_code': 'ESP001'})
        res = self.client.post('/accounts/login/', {
            'school_code': 'ESP001',
            'login': 'user_b@horizon.ci',
            'password': 'Password123!',
        })
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_two_step_login_refuses_superuser_any_school(self):
        # Cloisonnement des espaces : un Super-Administrateur ne se
        # connecte jamais depuis l'espace école, même avec un code valide.
        self.client.post('/account/api/verify-school-code/', {'school_code': 'ESP001'})
        res = self.client.post('/accounts/login/', {
            'school_code': 'ESP001',
            'login': 'super@ecolepro.ci',
            'password': 'SuperPassword123!',
        })
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Ce compte est un compte Super-Administrateur')
        self.assertNotIn('_auth_user_id', self.client.session)


    def test_super_admin_login_rejects_regular_user_and_accepts_superuser(self):
        self.assertEqual(self.client.get('/super-admin/').status_code, 200)
        self.assertEqual(self.client.get('/account/super-admin/login/').status_code, 200)

        # Un utilisateur non-superuser doit être refusé
        res_denied = self.client.post('/account/super-admin/login/', {
            'identifier': 'user_a@espoir.ci',
            'password': 'Password123!',
            'destination': 'dashboard',
        })
        self.assertEqual(res_denied.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

        # Un superuser doit être connecté et redirigé vers le dashboard
        res_ok = self.client.post('/account/super-admin/login/', {
            'identifier': 'super@ecolepro.ci',
            'password': 'SuperPassword123!',
            'destination': 'dashboard',
        })
        self.assertEqual(res_ok.status_code, 302)
        self.assertEqual(int(self.client.session.get('_auth_user_id', 0)), self.superuser.pk)
