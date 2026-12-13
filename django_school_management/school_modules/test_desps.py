from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from .models import SchoolPolicy
from .tests import SchoolModulesFixtureMixin


def xlsx(*rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    stream = BytesIO()
    book.save(stream)
    return SimpleUploadedFile('extrait.xlsx', stream.getvalue())


class DespsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        SchoolPolicy.objects.update_or_create(
            institute=self.institute, defaults={'official_code': '000190', 'sector': 'prive'}
        )
        self.client.force_login(self.user)
        self.path = reverse('school_modules:desps')

    def test_lookup_uses_official_code_and_external_photo_only(self):
        response = self.client.post(self.path, {
            'action': 'check', 'matricule': 'mat001', 'code': '000200',
            'reference': xlsx(['Matricule', 'Code établissement', 'Photo'],
                              ['MAT001', '000200', 'Non'], ['OTHER', '000190', 'Oui']),
        })
        self.assertContains(response, 'Différent')
        self.assertNotContains(response, 'OTHER')
        self.assertEqual(response.context['counts'], {'different': 1, 'missing': 1, 'matched': 1})

    def test_unknown_photo_is_not_missing(self):
        response = self.client.post(self.path, {
            'action': 'check', 'reference': xlsx(['Matricule'], ['MAT001']),
        })
        self.assertContains(response, 'Non renseignée')
        self.assertEqual(response.context['counts'], {'matched': 1})

    def test_export_preserves_template_order_and_text(self):
        self.admission_student.name = '=1+1'
        self.admission_student.save()
        response = self.client.post(self.path, {
            'action': 'export', 'template': xlsx(['Matricule', 'Nom', 'CODE_ETAB'], ['OTHER']),
        })
        book = load_workbook(BytesIO(response.content))
        self.assertEqual(list(book.active.values), [
            ('Matricule', 'Nom', 'CODE_ETAB'), ('MAT001', '=1+1', '000190')
        ])
        self.assertEqual(book.active['B2'].data_type, 's')

    def test_duplicate_and_bad_file(self):
        for upload, error in [
            (xlsx(['Matricule'], ['MAT001'], ['mat001']), 'en double'),
            (SimpleUploadedFile('faux.xlsx', b'bad'), 'Classeur illisible'),
        ]:
            response = self.client.post(self.path, {'action': 'check', 'reference': upload})
            self.assertContains(response, error)

    def test_teacher_cannot_export(self):
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.post(self.path, {'action': 'export'}).status_code, 403)

    def test_headerless_list_keeps_first_record_and_ignores_internal_id(self):
        upload = xlsx(
            [1, 'MAT001', 123456, 'Nom', 'Prénom', '', '', '6ème A', '', '', '', 'x'],
            ['N°', 'MATRICULE', 'ID', 'NOM', 'PRENOMS', '', '', 'CLASSE'],
            [2, 'MAT002', 54321, 'Nom', 'Prénom', '', '', '5ème A', '', '', '', 'x'],
        )
        response = self.client.post(self.path, {'action': 'check', 'reference': upload})
        row = response.context['rows'][0]
        self.assertEqual(row['external_class'], '6ème A')
        self.assertEqual(row['external_code'], '')
        self.assertEqual(row['code_check'], 'À vérifier')

    def test_actu_moyenne_double_extension(self):
        upload = xlsx(['Matricule', 'Nom', 'Série', 'Niveau', 'Anglais'], ['MAT001', 'Test', '', '3EME', 15])
        upload.name = 'Actu-Moyenne.xlsx.xls'
        response = self.client.post(self.path, {'action': 'check', 'reference': upload})
        self.assertEqual(response.context['counts'], {'matched': 1})
        self.assertEqual(response.context['rows'][0]['external_class'], '3EME')

    def test_dfa_profiles_and_round_trip(self):
        headers = ('matricule', 'nom', 'prenoms', 'niveau', 'PROBLÈME ')
        for profile, label, level, extra in (
            ('dfa_3eme', '3ème A', '3EME', ('FAC(OUI /NON)',)),
            ('dfa_tle', 'Terminale D', 'TLE', ()),
        ):
            self.department.name = label
            self.department.save()
            response = self.client.post(self.path, {'action': 'export', 'profile': profile})
            rows = list(load_workbook(BytesIO(response.content)).active.values)
            self.assertEqual(rows[0], headers + extra)
            self.assertEqual(rows[1], ('MAT001', 'Koné', 'Awa', level, None) + (None,) * len(extra))
            upload = SimpleUploadedFile('DFA.xlsx', response.content)
            result = self.client.post(self.path, {'action': 'check', 'reference': upload})
            self.assertEqual(result.context['counts'], {'matched': 1})

    def test_dfa_excludes_other_levels(self):
        response = self.client.post(self.path, {'action': 'export', 'profile': 'dfa_3eme'})
        self.assertContains(response, 'Aucun élève de ce niveau')
