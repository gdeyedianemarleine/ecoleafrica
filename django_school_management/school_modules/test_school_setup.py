import json
from io import BytesIO, StringIO
from tempfile import NamedTemporaryFile

from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from django_school_management.academics.models import AcademicSession
from django_school_management.students.models import Student
from .fee_rules import level_code
from .models import SchoolConfiguration
from .tests import SchoolModulesFixtureMixin


class SetupTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:configuration')
        self.data = dict(nom='Collège Démo', secteur='prive', type_etablissement='school', enseignement='general',
                         pays='CI', annee=2026, nommage='lettres', exercice='open', ecole=self.institute.pk,
                         ville='Dabou', agrement='AG001')

    def apply(self, **values):
        response = self.client.post(self.url, dict(self.data, **values))
        self.assertEqual(response.status_code, 302, response.context['form'].errors if response.status_code == 200 else '')
        self.institute.refresh_from_db()

    def test_scope(self):
        self.assertRedirects(self.client.get(reverse('institute:onboarding_step2')), self.url)
        self.assertEqual(self.client.post(self.url, dict(self.data, ecole=999)).status_code, 403)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_configuration_opens_no_class_and_keeps_plan(self):
        self.apply()
        self.assertEqual(self.institute.departments.count(), 1)
        self.assertEqual(self.institute.current_session.year, 2026)
        config = SchoolConfiguration.objects.get(institute=self.institute)
        config.plan = {'6ème': 3}
        config.save()
        page = self.client.get(self.url)
        self.assertContains(page, 'value="Dabou"')
        self.assertNotContains(page, 'name="classe_')
        self.apply(nommage='chiffres')
        config.refresh_from_db()
        self.assertEqual((config.plan, config.nommage), ({'6ème': 3}, 'chiffres'))
        self.assertEqual(self.institute.departments.count(), 1)
        self.assertEqual(level_code('Tle D A · 4'), 'TleD')

    def test_invalid(self):
        response = self.client.post(self.url, dict(self.data, latitude=92, rentree='2024-10-12', logo=SimpleUploadedFile('x.png', b'x')))
        self.assertEqual(response.status_code, 200)
        self.assertTrue({'latitude','rentree','logo'} <= set(response.context['form'].errors))
        self.assertFalse(SchoolConfiguration.objects.exists())
        self.assertFalse(AcademicSession.objects.filter(year=2026).exists())

    @override_settings(DEFAULT_FILE_STORAGE='django_school_management.students.portrait_storage.SchoolStorage')
    def test_logo(self):
        buf = BytesIO()
        Image.new('RGB', (12, 20)).save(buf, 'JPEG')
        self.apply(logo=SimpleUploadedFile('logo.jpg', buf.getvalue()))
        self.apply()
        logo = self.institute.logo
        self.assertTrue(logo.storage.exists(logo.name))
        self.assertTrue(logo.read().startswith(b'\x89PNG'))
        self.client.logout()
        self.assertEqual(self.client.get(logo.url).content, bytes(self.institute.configuration_ecole.logo_png))

    def test_enroll(self):
        self.apply()
        url = reverse('school_modules:inscription_complete')
        data = dict(nom='TEST', prenoms='Awa', niveau_label='6ème', matricule='25CI0012A',
                    date_naissance='2012-05-14', idsexe='F', telephonewh='0707080910')
        self.client.post(url, dict(data, classe_indice='3'))
        self.assertFalse(Student.objects.filter(registration_number=data['matricule']).exists())
        self.client.post(url, dict(data, classe_indice='B'))
        student = Student.objects.get(registration_number=data['matricule'])
        self.assertEqual(student.admission_student.choosen_department.name, '6ème B')
        self.assertEqual(student.ac_session.year, 2026)

    def test_command(self):
        with NamedTemporaryFile('w') as f:
            json.dump(dict(secteur='public', classes={'5ème':2}, nommage='chiffres'), f)
            f.flush()
            params = dict(utilisateur=self.user.username, ecole=self.institute.pk, fichier=f.name, stdout=StringIO())
            call_command('configurer_ecole', **params, simuler=True)
            self.assertFalse(SchoolConfiguration.objects.exists())
            call_command('configurer_ecole', **params)
            self.assertEqual(self.institute.configuration_ecole.nommage, 'chiffres')
            self.assertFalse(self.institute.departments.filter(name__startswith='5ème').exists())
            f.seek(0)
            f.truncate()
            json.dump(dict(classes={'inconnu':1}), f)
            f.flush()
            with self.assertRaises(CommandError):
                call_command('configurer_ecole', **params)
