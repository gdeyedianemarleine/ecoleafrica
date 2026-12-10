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