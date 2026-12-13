from io import BytesIO
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook
from django_school_management.result.models import Result
from .grade_exports import ACTU, MOY
from .test_desps import xlsx
from .tests import SchoolModulesFixtureMixin


class GradesTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:export_grades')
        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, theory_marks=14)

    def send(self, headers, row):
        upload = xlsx(headers, row)
        upload.name = 'modele.xlsx.xls'
        return self.client.post(self.url, {'semester': self.semester.pk, 'subject': self.subject.pk, 'source': upload})

    def test_actu(self):
        response = self.send(ACTU, ['MAT001', 'Test', '', '6ème', 12])
        rows = list(load_workbook(BytesIO(response.content)).active.values)
        self.assertEqual(rows[0], ACTU)
        self.assertEqual((rows[1][4], rows[1][12]), (12, 14))

    def test_moy(self):
        row = [1, 22, 15, 3, '3ème', 'A', 555, 'Test', 'Prénom', '', None]
        self.assertContains(self.send(MOY, row), 'Ajoutez la colonne')
        response = self.send(MOY + ('matricule',), row + ['MAT001'])
        rows = list(load_workbook(BytesIO(response.content)).active.values)
        self.assertEqual(rows[0], MOY)
        self.assertEqual((rows[1][6], rows[1][-1]), (555, 14))

    def test_unknown_matricule(self):
        self.assertContains(self.send(ACTU, ['TEST']), 'inconnu')
