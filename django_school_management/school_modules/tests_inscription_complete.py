from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester
from django_school_management.students.models import Student

from django_school_management.institute.models import InstituteProfile
from .models import StudentExtendedProfile

User = get_user_model()


class InscriptionCompleteTests(TestCase):
    def setUp(self):
        # Administrateur d'école NON-superuser (espaces cloisonnés)
        self.admin = User.objects.create_user(
            institute=InstituteProfile.objects.create(name='École de test', active=True),
            username='admin_insc',
            email='admin@ecole.ci',
            password='Password123!',
            is_staff=True,
            approval_status='a',
            requested_role='admin',
        )
        self.client = Client()
        self.client.force_login(self.admin)

    def test_get_form_has_no_department_field(self):
        resp = self.client.get(reverse('school_modules:inscription_complete'))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'name="department"')
        self.assertContains(resp, 'name="niveau_label"')

    def test_enroll_new_student_on_empty_database_with_9char_matricule(self):
        # Aucune donnée préalable (0 département, 0 semestre, 0 année scolaire, 0 batch)
        self.assertEqual(Department.objects.count(), 0)
        self.assertEqual(Semester.objects.count(), 0)
        self.assertEqual(AcademicSession.objects.count(), 0)
        self.assertEqual(Batch.objects.count(), 0)

        resp = self.client.post(reverse('school_modules:inscription_complete'), {
            'nom': "N'GUESSAN",
            'prenoms': 'KOUAMÉ JEAN',
            'date_naissance': '2012-05-14',
            'lieunaiss': 'ABIDJAN',
            'idsexe': 'M',
            'nationalite': 'IVOIRIENNE',
            'commune': 'ABOBO',
            'quartier': 'ABOBO BELLEVILLE',
            'maladie': 'Néant',
            'handicap': 'NON',
            'matricule': '25CI0012A',
            'etab_passe': 'EPP ABOBO 1',
            'classe_anterieure': 'CM2',
            'moy_passee': '14,75',
            'statut_affecte': 'Affecté',
            'niveau_label': '6ème',
            'classe_indice': 'A',
            'lv2': '',
            'regime': 'Non Boursier',
            'est_redoublant': 'non',
            'idorphelin': 'NON',
            'correspondant_type': 'PERE',
            'nom_pere': "N'GUESSAN PAUL",
            'profession_pere': 'COMPTABLE',
            'lieuservice_pere': 'PLATEAU',
            'contact_pere': '0707080910',
            'telephonewh': '0707080910',
        })
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Student.objects.count(), 1)
        st = Student.objects.first()
        self.assertEqual(st.registration_number, '25CI0012A')
        self.assertEqual(st.admission_student.name, "N'GUESSAN KOUAMÉ JEAN")
        ext = StudentExtendedProfile.objects.get(student=st)
        self.assertEqual(ext.niveau_label, '6ème')
        self.assertEqual(ext.classe_indice, 'A')
        self.assertEqual(str(ext.moyenne_passee), '14.75')

        # Un matricule en double est proprement refusé sans erreur 500
        resp_dup = self.client.post(reverse('school_modules:inscription_complete'), {
            'nom': 'KOUASSI',
            'prenoms': 'AWA',
            'niveau_label': '6ème',
            'matricule': '25CI0012A',
            'idsexe': 'F',
            'statut_affecte': 'Non Affecté',
            'telephonewh': '0102030405',
        })
        self.assertEqual(resp_dup.status_code, 302)
        self.assertEqual(Student.objects.count(), 1)
