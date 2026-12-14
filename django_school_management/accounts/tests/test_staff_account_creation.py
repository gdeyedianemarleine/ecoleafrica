from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from django_school_management.accounts.services.user_creation import (
    create_staff_account,
)

User = get_user_model()

MOT_DE_PASSE = 'Xy9!LongPassword2026#'  # noqa: S105


def payload(**remplacements):
    donnees = {
        'fonction': 'professeur',
        'nom': 'Kouadio',
        'prenoms': 'Marie Aya',
        'jour': '12',
        'mois': '03',
        'annee': '1995',
        'lieu_naissance': 'Abidjan',
        'sexe': 'F',
        'civilite': 'madame',
        'nationalite': 'IVOIRIENNE',
        'matiere': 'Mathématiques',
        'fonctionnaire': 'NON FONCTIONNAIRE',
        'type_personnel': 'PERMANENT',
        'telephone': '0701020304',
        'telephone_confirmation': '0701020304',
        'email': 'marie.kouadio@example.com',
        'email_confirmation': 'marie.kouadio@example.com',
        'login': 'mkouadio',
        'password': MOT_DE_PASSE,
        'password_confirmation': MOT_DE_PASSE,
        'matricule': 'MAT-001',
        'quartier': 'ABOBO BELLEVILLE',
    }
    donnees.update(remplacements)
    return donnees


class CreateStaffAccountServiceTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin1', email='admin@example.com',
            password=MOT_DE_PASSE,
        )
        self.admin.is_superuser = True
        self.admin.is_staff = True
        self.admin.approval_status = 'a'
        self.admin.requested_role = 'admin'
        self.admin.save()

        self.officier = User.objects.create_user(
            username='officier1', email='officier@example.com',
            password=MOT_DE_PASSE,
        )
        self.officier.approval_status = 'a'
        self.officier.requested_role = 'academic_officer'
        self.officier.save()

    def test_admin_cree_un_professeur_valide(self):
        utilisateur = create_staff_account(self.admin, payload())
        self.assertEqual(utilisateur.username, 'mkouadio')
        self.assertEqual(utilisateur.last_name, 'KOUADIO')
        self.assertEqual(utilisateur.first_name, 'MARIE AYA')
        self.assertEqual(utilisateur.requested_role, 'teacher')
        self.assertEqual(utilisateur.approval_status, 'a')
        self.assertEqual(utilisateur.matiere, 'Mathématiques')
        self.assertEqual(utilisateur.sexe, 'F')
        self.assertEqual(utilisateur.civilite, 'madame')
        self.assertEqual(utilisateur.telephone_whatsapp, '0701020304')
        self.assertEqual(str(utilisateur.date_naissance), '1995-03-12')
        self.assertEqual(utilisateur.employee_or_student_id, 'MAT-001')
        self.assertTrue(utilisateur.check_password(MOT_DE_PASSE))

    def test_officier_cree_un_compte_en_attente_approbation(self):
        utilisateur = create_staff_account(
            self.officier,
            payload(login='autre.login', email='autre@example.com',
                    email_confirmation='autre@example.com',
                    matricule='MAT-002'),
        )
        self.assertEqual(utilisateur.approval_status, 'p')

    def test_quartier_attiekoi_accepte(self):
        # Quartier présent dans cmpte.php.html (liste des 7 quartiers)
        utilisateur = create_staff_account(
            self.admin, payload(quartier='ATTIEKOI')
        )
        self.assertEqual(utilisateur.quartier, 'ATTIEKOI')

    def test_officier_ne_peut_creer_un_directeur_general(self):
        with self.assertRaises(ValidationError) as ctx:
            create_staff_account(
                self.officier, payload(fonction='directeur_general')
            )
        self.assertIn('fonction', ctx.exception.message_dict)

    def test_professeur_sans_matiere_rejete(self):
        with self.assertRaises(ValidationError) as ctx:
            create_staff_account(self.admin, payload(matiere='NEANT'))
        self.assertIn('matiere', ctx.exception.message_dict)

    def test_date_naissance_invalide_rejetee(self):
        with self.assertRaises(ValidationError) as ctx:
            create_staff_account(self.admin, payload(jour='31', mois='02'))
        self.assertIn('date_naissance', ctx.exception.message_dict)

    def test_nom_obligatoire(self):
        with self.assertRaises(ValidationError) as ctx:
            create_staff_account(self.admin, payload(nom=''))
        self.assertIn('nom', ctx.exception.message_dict)

    def test_confirmation_telephone_incoherente(self):
        with self.assertRaises(ValidationError) as ctx:
            create_staff_account(
                self.admin, payload(telephone_confirmation='0709999999')
            )
        self.assertIn('telephone_confirmation', ctx.exception.message_dict)

    def test_confirmation_email_incoherente(self):
        with self.assertRaises(ValidationError) as ctx:
            create_staff_account(
                self.admin,
                payload(email_confirmation='autre@example.com'),
            )
        self.assertIn('email_confirmation', ctx.exception.message_dict)

    def test_login_deja_utilise_insensible_casse(self):
        create_staff_account(self.admin, payload())
        with self.assertRaises(ValidationError) as ctx:
            create_staff_account(
                self.admin,
                payload(login='MKOUADIO'),
            )
        self.assertIn('login', ctx.exception.message_dict)

    def test_email_deja_utilise_insensible_casse(self):
        create_staff_account(self.admin, payload())
        with self.assertRaises(ValidationError) as ctx:
            create_staff_account(
                self.admin,
                payload(
                    login='nouveau.login',
                    email='MARIE.KOUADIO@EXAMPLE.COM',
                    email_confirmation='MARIE.KOUADIO@EXAMPLE.COM',
                    matricule='MAT-099',
                ),
            )
        self.assertIn('email', ctx.exception.message_dict)

    def test_acteur_non_autorise(self):
        intrus = User.objects.create_user(
            username='intrus', email='intrus@example.com',
            password=MOT_DE_PASSE,
        )
        intrus.approval_status = 'a'
        intrus.requested_role = 'teacher'
        intrus.save()
        with self.assertRaises(PermissionError):
            create_staff_account(intrus, payload())


class CreateStaffAccountViewTests(TestCase):
    def setUp(self):
        # Administrateur ÉCOLE (non-superuser) : l'espace école est
        # cloisonné, un Super-Administrateur ne peut pas y naviguer.
        self.admin = User.objects.create_user(
            username='adminvue', email='adminvue@example.com',
            password=MOT_DE_PASSE,
        )
        self.admin.is_staff = True
        self.admin.approval_status = 'a'
        self.admin.requested_role = 'admin'
        self.admin.save()
        self.url = reverse('account:create_staff_account')

    def test_page_affichee_pour_admin(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Création de compte personnel')

    def test_post_valide_cree_le_compte(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.url, payload())
        self.assertRedirects(
            response, self.url, fetch_redirect_response=False
        )
        self.assertTrue(
            User.objects.filter(username='mkouadio').exists()
        )

    def test_post_invalide_reaffiche_les_erreurs(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url, payload(telephone_confirmation='0709999999')
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'La confirmation du numéro WhatsApp ne correspond pas.',
        )
        self.assertFalse(
            User.objects.filter(username='mkouadio').exists()
        )

    def test_acces_refuse_pour_utilisateur_simple(self):
        simple = User.objects.create_user(
            username='simple', email='simple@example.com',
            password=MOT_DE_PASSE,
        )
        simple.approval_status = 'a'
        simple.requested_role = 'teacher'
        simple.save()
        self.client.force_login(simple)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)

    def test_personnel_hors_zone_sans_discipline(self):
        self.client.force_login(self.admin)
        data = payload(fonction='secretaire', quartier='Grand-Bassam', date_naissance='1991-08-03')
        data.pop('matiere')
        response = self.client.post(self.url, data)
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        staff = User.objects.get(username='mkouadio')
        self.assertEqual(staff.quartier, 'Grand-Bassam')
        self.assertEqual(staff.matiere, '')
        self.assertEqual(staff.date_naissance.isoformat(), '1991-08-03')

    def test_professeur_avec_matiere_obligatoire(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.url, payload(matiere='NEANT'))
        self.assertContains(response, 'Choisissez votre matière principale.')
        self.assertNotContains(response, MOT_DE_PASSE)
        self.assertFalse(User.objects.filter(username='mkouadio').exists())
