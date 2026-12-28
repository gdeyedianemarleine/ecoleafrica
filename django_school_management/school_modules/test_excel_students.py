from datetime import timedelta
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from django_school_management.academics.models import AcademicSession, Semester
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result
from django_school_management.students.models import Student
from .excel_students import FORMATS
from .grade_exports import ACTU
from .models import (GradeScaleRecord, StudentConductAbsence, StudentExtendedProfile,
                     UserMenuPermission, UserModulePermission)
from .tests import SchoolModulesFixtureMixin


class ExcelStudentsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.current_session = self.session
        self.institute.onboarding_completed = True
        self.institute.save()
        self.department.name = '3ème'
        self.department.save()
        self.profile, _ = StudentExtendedProfile.objects.update_or_create(
            student=self.student, defaults={'classe_indice': 'A', 'regime_bourse': 'Demi-Boursier',
                                            'whatsapp_correspondant': '0102030405'}
        )
        self.client.force_login(self.user)
        self.url = reverse('school_modules:excel_students')
        today = timezone.localdate(self.student.created).isoformat()
        self.params = dict(year=str(self.session.pk), classe=f'{self.department.pk}:A', niveau='3ème',
                           trimestre='1', matiere=str(self.subject.pk), debut=today, fin=today)

    def sheet(self, slug, **changes):
        fields = next(f.split() for key, _, f in FORMATS if key == slug)
        params = {name: self.params[name] for name in ['year'] + fields}
        response = self.client.get(self.url, {**params, 'type': slug, **changes})
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response['Content-Type'], slug)
        self.assertIn('no-store', response['Cache-Control'])
        return load_workbook(BytesIO(response.content)).active

    def test_all_distinct_exports_and_metadata(self):
        response = self.client.get(self.url)
        self.assertEqual(len(response.context['formats']), 19)
        self.assertEqual(len(set(slug for slug, _, _ in FORMATS)), 19)
        self.assertEqual(response.context['year'], str(self.session.pk))
        self.assertEqual(response.context['classes'], [(self.params['classe'], '3ème A')])
        for slug, _, _ in FORMATS:
            with self.subTest(slug=slug):
                self.assertEqual(self.sheet(slug).max_row, 2)
        self.assertEqual(self.sheet('contacts_whatsapp')['E2'].value, '0102030405')
        self.assertEqual(self.sheet('dfa_dpes')['F1'].value, 'FAC(OUI /NON)')
        self.assertEqual(self.sheet('saisie_moyenne')['F2'].value, self.subject.name)

    def test_grades_use_bulletins_and_preserve_zero_and_missing(self):
        result = Result.objects.create(student=self.student, subject=self.subject, semester=self.semester,
                                       theory_marks=26)
        GradeScaleRecord.objects.create(result=result, raw_score=26, scale=40, normalized_20=13)
        Result.objects.create(student=self.student, subject=self.subject, semester=Semester.objects.create(number=2),
                              theory_marks=0)
        sheet = self.sheet('desps_moyennes')
        self.assertEqual(tuple(cell.value for cell in sheet[1]), ACTU)
        self.assertEqual(sheet['M2'].value, 13)
        self.assertEqual(self.sheet('rapport_trim_1', trimestre='2')['E2'].value, 0)
        self.assertIsNone(self.sheet('rapport_trim_1', trimestre='3')['E2'].value)
        annual = self.sheet('moyennes_annuelles')
        self.assertEqual(list(annual.values)[1][3:7], (13, 0, None, None))
        self.assertEqual(self.sheet('rapport_trim_2', trimestre='annuel')['B2'].value, 'Année')

        Result.objects.create(student=self.student, subject=self.subject, semester=Semester.objects.create(number=3),
                              theory_marks=17)
        self.assertEqual(self.sheet('moyennes_annuelles')['G2'].value, 9.4)
        # Une seule règle par école : l'export ne la change plus.
        self.assertEqual(self.sheet('moyennes_annuelles', ponderation='111')['G2'].value, 9.4)

    def test_school_year_class_and_period(self):
        old = AcademicSession.objects.create(year=self.session.year - 1, created_by=self.user)
        self.admission_student.name = '=1+1'
        self.admission_student.save()
        for n, session in enumerate([old, self.session]):
            peer = Student.objects.create(admission_student=self.admission_student, registration_number=f'OTHER{n}',
                                          roll=f'R{n}', semester=self.semester, batch=self.batch, ac_session=session)
            StudentExtendedProfile.objects.update_or_create(student=peer, defaults={'classe_indice': 'B'})
            Student.objects.filter(pk=peer.pk).update(created=self.student.created - timedelta(days=1))
        StudentConductAbsence.objects.create(student=self.student, trimestre=1, absence_hours=5)
        self.assertEqual(self.sheet('abs_pointeuse')['H2'].value, 5)
        sheet = self.sheet('eleves_classe')
        self.assertEqual(sheet.max_row, 2)
        self.assertEqual(sheet['B2'].data_type, 's')
        self.assertEqual(self.sheet('eleves_periode').max_row, 2)
        self.assertEqual(self.sheet('classes_desps').max_row, 3)
        self.assertEqual(self.sheet('boursiers_niveau').max_row, 2)
        self.assertEqual(self.sheet('classes_desps', year=old.pk).max_row, 2)

    def test_invalid_filters_do_not_widen_selection(self):
        for params in [
            {'type': 'eleves_classe', 'classe': '999:B'}, {'type': 'classes_desps', 'niveau': 'CP1'},
            {'type': 'rapport_trim_1', 'trimestre': 4}, {'type': 'saisie_moyenne', 'matiere': 999},
            {'type': 'contacts_whatsapp', 'debut': '2026-09-01', 'fin': '2026-08-31'},
            {'type': 'eleves_classe', 'year': '999'}, {'type': 'inconnu'},
        ]:
            response = self.client.get(self.url, {**self.params, **params})
            self.assertTrue(response.context['error'])
            self.assertNotIn('Content-Disposition', response)
        self.department.institute = InstituteProfile.objects.create(name='Extérieur', school_code='OTHER')
        self.department.save()
        self.assertEqual(self.client.get(self.url).context['classes'], [])

    def test_specific_rights(self):
        UserMenuPermission.objects.create(user=self.user, institute=self.institute, menu_item='notes', granted=False)
        self.assertEqual(self.client.get(self.url, {**self.params, 'type': 'rapport_trim_1'}).status_code, 403)
        self.assertEqual(self.sheet('eleves_classe').max_row, 2)
        UserModulePermission.objects.create(user=self.user, allowed_modules=['exports_excel'], can_export=False)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
