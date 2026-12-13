"""
Suite de tests de sécurité et de non-régression pour l'authentification
par code unique d'établissement (4 chiffres + UUID) — ÉCOLE PRO AFRICA.

Couvre les 16 scénarios obligatoires + configuration des coefficients MENA/DPFC
+ formulaire de réinscription des anciens élèves en 2 étapes.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester
from django_school_management.accounts.views_school_auth import (
    CODE_VERIFY_MAX_ATTEMPTS,
    SESSION_SCHOOL_CODE_KEY,
    SESSION_SCHOOL_ID_KEY,
    revoke_school_sessions,
)
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import (
    AnnualAcademicResult,
    SchoolAccessCode,
    SchoolInvitation,
    StudentExtendedProfile,
    UserSchoolMembership,
)
from django_school_management.students.models import AdmissionStudent, Student

User = get_user_model()


class SchoolAccessCodeSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.password = "Securite#2026!"

        self.school_a = InstituteProfile.objects.create(
            name="Collège Moderne d'Abidjan",
            school_code="1234",
            active=True,
        )
        self.code_a = SchoolAccessCode.objects.create(
            institute=self.school_a,
            access_code="1234",
            status=SchoolAccessCode.STATUS_ACTIVE,
        )

        # Code commençant par zéro (test #3)
        self.school_zero = InstituteProfile.objects.create(
            name="Lycée Excellence Cocody",
            school_code="0042",
            active=True,
        )
        self.code_zero = SchoolAccessCode.objects.create(
            institute=self.school_zero,
            access_code="0042",
            status=SchoolAccessCode.STATUS_ACTIVE,
        )

        self.user_a = User.objects.create_user(
            username="prof_a",
            email="prof_a@ecole-a.ci",
            password=self.password,
            institute=self.school_a,
            requested_role="teacher",
            approval_status="a",
            is_active=True,
        )
        UserSchoolMembership.objects.create(
            user=self.user_a, institute=self.school_a, role="teacher", is_active=True
        )

        self.user_zero = User.objects.create_user(
            username="prof_zero",
            email="prof_zero@ecole-zero.ci",
            password=self.password,
            institute=self.school_zero,
            requested_role="teacher",
            approval_status="a",
            is_active=True,
        )
        UserSchoolMembership.objects.create(
            user=self.user_zero, institute=self.school_zero, role="teacher", is_active=True
        )

        self.superuser = User.objects.create_superuser(
            username="super_lebest",
            email="super@ecoleproafrica.ci",
            password=self.password,
        )

        # Administrateur d'école (NON-superuser) pour les pages école :
        # les espaces école et Super-Admin sont strictement cloisonnés.
        self.admin_a = User.objects.create_user(
            username="admin_a",
            email="admin_a@ecole-a.ci",
            password=self.password,
            institute=self.school_a,
            requested_role="admin",
            approval_status="a",
            is_active=True,
        )
        UserSchoolMembership.objects.create(
            user=self.admin_a, institute=self.school_a, role="admin", is_active=True
        )

    def _verify_code(self, client, code):
        return client.post(
            reverse("account:verify_school_code_api"),
            data={"school_code": code},
        )

    # 1. Code valide
    def test_01_valid_code(self):
        client = Client()
        resp = self._verify_code(client, "1234")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["valid"])
        self.assertEqual(data["school_code"], "1234")
        self.assertEqual(client.session[SESSION_SCHOOL_ID_KEY], self.school_a.pk)

    # 2. Code invalide
    def test_02_invalid_code(self):
        client = Client()
        resp = self._verify_code(client, "9999")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data["valid"])
        self.assertEqual(data["error_code"], "not_found")
        self.assertNotIn(SESSION_SCHOOL_ID_KEY, client.session)

    # 3. Code commençant par zéro (préservation des zéros initiaux)
    def test_03_leading_zero_code_preserved(self):
        client = Client()
        resp = self._verify_code(client, "0042")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["valid"])
        self.assertEqual(data["school_code"], "0042")
        self.assertEqual(client.session[SESSION_SCHOOL_CODE_KEY], "0042")

    # 4. Code expiré
    def test_04_expired_code_rejected(self):
        self.code_a.expires_at = timezone.now() - timedelta(hours=1)
        self.code_a.save(update_fields=["expires_at"])
        client = Client()
        resp = self._verify_code(client, "1234")
        data = resp.json()
        self.assertFalse(data["valid"])
        self.assertEqual(data["error_code"], "expired")

    # 5. Code révoqué
    def test_05_revoked_code_rejected(self):
        self.code_a.status = SchoolAccessCode.STATUS_REVOKED
        self.code_a.save(update_fields=["status"])
        client = Client()
        resp = self._verify_code(client, "1234")
        data = resp.json()
        self.assertFalse(data["valid"])
        self.assertEqual(data["error_code"], "revoked")

    # 6. Établissement suspendu
    def test_06_suspended_school_rejected(self):
        self.school_a.active = False
        self.school_a.save(update_fields=["active"])
        client = Client()
        resp = self._verify_code(client, "1234")
        data = resp.json()
        self.assertFalse(data["valid"])
        self.assertEqual(data["error_code"], "suspended")

    # 7. Mot de passe incorrect
    def test_07_wrong_password_rejected(self):
        client = Client()
        self._verify_code(client, "1234")
        resp = client.post(
            reverse("account_login"),
            {"school_code": "1234", "login": "prof_a", "password": "WrongPassword!"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

    # 8. Compte désactivé
    def test_08_disabled_account_rejected(self):
        self.user_a.is_active = False
        self.user_a.save(update_fields=["is_active"])
        client = Client()
        self._verify_code(client, "1234")
        resp = client.post(
            reverse("account_login"),
            {"school_code": "1234", "login": "prof_a", "password": self.password},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

    # 9. Compte appartenant à un autre établissement
    def test_09_other_school_account_rejected(self):
        client = Client()
        self._verify_code(client, "0042")
        resp = client.post(
            reverse("account_login"),
            {"school_code": "0042", "login": "prof_a", "password": self.password},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

    # 10. Tentative de brute force (limitation de débit -> HTTP 429)
    def test_10_brute_force_rate_limit(self):
        client = Client()
        for _ in range(CODE_VERIFY_MAX_ATTEMPTS):
            r = self._verify_code(client, "8888")
            self.assertEqual(r.status_code, 200)
        blocked = self._verify_code(client, "8888")
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["error_code"], "rate_limited")

    # 11. Modification frauduleuse de l'identifiant établissement lors du switch
    def test_11_fraudulent_school_id_switch_blocked(self):
        client = Client()
        client.force_login(self.user_a)
        resp = client.post(
            reverse("account:school_auth_switch"),
            {"institute_id": self.school_zero.pk},
        )
        self.assertEqual(resp.status_code, 403)

    # 12. Tentative d'élévation de privilèges via invitation
    def test_12_privilege_escalation_via_invitation_blocked(self):
        inv = SchoolInvitation.objects.create(
            institute=self.school_a,
            email="nouveau_prof@ecole-a.ci",
            role="teacher",
            invited_by=self.superuser,
        )
        client = Client()
        resp = client.post(
            reverse("account:accept_invitation", args=[inv.token]),
            {
                "username": "nouveau_prof",
                "password": self.password,
                "password_confirm": self.password,
                "role": "admin",
                "is_superuser": "1",
                "is_staff": "1",
            },
        )
        self.assertEqual(resp.status_code, 302)
        created = User.objects.get(username="nouveau_prof")
        self.assertFalse(created.is_superuser)
        self.assertFalse(created.is_staff)
        self.assertEqual(created.requested_role, "teacher")

    def test_existing_account_invitation_requires_matching_session(self):
        invitation = SchoolInvitation.objects.create(
            institute=self.school_zero, email=self.user_a.email, role="teacher"
        )
        url = reverse("account:accept_invitation", args=[invitation.token])
        response = self.client.post(url, {
            "username": "autre", "password": self.password, "password_confirm": self.password,
        })
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.client.force_login(self.user_zero)
        self.assertEqual(self.client.post(url).status_code, 403)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)

        self.client.force_login(self.user_a)
        self.assertEqual(self.client.post(url).status_code, 302)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(self.client.session[SESSION_SCHOOL_ID_KEY], self.school_zero.pk)

    def test_management_rights_apply_only_to_selected_school(self):
        UserSchoolMembership.objects.filter(user=self.user_a).update(role="director")
        UserSchoolMembership.objects.create(user=self.user_a, institute=self.school_zero, role="teacher")
        self.client.force_login(self.user_a)
        session = self.client.session
        session[SESSION_SCHOOL_ID_KEY] = self.school_zero.pk
        session.save()
        for name in ("manage_school_invitations", "regenerate_school_access_code", "school_code_self_service"):
            self.assertEqual(self.client.post(reverse("school_modules:" + name)).status_code, 403)
        session[SESSION_SCHOOL_ID_KEY] = self.school_a.pk
        session.save()
        for name in ("manage_school_invitations", "school_code_self_service"):
            self.assertEqual(self.client.get(reverse("school_modules:" + name)).status_code, 200)
        self.assertEqual(self.client.post(reverse("school_modules:regenerate_school_access_code")).status_code, 302)
        self.client.post(reverse("school_modules:manage_school_invitations"), {
            "action": "create_invitation", "role": "teacher", "email": "new@example.com",
        })
        self.assertTrue(SchoolInvitation.objects.filter(institute=self.school_a, invited_by=self.user_a).exists())

    # 13. Changement d'établissement autorisé
    def test_13_authorized_school_switch_succeeds(self):
        UserSchoolMembership.objects.create(
            user=self.user_a, institute=self.school_zero, role="teacher", is_active=True
        )
        client = Client()
        client.force_login(self.user_a)
        resp = client.post(
            reverse("account:school_auth_switch"),
            {"institute_id": self.school_zero.pk},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(client.session[SESSION_SCHOOL_ID_KEY], self.school_zero.pk)
        self.assertEqual(client.session[SESSION_SCHOOL_CODE_KEY], "0042")

    # 14. Révocation d'une session lors de la suspension d'un établissement
    def test_14_session_revocation_on_school_suspend(self):
        client = Client()
        self._verify_code(client, "1234")
        client.force_login(self.user_a)
        session_key = client.session.session_key
        self.assertTrue(Session.objects.filter(session_key=session_key).exists())
        revoked = revoke_school_sessions(self.school_a)
        self.assertGreaterEqual(revoked, 1)
        self.assertFalse(Session.objects.filter(session_key=session_key).exists())

    # 15. Isolation des données multi-établissements & code seul n'ouvre pas les données
    def test_15_code_alone_cannot_access_school_data(self):
        client = Client()
        self._verify_code(client, "1234")
        # Non authentifié malgré un code école valide -> doit être redirigé vers l'authentification
        resp = client.get(reverse("school_modules:comptabilite_hub"))
        self.assertEqual(resp.status_code, 302)
        self.assertTrue("login" in resp.url or "account" in resp.url)

    # 16. Connexion des anciens comptes après migration (rétrocompatibilité sans UserSchoolMembership)
    def test_16_legacy_account_login_after_migration(self):
        legacy_user = User.objects.create_user(
            username="ancien_directeur",
            email="ancien@ecole-a.ci",
            password=self.password,
            institute=self.school_a,
            requested_role="admin",
            approval_status="a",
            is_active=True,
        )
        client = Client()
        self._verify_code(client, "1234")
        resp = client.post(
            reverse("account_login"),
            {"school_code": "1234", "login": legacy_user.email, "password": self.password},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.wsgi_request.user.is_authenticated)

    # Bonus : Vérification page Coefficients MENA/DPFC & Formulaire de réinscription 2 étapes
    def test_17_coefficients_mena_and_reinscription_ancien_flow(self):
        client = Client()
        client.force_login(self.admin_a)

        # Page coefficients + horaires officiels MENA
        r_coeff = client.get(reverse("school_modules:subject_coefficients"))
        self.assertEqual(r_coeff.status_code, 200)
        self.assertContains(r_coeff, "Circulaire N° 02509")

        # Création d'un ancien élève pour tester la réinscription 2 étapes
        dept = Department.objects.create(name="Tle A", short_name="TA", code=901)
        sess_old = AcademicSession.objects.create(year=2024)
        sess_new = AcademicSession.objects.create(year=2025)
        sem = Semester.objects.create(number=1)
        batch = Batch.objects.create(year=sess_old, number=1, department=dept)
        adm = AdmissionStudent.objects.create(
            name="ACHIAPO YAPI ALAIN DELMAS",
            gender="M",
            fathers_name="ACHIAPO",
            mothers_name="KOUASSI",
            current_address="ANYAMA BROFODOUME",
            permanent_address="ANYAMA BROFODOUME",
            mobile_number="0700000001",
            guardian_mobile_number="0700000001",
            department_choice=dept,
            choosen_department=dept,
            admitted=True,
            paid=True,
        )
        st = Student.objects.create(
            admission_student=adm,
            registration_number="15046840E",
            semester=sem,
            ac_session=sess_old,
            batch=batch,
            guardian_mobile="0700000001",
            admitted_by=self.superuser,
        )

        # Résultat annuel officiel N-1 : MGA < seuil (10/20) + conseil clôturé + statut validé
        # -> redoublant en Terminale (niveau terminal, redoublement autorisé par défaut).
        self.school_a.current_session = sess_new
        self.school_a.save(update_fields=["current_session"])
        AnnualAcademicResult.objects.create(
            institute=self.school_a,
            student=st,
            academic_session=sess_old,
            department=dept,
            level_code="Terminale",
            classe_label="Tle A",
            serie="A",
            mga=Decimal("8.50"),
            council_decision=AnnualAcademicResult.DECISION_REDOUBLANT,
            council_closed=True,
            validation_status=AnnualAcademicResult.STATUS_VALIDATED,
        )

        # Étape 1/2 : recherche
        r_step1 = client.get(reverse("school_modules:reinscription_ancien") + "?q=ACHIAPO")
        self.assertEqual(r_step1.status_code, 200)
        self.assertContains(r_step1, "15046840E")

        # Étape 2/2 : affichage pré-rempli + validation POST
        r_step2 = client.get(reverse("school_modules:reinscription_ancien_detail", args=[st.pk]))
        self.assertEqual(r_step2.status_code, 200)
        self.assertContains(r_step2, "ACHIAPO")

        r_post = client.post(
            reverse("school_modules:reinscription_ancien_detail", args=[st.pk]),
            {
                "matricule": "15046840E",
                "nom": "ACHIAPO",
                "prenoms": "YAPI ALAIN DELMAS",
                "jour": "20",
                "mois": "03",
                "annee": "2005",
                "lieunaiss": "COSROU",
                "idsexe": "M",
                "idnationalite": "IVOIRIENNE",
                "idcommune": "ANYAMA",
                "idquartier": "BROFODOUME",
                "maladie": "NEANT",
                "idhandicap": "NON",
                "etab_passe": "COLLEGE PRIVE MIC-CI ESPOIR",
                "ac_session": sess_new.pk,
                "libelleniveau2": "Tle A",
                "moy_passee": "11.5",
                "libellestatut_affecte": "Affecté",
                "libelleniveau": "Tle A",
                "libelleindice": "1",
                "idlv2": "Allemand",
                "regime": "Non Boursier",
                "idorphelin": "NON",
                "idtypeparent": "TUTEUR",
                "telephonewh": "0700000001",
            },
        )
        self.assertEqual(r_post.status_code, 302)
        st.refresh_from_db()
        self.assertEqual(st.ac_session_id, sess_new.pk)
        ext = StudentExtendedProfile.objects.get(student=st)
        self.assertEqual(ext.lieu_naissance, "COSROU")
        self.assertEqual(ext.statut_affecte, "Affecté")
        self.assertEqual(ext.lv2, "Allemand")

    def test_18_ecolemedia_modules_smoke_and_workflows(self):
        client = Client()
        client.force_login(self.admin_a)
        for url_name in (
            "school_modules:cahier_de_texte",
            "school_modules:devoirs_notifications",
            "school_modules:transferts_eleves",
            "school_modules:repartition_auto",
            "school_modules:actualisation_eleves",
        ):
            r = client.get(reverse(url_name))
            self.assertEqual(r.status_code, 200, f"Échec sur {url_name}")

