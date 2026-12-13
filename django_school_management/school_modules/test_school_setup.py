import json
from io import BytesIO, StringIO
from tempfile import NamedTemporaryFile

from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from django_school_management.academics.models import AcademicSession, Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student
from .fee_rules import level_code
from .models import SchoolConfiguration
from .school_setup import LEVELS
from .tests import SchoolModulesFixtureMixin


class SetupTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:configuration')
        self.data = dict(nom='Collège Démo', secteur='prive', type_etablissement='school', enseignement='general',
                         pays='CI', annee=2026, nommage='lettres', exercice='open', ecole=self.institute.pk,
                         ville='Dabou', agrement='AG001', **{f'classe_{LEVELS.index("6ème")}': 2})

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

    def test_classes(self):
        other = InstituteProfile.objects.create(name='Autre', current_session=self.session)
        Department.objects.create(name='6ème B', short_name='6B', institute=other, code=603, created_by=self.user)
        self.apply()
        self.apply()
        self.assertEqual(self.institute.departments.count(), 2)
        self.assertTrue(self.institute.departments.filter(name=f'6ème B · {self.institute.pk}').exists())
        self.assertEqual(self.institute.current_session.year, 2026)
        other.refresh_from_db()
        self.assertEqual(other.current_session.year, 2025)
        self.assertContains(self.client.get(self.url), 'value="Dabou"')
        self.apply(nommage='chiffres')
        self.assertEqual(self.institute.departments.count(), 4)
        self.assertTrue(self.institute.departments.filter(name='6ème 2').exists())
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
        self.client.post(url, dict(data, classe_indice='Z'))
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
            self.assertTrue(self.institute.departments.filter(name='5ème 2').exists())
            f.seek(0)
            f.truncate()
            json.dump(dict(classes={'inconnu':1}), f)
            f.flush()
            with self.assertRaises(CommandError):
                call_command('configurer_ecole', **params)
