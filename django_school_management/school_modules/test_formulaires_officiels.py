"""Formulaires de la DESPS : préremplissage honnête, PDF, suivi et cloisonnement."""
from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.test import SimpleTestCase
from pypdf import PdfReader

from django_school_management.academics.models import AcademicSession

from .formulaires_models import DemarcheOfficielle as Demarche
from .formulaires_officiels import FORMS, prefill
from .formulaires_pdf import FOLDER, Unprintable, fill
from .models import AnnualAcademicResult, SchoolPolicy, StudentExtendedProfile
from .test_modules_ecole import SchoolCase, url


def text(content):
    return ' '.join(' '.join(p.extract_text() for p in PdfReader(BytesIO(content)).pages).split())


class PdfTests(SimpleTestCase):
    def test_official_files_are_shipped(self):
        for slug, count in (('immatriculation', 6), ('renoncement', 1), ('seconde', 2)):
            reader = PdfReader(FOLDER / f'{slug}.pdf')
            self.assertEqual(len(reader.pages), count)
            self.assertTrue(all(p < count for d in FORMS[slug]['documents'] for p in d[2]))

    def test_nothing_is_silently_cut_or_replaced(self):
        names = 'MARIE-FRANÇOISE BÉATRICE ÉLÉONORE AÏSSATOU'  # plus de 31 cases
        self.assertIn(names, text(fill('immatriculation', {'prenoms': names}, (4,), 't', 's')))
        self.assertIn('Łukasz', text(fill('seconde', {'demandeur': 'Łukasz'}, (0,), 't', 's')))
        for data in ({'demandeur': 'NOM ' * 60}, {'demandeur': '王'}, {'matricule': '1234567890'}):
            with self.assertRaises(Unprintable) as error:
                fill('renoncement', data, (0,), 't', 's')
            self.assertEqual(list(error.exception.errors), list(data))


class FormTests(SchoolCase):
    def setUp(self):
        super().setUp()
        self.session = AcademicSession.objects.create(year=2026, created_by=self.user)
        self.institute.current_session = self.session
        self.institute.save()
        self.student.ac_session = self.session
        self.student.registration_number = None
        self.student.save()
        self.person = self.student.admission_student
        self.person.date_of_birth, self.person.mothers_name = date(2013, 2, 9), 'NON RENSEIGNÉ'
        self.person.save()
        self.profile = StudentExtendedProfile.objects.create(
            student=self.student, lieu_naissance='BOBO-DIOULASSO', nationalite='BURKINABÈ', correspondant_type='PERE',
            etablissement_anterieur='ÉCOLE DE BOBO', classe_anterieure='CM2', profession_pere='MAÇON')
        SchoolPolicy.objects.create(institute=self.institute, sector='prive', official_code='012345', region='ABIDJAN 1')

    def space(self, user=None):
        from .workspace import Workspace
        return Workspace(type('R', (), {'user': user or self.user, 'session': {}})())

    def test_prefill_keeps_unknowns_empty(self):
        data, check, year = prefill(self.space(), self.student, 'immatriculation')
        self.assertEqual((data['nom'], data['prenoms'], data['niveau'], data['code'], year),
                         ('Koné', 'Awa', '6ème', '012345', 2026))
        self.assertEqual(data['cursus_2025_etablissement'], 'ÉCOLE DE BOBO')
        self.assertEqual(data['cursus_2026_tutelle'], 'ABIDJAN 1')
        for key in ('mere', 'redoublant', 'lv2', 'pays_naissance', 'pays_precedent', 'bepc', 'acte_numero', 'cp1'):
            self.assertNotIn(key, data)
        self.assertTrue({'nom', 'nationalite', 'precedent'} <= check)
        page = self.client.get(url('formulaire_officiel', 'immatriculation', self.student.pk))
        self.assertIn('Nom et prénoms de la mère', page.context['missing'])
        self.assertContains(page, FORMS['immatriculation']['source'])
        self.assertContains(page, 'Campagne 2026-2027')

    def test_other_year_is_not_written_under_2025(self):
        self.student.ac_session = AcademicSession.objects.get(year=2025)
        self.student.save()
        data, _, _ = prefill(self.space(), self.student, 'immatriculation')
        self.assertNotIn('precedent', data)
        self.assertContains(self.client.get(url('formulaire_officiel', 'immatriculation', self.student.pk)),
                            'Le modèle concerne l’année 2026-2027')

    def test_only_validated_results_of_this_school(self):
        past = AcademicSession.objects.create(year=2024, created_by=self.user)
        result = dict(student=self.student, academic_session=past, level_code='CM1', mga='13.25')
        AnnualAcademicResult.objects.create(institute=self.other, validation_status='validated', **result)
        own = AnnualAcademicResult.objects.create(institute=self.institute, validation_status='draft', **result)
        self.assertNotIn('cursus_2024_niveau', prefill(self.space(), self.student, 'immatriculation')[0])
        own.validation_status = 'validated'
        own.save()
        self.assertEqual(prefill(self.space(), self.student, 'immatriculation')[0]['cursus_2024_moyenne'], '13,25')

    def test_school_role_in_waiver(self):
        self.student.registration_number = '12345678A'
        self.student.save()
        data = prefill(self.space(), self.student, 'renoncement', 'accueil')[0]
        self.assertEqual((data['accueil'], data['origine']), (self.institute.name, 'ÉCOLE DE BOBO'))
        self.assertEqual((data['demandeur'], data['lien'], data['matricule']), ('Koné Ibrahim', 'père', '12345678A'))
        data = prefill(self.space(), self.student, 'renoncement', 'origine')[0]
        self.assertEqual((data['origine'], data['code_origine']), (self.institute.name, '012345'))
        self.assertNotIn('accueil', data)

    def test_download_and_errors(self):
        address = url('formulaire_officiel', 'immatriculation', self.student.pk)
        answers = dict(nom='KONÉ', prenoms='AWA', date_naissance='2013-02-09', lieu='BOBO-DIOULASSO', document='dossier')
        response = self.client.post(address, answers)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(len(PdfReader(BytesIO(response.content)).pages), 5)
        self.assertIn('KONÉ AWA', text(response.content))
        self.assertIn('09/02/2013 à BOBO-DIOULASSO', text(response.content))
        self.assertEqual(len(PdfReader(BytesIO(self.client.post(address, dict(answers, document='lettre')).content)).pages), 1)
        self.person.refresh_from_db()
        self.assertEqual(self.person.name, 'Koné Awa')
        self.assertContains(self.client.post(address, dict(answers, date_naissance='2090-01-01')), 'ne peut pas être future')
        self.assertContains(self.client.post(address, dict(answers, prenoms='A' * 200)), 'trop long')
        self.assertEqual(self.client.post(address, dict(answers, document='autre')).status_code, 404)
        second = url('formulaire_officiel', 'seconde', self.student.pk)
        self.assertContains(self.client.post(second, dict(document='fiche', mo='21')), 'entre 0 et 20')
        self.assertContains(self.client.post(second, dict(document='fiche', matricule='123')), 'neuf cases')

    def test_hub_search_and_blank(self):
        page = self.client.get(url('formulaires_officiels'), {'formulaire': 'seconde', 'q': 'kone awa'})
        self.assertContains(page, url('formulaire_officiel', 'seconde', self.student.pk))
        self.assertContains(page, 'view/fiche-demande-transfert/')
        page = self.client.get(url('formulaires_officiels'), {'formulaire': 'seconde', 'q': 'Étranger'})
        self.assertContains(page, 'Aucun élève trouvé')
        blank = self.client.get(url('formulaire_vierge', 'renoncement'))
        self.assertEqual(b''.join(blank.streaming_content), (FOLDER / 'renoncement.pdf').read_bytes())
        self.assertEqual(self.client.get(url('formulaire_vierge', 'transfert')).status_code, 404)

    def demarche(self, **data):
        return self.client.post(url('demarche_eleve', self.student.pk), {
            'action': 'create', 'type': 'immatriculation', 'date': '2026-09-10', 'statut': 'constitue', **data}, follow=True)

    def test_follow_up_until_matricule(self):
        self.demarche(numero='ab-1')
        row = Demarche.objects.get()
        self.assertEqual((row.institute, row.student, row.numero, row.updated_by), (self.institute, self.student, 'AB-1', self.user))
        self.assertContains(self.demarche(numero='AB-1'), 'déjà suivi')
        self.assertContains(self.demarche(matricule='26000001B'), 'demande d’immatriculation validée')
        self.assertContains(self.demarche(date='2090-01-01'), 'future')
        self.assertEqual(Demarche.objects.count(), 1)
        self.demarche(action='matricule', demarche=row.pk)
        self.student.refresh_from_db()
        self.assertIsNone(self.student.registration_number)
        page = self.demarche(action='update', demarche=row.pk, statut='valide', numero='AB-1', matricule='26 000001b')
        self.assertContains(page, 'Enregistrer le matricule 26000001B sur le dossier')
        self.student.refresh_from_db()
        self.assertIsNone(self.student.registration_number)  # proposé, jamais écrit d'office
        self.foreign.registration_number = '26000001b'
        self.foreign.save()
        self.assertContains(self.demarche(action='matricule', demarche=row.pk), 'déjà attribué')
        self.foreign.registration_number = 'EXT099'
        self.foreign.save()
        page = self.demarche(action='matricule', demarche=row.pk)
        self.student.refresh_from_db()
        self.assertEqual(self.student.registration_number, '26000001B')
        self.assertNotContains(page, 'Enregistrer le matricule')

    def test_other_school_sees_nothing(self):
        row = Demarche.objects.create(institute=self.other, student=self.foreign, type='transfert', numero='SECRET-9')
        self.assertNotContains(self.client.get(url('formulaires_officiels')), 'SECRET-9')
        for slug in FORMS:
            self.assertEqual(self.client.get(url('formulaire_officiel', slug, self.foreign.pk)).status_code, 404)
        self.assertEqual(self.client.post(url('demarche_eleve', self.foreign.pk), {'action': 'create'}).status_code, 404)
        self.assertEqual(self.demarche(action='update', demarche=row.pk).status_code, 404)
        # Une démarche d'une autre école ne suit pas l'élève.
        Demarche.objects.create(institute=self.other, student=self.student, type='transfert', numero='SECRET-8')
        self.assertNotContains(self.client.get(url('student_dossier', self.student.pk)), 'SECRET-8')

    def test_rights(self):
        names = [url('formulaires_officiels'), url('formulaire_officiel', 'seconde', self.student.pk),
                 url('formulaire_vierge', 'seconde')]
        for role in ('teacher', 'accountant', 'secretaire', 'educateur'):
            self.client.force_login(self.agent('u-' + role, role))
            for name in names:
                self.assertEqual(self.client.get(name).status_code, 403, (role, name))
            self.assertEqual(self.demarche().status_code, 403, role)
        self.client.force_login(self.agent('scolarite'))
        for name in names:
            self.assertEqual(self.client.get(name).status_code, 200, name)
        # L'informaticien suit les demandes, sans pouvoir modifier un dossier élève.
        self.client.force_login(self.agent('info', 'informaticien'))
        self.assertEqual(self.demarche(statut='valide', matricule='26000002C').status_code, 200)
        self.assertEqual(self.demarche(action='matricule', demarche=Demarche.objects.get().pk).status_code, 403)
        self.client.force_login(self.agent('lecture', allowed_modules=['inscription', 'notes'], can_create=False,
                                           can_edit=False, can_print=False))
        self.assertEqual(self.demarche().status_code, 403)
        self.assertEqual(self.client.post(names[1], {'document': 'fiche'}).status_code, 403)

    def test_deadline_notice(self):
        address = url('formulaire_officiel', 'immatriculation', self.student.pk)
        for day, late in ((date(2026, 10, 12), False), (date(2026, 10, 13), True)):
            with patch('django_school_management.school_modules.formulaires_officiels.timezone.localdate', return_value=day):
                page = self.client.get(address)
            self.assertEqual(any('dépassées' in a for a in page.context['alerts']), late)
