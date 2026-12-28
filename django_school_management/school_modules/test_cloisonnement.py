"""Cloisonnement : école de la candidature, salaires, journal des notes, super-admin et fichiers piégés."""
from io import BytesIO
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.forms import StudentRegistrantUpdateForm
from .fichiers_echange import read_table
from .models import DeletedGradeLog, SchoolExpense
from .test_modules_ecole import SchoolCase, url


class IsolationTests(SchoolCase):
    def setUp(self):
        super().setUp()
        self.other = InstituteProfile.objects.create(name='Autre école')
        SchoolExpense.objects.create(institute=self.institute, category='salaire', label='Salaire de Yao Témoin',
                                     beneficiary='Yao Témoin', amount=275000)

    def test_applicant_stays_in_the_school(self):
        foreign = Department.objects.create(name='6ème W', short_name='6W', institute=self.other, code=995)
        form = StudentRegistrantUpdateForm(instance=self.admission_student)
        self.assertNotIn(foreign, form.fields['choosen_department'].queryset)

    def test_salary_is_anonymous_without_payroll_right(self):
        pages = (url('comptabilite_hub'), url('finance_list', 'depenses'), '/api/v1/modules/expenses/')
        for page in pages:
            self.assertContains(self.client.get(page), 'Yao Témoin')
        self.user.requested_role = 'caissiere'
        self.user.save()
        for page in pages:
            with self.subTest(page=page):
                answer = self.client.get(page)
                self.assertEqual(answer.status_code, 200)
                self.assertNotContains(answer, 'Yao Témoin')
        self.assertNotContains(self.client.get(url('finance_list', 'depenses') + '?q=Yao'), '275')

    def test_super_admin_reads_no_school_data(self):
        User = get_user_model()
        boss = User.objects.create_superuser('patron', 'patron@x.ci', 'mot-de-passe-long')
        boss.refresh_from_db()
        self.assertIsNone(boss.institute)
        # Même un ancien compte rattaché à une école n'en lit pas les données.
        User.objects.filter(pk=boss.pk).update(institute=self.institute)
        self.client.force_login(boss)
        for page in ('/api/v1/modules/expenses/', '/api/v1/students/'):
            answer = self.client.get(page)
            self.assertNotIn('Yao Témoin', answer.content.decode())
            self.assertTrue(answer.status_code == 403 or not answer.json().get('count'), page)

    def test_deleted_grades_stay_with_the_school_of_the_grade(self):
        for school, name in ((self.institute, 'Élève Ici'), (self.other, 'Élève Ailleurs')):
            DeletedGradeLog.objects.create(student_name=name, subject_name='Maths', semester_label='1', previous_marks='9',
                                           reason=f'[École {school.pk}] test', deleted_by=self.user)
        answer = self.client.get('/api/v1/modules/deleted-grades/').content.decode()
        self.assertNotIn('Ailleurs', answer)

    def test_sheet_announcing_billions_of_rows_is_refused(self):
        book, plain, trap = Workbook(), BytesIO(), BytesIO()
        book.active.append(['Matricule'])
        book.save(plain)
        with ZipFile(plain) as source, ZipFile(trap, 'w') as target:
            for item in source.infolist():
                data = source.read(item)
                if item.filename == 'xl/worksheets/sheet1.xml':
                    data = data.replace(b'</sheetData>', b'<row r="9999999999"></row></sheetData>')
                target.writestr(item, data)
        with self.assertRaisesMessage(Exception, 'lignes vides'):
            read_table(SimpleUploadedFile('piege.xlsx', trap.getvalue()))
