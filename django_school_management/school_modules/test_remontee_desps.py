from io import BytesIO

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from openpyxl import load_workbook

from django_school_management.academics.models import Department, Semester
from django_school_management.result.models import Result
from django_school_management.students.models import Student
from .models import GradeScaleRecord, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class DespsGradeBatchTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:remontee_desps')
        self.export = {'action': 'export_desps', 'semester': self.semester.pk}

    def test_complete_selection_across_multiple_chunks(self):
        # Plusieurs dossiers fictifs par fiche pour ne tester que les lignes de scolarité.
        students = Student.objects.bulk_create([
            Student(
                admission_student=self.admission_student,
                registration_number=f'TEST{i:04d}',
                semester=self.semester,
            )
            for i in range(505)
        ])
        Result.objects.bulk_create([
            Result(student=student, semester=self.semester, subject=self.subject, total_marks=12)
            for student in students
        ])
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['ready_rows']), 505)
        self.assertEqual(len(response.context['blocked_rows']), 1)
        result_queries = [query for query in queries if Result._meta.db_table in query['sql']]
        self.assertLessEqual(len(result_queries), 2)

        response = self.client.post(self.url, self.export)
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        try:
            matricules = [row[1] for row in workbook.active.iter_rows(min_row=2, values_only=True)]
        finally:
            workbook.close()
        self.assertEqual(matricules, [student.registration_number for student in students])

    def test_missing_result_is_distinct_from_zero_and_scale_is_used(self):
        grade = Result.objects.create(student=self.student, semester=self.semester, subject=self.subject)
        response = self.client.get(self.url)
        self.assertEqual(len(response.context['blocked_rows']), 1)
        grade.theory_marks = 0
        grade.save()
        self.assertEqual(self.client.get(self.url).context['ready_rows'][0]['average'], 0)
        GradeScaleRecord.objects.create(result=grade, raw_score=8, scale=10, normalized_20=16)
        response = self.client.post(self.url, {'action': 'transmit_desps'})
        self.assertEqual(response.context['ready_rows'][0]['average'], 16)
        self.assertContains(response, 'Aucun envoi à la DESPS.')
        self.assertNotContains(response, 'Lot officiel conforme')

    def test_selection_is_applied_to_preview_and_workbook(self):
        second = Semester.objects.create(number=2)
        other_class = Department.objects.create(
            name='Autre classe', short_name='Autre', code=602, institute=self.institute, created_by=self.user,
        )
        for semester, mark in [(self.semester, 17), (second, 13)]:
            Result.objects.create(
                student=self.student, semester=semester, subject=self.subject, theory_marks=mark
            )
        response = self.client.get(self.url, {'department': other_class.pk})
        self.assertFalse(response.context['ready_rows'])
        selected = {'department': self.department.pk, 'semester': second.pk}
        preview = self.client.get(self.url, selected)
        self.assertEqual(preview.context['ready_rows'][0]['average'], 13)
        response = self.client.post(self.url, dict(selected, action='export_desps'))
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        try:
            self.assertEqual(workbook.active['G2'].value, 13)
        finally:
            workbook.close()

    def test_denied_export_and_unknown_selection(self):
        self.assertEqual(self.client.post(self.url, dict(self.export, department='inconnue')).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(self.export, semester='inconnu')).status_code, 404)
        UserModulePermission.objects.create(
            user=self.user, allowed_modules=['controle_desps', 'exports_excel'], can_export=False
        )
        self.assertEqual(self.client.post(self.url, self.export).status_code, 403)
        self.assertNotContains(self.client.get(self.url), 'value="export_desps"')
