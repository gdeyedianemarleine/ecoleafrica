from io import BytesIO
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from django_school_management.students.models import Enrollment
from .models import UserModulePermission
from .tests import SchoolModulesFixtureMixin


class AssignedImportTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:import_assigned')
        self.csv = 'Matricule;Nom;Classe\n0012;Élève Test;6ème A'

    def send(self, content, ticket='', department=None):
        upload = (SimpleUploadedFile('test.csv', content.encode()) if isinstance(content, str)
                  else SimpleUploadedFile('liste.xlsx', content))
        return self.client.post(self.url, dict(department=department or self.department.pk,
            file=upload, ticket=ticket, action='confirm' if ticket else 'preview'))

    def test_excel_round_trip(self):
        book = load_workbook(BytesIO(self.client.get(self.url+'?modele=1').content))
        sheet = book.active
        sheet.append(['0012', 'Élève', 'Test', 'F', '12/04/2013'])
        out = BytesIO()
        book.save(out)
        content = out.getvalue()
        preview = self.send(content)
        self.assertContains(preview, 'Élève Test')
        self.assertFalse(Enrollment.objects.exists())
        response = self.send(content, preview.context['ticket'])
        self.assertRedirects(response, reverse('school_modules:nouveaux_affectes'))
        dossier = Enrollment.objects.get()
        self.assertEqual((dossier.matricule, dossier.assigned_status, dossier.level, dossier.status),
                         ('0012', 'Y', '6eme', 'draft'))
        self.assertEqual(dossier.date_of_birth.isoformat(), '2013-04-12')
        self.assertEqual(dossier.department, self.department)
        self.assertEqual(dossier.academic_session, self.session)
        self.assertEqual(dossier.created_by, self.user)
        self.assertIsNone(dossier.student_id)

    def test_file_substitution_and_replay(self):
        ticket = self.send(self.csv).context['ticket']
        self.assertContains(self.send(self.csv.replace('0012', '0013'), ticket), 'Aperçu expiré')
        self.assertFalse(Enrollment.objects.exists())
        self.assertEqual(self.send(self.csv, ticket).status_code, 302)
        self.assertContains(self.send(self.csv, ticket), 'déjà utilisé')
        self.assertEqual(Enrollment.objects.count(), 1)

    def test_bad_batch(self):
        for row in ['0012;Autre;6ème A', 'abc;Autre;6ème B', 'mat001;Autre;6ème A', ';Autre;6ème A']:
            response = self.send(self.csv + '\n' + row)
            self.assertContains(response, 'Aucun dossier créé')
            self.assertNotIn('ticket', response.context)
        self.assertContains(self.send(self.csv, department=999999), 'Choisissez une classe')
        self.assertFalse(Enrollment.objects.exists())

    def test_no_create(self):
        UserModulePermission.objects.create(user=self.user, allowed_modules=['inscription'], can_create=False)
        self.assertEqual(self.send(self.csv).status_code, 403)
        self.assertFalse(Enrollment.objects.exists())
