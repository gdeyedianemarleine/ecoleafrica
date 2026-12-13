from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from .models import SchoolPolicy, UserModulePermission
from .test_desps import xlsx
from .tests import SchoolModulesFixtureMixin


class PreinscriptionTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.policy, _ = SchoolPolicy.objects.update_or_create(
            institute=self.institute, defaults={'official_code': '000190', 'sector': 'prive'}
        )
        self.client.force_login(self.user)
        self.path = reverse('school_modules:preinscriptions')

    def check(self, **extra):
        upload = xlsx(
            ['CODE_ETAB', 'MATRICULE', 'STATUT_PREINSCRIPTION', 'PHOTO_DESPS', 'NOM_PRENOMS'],
            ['000190', 'mat001', 'Oui', 'Oui', 'DEMO'],
            ['000191', 'MAT001', 'Validée', 'Non', 'AUTRE ECOLE'],
            ['000190', 'B002', 'Validée', 'Non', 'EXTRAIT SEUL'],
            [None, 'B003', 'Validée', 'Non', 'SANS CODE'],
            ['000190', 'B004', 'En attente', None, 'EN ATTENTE'],
        )
        return self.client.post(self.path, {'action': 'check', 'reference': upload, **extra})

    def test_code_scope_and_status(self):
        response = self.check(code='000191')
        self.assertNotContains(response, 'AUTRE ECOLE')
        self.assertNotContains(response, 'SANS CODE')
        self.assertEqual(response.context['excluded'], 2)
        self.assertEqual(response.context['counts']['validated'], 1)
        self.assertEqual(response.context['counts']['missing'], 2)
        self.assertEqual(response.context['counts']['unknown_photo'], 1)
        self.assertContains(response, 'Déclarée, validation inconnue')
        self.assertEqual(response.context['rows'][0]['local'], 'Oui')

    def test_individual_photo_lookup_without_local_record(self):
        response = self.check(matricule=' b002 ', filter='photo')
        self.assertContains(response, 'EXTRAIT SEUL')
        self.assertEqual(len(response.context['rows']), 1)
        self.assertEqual(response.context['rows'][0]['local'], 'Non')
        self.assertContains(self.check(matricule='MAT001', filter='photo'), 'Aucun dossier')

    def test_presence_never_implies_validation(self):
        response = self.check(reference=xlsx(['CODE_ETAB', 'MATRICULE', 'STATUT'], ['000190', 'X', 'Validée']))
        self.assertEqual(response.context['rows'][0]['status'], 'Non renseignée')
        self.assertEqual(response.context['rows'][1]['status'], 'Inconnue')
        self.assertEqual(response.context['counts']['absent'], 1)
        self.assertNotIn('validated', response.context['counts'])

    def test_report_and_model(self):
        response = self.check(action='report', filter='missing')
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertEqual([r[1] for r in list(sheet.values)[1:]], ['B002', 'B004'])
        self.assertIn('no-store', response['Cache-Control'])
        model = self.client.post(self.path, {'action': 'sample'})
        headers = list(load_workbook(BytesIO(model.content)).active.values)
        self.assertEqual(headers, [('CODE_ETAB', 'MATRICULE', 'STATUT_PREINSCRIPTION',
                                    'PHOTO_DESPS', 'NOM_PRENOMS', 'CLASSE')])

    def test_missing_configuration_cannot_be_replaced_by_post_value(self):
        self.policy.official_code = ''
        self.policy.save()
        self.assertContains(self.check(code='000190'), 'Configurez le code officiel')

    def test_foreign_file_and_duplicate(self):
        headers = ['CODE_ETAB', 'MATRICULE']
        self.assertContains(self.check(reference=xlsx(headers, ['999', 'MAT001'])), 'Aucune ligne')
        duplicate = xlsx(headers, ['000190', 'A'], ['000190', 'a'])
        self.assertContains(self.check(reference=duplicate), 'en double')

    def test_permissions(self):
        UserModulePermission.objects.create(user=self.user, allowed_modules=['controle_desps'], can_export=False)
        self.assertEqual(self.check(action='report').status_code, 403)
        self.assertEqual(self.check(action='sample').status_code, 403)
        self.assertEqual(self.check().status_code, 200)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.path).status_code, 403)

    def test_identity_discrepancy_preserves_status_and_ignores_accents(self):
        response = self.check(filter='identity')
        self.assertContains(response, 'Noms différents pour le même matricule')
        self.assertEqual(len(response.context['rows']), 1)
        matched = self.check(filter='identity', reference=xlsx(
            ['CODE_ETAB', 'MATRICULE', 'NOM_PRENOMS'], ['000190', 'MAT001', 'KONE AWA']))
        self.assertFalse(matched.context['rows'])
