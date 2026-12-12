"""
Tests pour l'immuabilité du school_code (InstituteProfile) et la sécurité associée.

Couvre :
- Le garde-fou save() : toute modification de school_code sans le flag
  `_allow_school_code_change` lève ValueError.
- Les opérations Super-Admin légitimes (rotation atomique, régénération hub).
- La fermeture de la vulnérabilité institute_info_view (POST school_code ignoré).
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import SchoolAccessCode

User = get_user_model()


class SchoolCodeImmutabilityTest(TestCase):
    """Garde-fou modèle : school_code est immuable après création."""

    def setUp(self):
        self.institute = InstituteProfile.objects.create(
            name="École Test",
            school_code="ECD001",
            active=True,
        )

    def test_save_prevents_school_code_change_without_flag(self):
        """Modifier school_code sans flag lève ValueError et ne persiste rien."""
        self.institute.name = "Nouveau Nom"
        self.institute.school_code = "CHG002"
        with self.assertRaises(ValueError) as ctx:
            self.institute.save()
        self.assertIn("immuable", str(ctx.exception))
        self.institute.refresh_from_db()
        self.assertEqual(self.institute.school_code, "ECD001")
        # Aucun autre champ ne doit avoir été persisté (le save a été bloqué)
        self.assertEqual(self.institute.name, "École Test")

    def test_save_allows_change_with_flag(self):
        """Le flag _allow_school_code_change autorise la modification (usage Super-Admin)."""
        self.institute.school_code = "NEW002"
        self.institute._allow_school_code_change = True
        self.institute.save(update_fields=["school_code"])
        self.institute.refresh_from_db()
        self.assertEqual(self.institute.school_code, "NEW002")

    def test_save_allows_other_fields_without_flag(self):
        """Les autres champs restent modifiables normalement ; school_code intact."""
        self.institute.name = "Nom Modifié"
        self.institute.motto = "Discipline et Excellence"
        self.institute.save(update_fields=["name", "motto"])
        self.institute.refresh_from_db()
        self.assertEqual(self.institute.name, "Nom Modifié")
        self.assertEqual(self.institute.motto, "Discipline et Excellence")
        self.assertEqual(self.institute.school_code, "ECD001")

    def test_save_same_value_is_not_a_change(self):
        """Ré-enregistrer la même valeur de school_code ne lève pas d'erreur."""
        self.institute.school_code = "ECD001"
        self.institute.save(update_fields=["school_code"])  # must not raise
        self.institute.refresh_from_db()
        self.assertEqual(self.institute.school_code, "ECD001")

    def test_create_with_school_code(self):
        """Le school_code peut être défini à la création (sans flag)."""
        new_institute = InstituteProfile.objects.create(
            name="Nouvelle École",
            school_code="NEW003",
            active=True,
        )
        self.assertEqual(new_institute.school_code, "NEW003")

    def test_first_code_assignment_allowed_when_empty(self):
        """Un établissement sans code peut en recevoir un (attribution initiale)."""
        empty = InstituteProfile.objects.create(name="École Sans Code", active=True)
        empty.school_code = "INI001"
        empty.save(update_fields=["school_code"])  # must not raise
        empty.refresh_from_db()
        self.assertEqual(empty.school_code, "INI001")

    def test_school_code_uniqueness_enforced(self):
        """La contrainte d'unicité reste active sur school_code."""
        from django.db import IntegrityError, transaction

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                InstituteProfile.objects.create(
                    name="Doublon",
                    school_code="ECD001",
                    active=True,
                )

    def test_school_code_cleared_to_null_is_blocked(self):
        """Vider un school_code existant est aussi une modification -> bloqué."""
        self.institute.school_code = None
        with self.assertRaises(ValueError):
            self.institute.save(update_fields=["school_code"])


class InstituteInfoViewSecurityTest(TestCase):
    """institute_info_view ne doit plus permettre de changer school_code."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "Securite#2026!"
        cls.institute = InstituteProfile.objects.create(
            name="École Infos",
            school_code="INF001",
            active=True,
        )
        cls.school_user = User.objects.create_user(
            username="school_user",
            email="school_user@ecole.ci",
            password=cls.password,
            institute=cls.institute,
            requested_role="admin",
            approval_status="a",
            is_active=True,
        )

    def test_school_user_cannot_change_school_code_via_info_view(self):
        """POST school_code à institute_info_view est ignoré ; le reste est accepté."""
        self.client.login(username="school_user", password=self.password)
        response = self.client.post(
            reverse("school_modules:institute_info"),
            {
                "name": "Nouveau Nom",
                "motto": "Nouvelle Devise",
                "school_code": "CHANGE01",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.institute.refresh_from_db()
        self.assertEqual(self.institute.school_code, "INF001")  # inchangé
        self.assertEqual(self.institute.name, "Nouveau Nom")  # champ légitime OK
        self.assertEqual(self.institute.motto, "Nouvelle Devise")

    def test_info_view_requires_login(self):
        """La vue reste protégée par login_required."""
        response = self.client.get(reverse("school_modules:institute_info"))
        self.assertEqual(response.status_code, 302)


class SuperAdminSchoolCodeOperationsTest(TestCase):
    """Les voies légitimes Super-Admin continuent de fonctionner."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "SuperPass#2026!"
        cls.institute = InstituteProfile.objects.create(
            name="École Super",
            school_code="SUP001",
            active=True,
        )
        cls.school_code_obj = SchoolAccessCode.objects.create(
            institute=cls.institute,
            access_code="SUP001",
            status=SchoolAccessCode.STATUS_ACTIVE,
        )
        cls.superuser = User.objects.create_superuser(
            username="super_admin",
            email="super@epa.ci",
            password=cls.password,
        )
        cls.school_user = User.objects.create_user(
            username="schooluser2",
            email="school2@ecole.ci",
            password=cls.password,
            institute=cls.institute,
            requested_role="teacher",
            approval_status="a",
            is_active=True,
        )

    def test_super_admin_can_rotate_school_code(self):
        """rotate_school_code_atomic change le code malgré l'immuabilité."""
        from django_school_management.platform_admin.services import (
            rotate_school_code_atomic,
        )

        original_code = self.institute.school_code
        code_obj = rotate_school_code_atomic(self.superuser, self.institute, reason="Test")
        self.institute.refresh_from_db()
        self.assertNotEqual(self.institute.school_code, original_code)
        self.assertEqual(len(self.institute.school_code), 4)
        self.assertEqual(self.institute.school_code, code_obj.access_code)
        # L'entrée SchoolAccessCode existante est conservée (pas de perte de données)
        self.school_code_obj.refresh_from_db()
        self.assertEqual(self.school_code_obj.pk, code_obj.pk)

    def test_direct_model_write_without_flag_still_blocked_for_superuser(self):
        """Même un superuser ne peut pas modifier school_code sans le flag."""
        self.institute.school_code = "HACK99"
        with self.assertRaises(ValueError):
            self.institute.save()

    def test_super_admin_can_regenerate_via_hub(self):
        """L'action regenerate_code du hub Super-Admin fonctionne toujours."""
        self.client.login(username="super_admin", password=self.password)
        original_code = self.institute.school_code
        response = self.client.post(
            reverse("school_modules:super_admin_hub"),
            {
                "action": "regenerate_code",
                "school_id": self.institute.pk,
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.institute.refresh_from_db()
        self.assertNotEqual(self.institute.school_code, original_code)
        self.assertEqual(len(self.institute.school_code), 4)
        # SchoolAccessCode est synchronisé
        self.school_code_obj.refresh_from_db()
        self.assertEqual(self.school_code_obj.access_code, self.institute.school_code)
        self.assertEqual(self.school_code_obj.status, SchoolAccessCode.STATUS_ACTIVE)

    def test_school_user_cannot_access_super_admin_hub(self):
        """Un utilisateur d'école est redirigé loin du hub Super-Admin."""
        self.client.login(username="schooluser2", password=self.password)
        response = self.client.get(reverse("school_modules:super_admin_hub"))
        self.assertEqual(response.status_code, 302)

    def test_school_user_cannot_regenerate_via_hub(self):
        """Un utilisateur d'école ne peut pas déclencher regenerate_code."""
        self.client.login(username="schooluser2", password=self.password)
        original_code = self.institute.school_code
        response = self.client.post(
            reverse("school_modules:super_admin_hub"),
            {
                "action": "regenerate_code",
                "school_id": self.institute.pk,
            },
            follow=True,
        )
        self.institute.refresh_from_db()
        self.assertEqual(self.institute.school_code, original_code)
