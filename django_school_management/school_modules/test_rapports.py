"""Rapports de l'établissement, conseils de classe et états pour le CIO."""
import shutil
import subprocess
import tempfile
import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest import skipUnless
from xml.etree import ElementTree

from django.utils import timezone
from openpyxl import load_workbook

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester
from django_school_management.result.models import Result
from django_school_management.students.models import AdmissionStudent, Student

from .conseil_models import ClassCouncil, CouncilEvent, CouncilSettings
from .models import (
    DecoExamCandidate, GradeScaleRecord, StudentConductAbsence, StudentExtendedProfile, StudentTransferRequest, TeacherAssignment,
    UserModulePermission,
)
from .test_modules_ecole import SchoolCase, url


class ReportCase(SchoolCase):
    def setUp(self):
        super().setUp()
        for school in (self.institute, self.other):
            school.current_session = self.session
            school.save()
        self.semesters = {1: self.semester, 2: Semester.objects.create(number=2, created_by=self.user),
                          3: Semester.objects.create(number=3, created_by=self.user)}
        StudentExtendedProfile.objects.update_or_create(student=self.student, defaults=dict(statut_affecte='Affecté'))
        self.boy = self.pupil('Yao Koffi', 'M', '002', est_redoublant=True)
        self.third = self.pupil('Bamba Ali', 'M', '003')
        self.year = str(self.session.pk)
        self.key = f'{self.department.pk}:'

    def pupil(self, name, gender, roll, department=None, **profile):
        department = department or self.department
        person = AdmissionStudent.objects.create(
            name=name, fathers_name='P', mothers_name='M', email=f'{roll}@x.test', current_address='A', permanent_address='A',
            mobile_number='0700000003', guardian_mobile_number='0700000004', department_choice=department,
            choosen_department=department, gender=gender, admitted=True, paid=True, date_of_birth=date(2013, 12, 31))
        batch, _ = Batch.objects.get_or_create(year=self.session, department=department, defaults=dict(number=1))
        student = Student.objects.create(
            admission_student=person, roll=roll, registration_number='MAT' + roll, semester=self.semester,
            ac_session=self.session, batch=batch, guardian_mobile='0700000004', admitted_by=self.user)
        StudentExtendedProfile.objects.update_or_create(student=student, defaults=profile)
        return student

    def mark(self, student, value, term=1):
        result, _ = Result.objects.get_or_create(
            student=student, subject=self.subject, semester=self.semesters[term], defaults=dict(theory_marks=int(value)))
        GradeScaleRecord.objects.update_or_create(result=result, defaults=dict(raw_score=value, scale=20, normalized_20=value))

    def conduct(self, student, score, term=1, hours=0):
        StudentConductAbsence.objects.create(student=student, trimestre=term, conduct_score=score, absence_hours=hours)

    def report(self, **params):
        return self.client.get(url('rapports_officiels'), dict(params, year=self.year))

    def table(self, page, sheet):
        return next(t for t in page.context['report']['tables'] if t.sheet == sheet)


class ReportTests(ReportCase):
    def test_rentree_counts_real_pupils_only(self):
        self.third.is_dropped = True
        self.third.save()
        page = self.report(type='rentree')
        self.assertContains(page, 'à comparer au canevas de votre DRENA')
        self.assertNotContains(page, '6ème Z')
        levels = self.table(page, 'Effectifs par niveau')
        # Classes, garçons, filles, total, affectés, non affectés, redoublants.
        self.assertEqual(levels.rows, [['6ème', 1, 1, 1, 2, 1, 1, 1]])
        ages = self.table(page, 'Âges')
        self.assertEqual(ages.headers, ['Niveau', '12 ans', 'Âge non renseigné'])
        self.assertEqual(ages.rows, [['6ème', 1, 1]])
        self.assertIn('1 élève(s) sans date de naissance.', page.context['report']['notes'])
        self.assertEqual(self.table(page, 'Transferts et abandons').rows[2], ['Départs sans transfert enregistré', 1, 0, 1])

    def test_staff_is_counted_once(self):
        from django_school_management.payroll.models import StaffFile
        member = self.agent('prof', 'teacher')
        member.employee_or_student_id, member.sexe = self.teacher.employee_id, 'F'
        member.save()
        StaffFile.objects.create(institute=self.institute, user=member, matricule='P1', last_name='Prof', function='enseignant')
        StaffFile.objects.create(institute=self.institute, matricule='G1', last_name='Garde', function='securite', sex='M')
        StaffFile.objects.create(institute=self.other, matricule='G2', last_name='Autre', function='chauffeur', sex='M')
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        page = self.report(type='rentree')
        rows = {row[0]: row[1:] for row in self.table(page, 'Personnel').rows}
        self.assertEqual(rows['Professeur'], [0, 1, 0, 1])
        self.assertEqual(rows['Agent de sécurité'], [1, 0, 0, 1])
        self.assertNotIn('Chauffeur', rows)
        self.assertEqual(self.table(page, 'Enseignants').rows, [['Mathématiques', 1]])

    def test_term_results_thresholds_and_attendance(self):
        self.mark(self.student, Decimal('8.50'))
        self.mark(self.boy, Decimal('8.49'))
        self.conduct(self.boy, 12, hours=7)
        page = self.report(type='trimestre', trimestre=1)
        row = self.table(page, 'Résultats').rows[0]
        self.assertEqual(row, ['6ème A', 3, 2, 1, 0, 0, 1, 50, 1, 50, Decimal('8.50'), Decimal('8.50'), Decimal('8.49')])
        self.assertEqual(self.table(page, 'Assiduité').rows[0][:3], ['6ème A', 7, 1])
        self.assertEqual(self.report(type='trimestre', trimestre=9).status_code, 400)
        self.assertEqual(self.report(type='inconnu').status_code, 400)

    def test_annual_report_uses_official_weighting(self):
        for term, value in ((1, 5), (2, 10), (3, 15)):
            self.mark(self.student, value, term)
        DecoExamCandidate.objects.create(institute=self.institute, exam_type='BEPC', matricule='A', full_name='A',
                                         gender='F', ac_session=self.session)
        DecoExamCandidate.objects.create(institute=self.other, exam_type='BAC', matricule='B', full_name='B', ac_session=self.session)
        page = self.report(type='annee')
        self.assertEqual(self.table(page, 'Résultats annuels').rows[0][10], Decimal('11.00'))  # (5 + 20 + 30) / 5
        self.assertEqual([row[:4] for row in self.table(page, 'Examens').rows], [['BEPC', 0, 1, 1]])

    def test_transfers_of_this_school(self):
        self.boy.is_dropped = True
        self.boy.save()
        StudentTransferRequest.objects.create(student=self.boy, from_institute=self.institute, to_institute=self.other,
                                              new_student=self.foreign, status='approved', processed_at=timezone.now())
        rows = self.table(self.report(type='rentree'), 'Transferts et abandons').rows
        self.assertEqual([row[-1] for row in rows], [0, 1, 0])

    def test_excel_keeps_text_as_text(self):
        self.institute.name = '=1+1'
        self.institute.save()
        response = self.report(type='rentree', format='xlsx')
        book = load_workbook(BytesIO(response.content))
        self.assertEqual(book.sheetnames[0], 'Établissement')
        self.assertEqual((book['Établissement']['B4'].value, book['Établissement']['B4'].data_type), ('=1+1', 's'))
        self.assertEqual(book['Effectifs par classe']['D5'].value, 3)

    def test_word_file_is_valid_and_editable(self):
        self.institute.name = 'Collège <A&B> \x01'
        self.institute.save()
        response = self.report(type='annee', format='docx')
        self.assertIn('rapport-annee-2025-2026.docx', response['Content-Disposition'])
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            for name in archive.namelist():
                ElementTree.fromstring(archive.read(name))
            text = ''.join(ElementTree.fromstring(archive.read('word/document.xml')).itertext())
        for expected in ('Collège <A&B> ', 'Commentaires : à compléter', 'Effectifs par niveau', 'canevas de votre DRENA'):
            self.assertIn(expected, text)

    @skipUnless(shutil.which('soffice'), 'LibreOffice absent')
    def test_word_file_opens_in_libreoffice(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder, 'rapport.docx')
            source.write_bytes(self.report(type='rentree', format='docx').content)
            subprocess.run(['soffice', f'-env:UserInstallation=file://{folder}/profil', '--headless', '--convert-to', 'pdf',
                            '--outdir', folder, str(source)], check=True, capture_output=True, timeout=120)
            self.assertTrue(Path(folder, 'rapport.pdf').read_bytes().startswith(b'%PDF'))

    def test_access(self):
        self.client.force_login(self.agent('bureau', 'academic_officer', can_export=False, allowed_modules=['notes', 'exports_excel']))
        self.assertEqual(self.report(type='rentree').status_code, 200)
        self.assertEqual(self.report(type='rentree', format='xlsx').status_code, 403)
        for role in ('teacher', 'educateur', 'secretaire', 'comptable'):
            self.client.force_login(self.agent('r' + role, role))
            for name in ('rapports_officiels', 'conseils_classe', 'conseil_classe', 'rapports_cio'):
                self.assertEqual(self.client.get(url(name)).status_code, 403, (role, name))


class CouncilTests(ReportCase):
    def setUp(self):
        super().setUp()
        self.mark(self.student, 15)
        self.mark(self.boy, 16)
        self.conduct(self.student, 14)
        self.conduct(self.boy, 10)
        self.page = url('conseil_classe') + f'?classe={self.key}&trimestre=1&year={self.year}'
        self.minutes = dict(action='sign', held_on='2025-12-10', president='Mme Koffi', secretary='M. Diallo',
                            present='Mme Koffi, proviseure', observations='Classe calme', decisions='Soutien en mathématiques')

    def limits(self, **values):
        return self.client.post(url('conseils_classe'), values)

    def test_preparation(self):
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        self.mark(self.boy, 6)
        page = self.client.get(self.page)
        self.assertEqual([p['name'] for p in page.context['struggling']], ['Yao Koffi'])
        self.assertEqual([(m['subject'], m['names']) for m in page.context['missing']], [('Mathématiques', ['Bamba Ali'])])
        self.assertEqual(page.context['no_conduct'], ['Bamba Ali'])
        self.assertIn('Kouassi Jean, Mathématiques', page.context['form'].initial['present'])
        self.assertContains(page, 'Votre école n’a fixé aucun seuil')

    def test_distinctions_follow_school_limits_and_conduct(self):
        self.limits(tableau_honneur='12', felicitations='14')
        proposed = {p['name']: (p['proposed'], p['blocked']) for p in self.client.get(self.page).context['pupils']}
        self.assertEqual(proposed['Koné Awa'], ('felicitations', ''))
        self.assertEqual(proposed['Yao Koffi'][0], '')
        self.assertIn('n°0333', proposed['Yao Koffi'][1])
        for student in (self.boy, self.third):
            page = self.client.post(self.page, {**self.minutes, 'action': 'save', f'd_{student.pk}': 'tableau_honneur'})
            self.assertEqual(page.status_code, 400)
        self.assertFalse(ClassCouncil.objects.exists())
        self.assertEqual(self.limits(tableau_honneur='21').status_code, 200)
        self.assertEqual(CouncilSettings.objects.get().tableau_honneur, 12)
        self.limits(felicitations='16')
        page = self.client.post(self.page, {**self.minutes, f'd_{self.student.pk}': 'felicitations'})
        self.assertContains(page, 'moyenne inférieure au seuil', status_code=400)

    def test_signature_freezes_and_reopening_is_traced(self):
        incomplete = self.client.post(self.page, dict(self.minutes, present=''))
        self.assertContains(incomplete, 'Personnes présentes', status_code=400)
        self.assertEqual(self.client.post(self.page, dict(self.minutes, held_on='2999-01-01')).status_code, 400)
        self.client.post(self.page, {**self.minutes, f'd_{self.student.pk}': 'encouragements', f'o_{self.boy.pk}': 'À suivre'})
        council = ClassCouncil.objects.get()
        self.assertEqual(council.signed_by, self.user)
        minutes = url('conseil_pv', council.pk)
        self.mark(self.student, 2)
        page = self.client.get(minutes)
        self.assertContains(page, '15,00')
        self.assertContains(page, 'Clos dans l’application par <strong>Admin QA')
        self.assertEqual(page.context['pv']['pupils'][0]['remark'], 'À suivre')
        # Verrouillé : une nouvelle saisie est refusée.
        self.client.post(self.page, dict(self.minutes, observations='Changé'))
        council.refresh_from_db()
        self.assertEqual(council.observations, 'Classe calme')
        self.client.post(minutes, {'reason': ''})
        council.refresh_from_db()
        self.assertTrue(council.signed_at)
        self.client.post(minutes, {'reason': 'Note corrigée'})
        council.refresh_from_db()
        self.assertIsNone(council.signed_at)
        self.assertEqual(list(council.events.values_list('action', 'author', 'reason')),
                         [('signed', 'Admin QA', ''), ('reopened', 'Admin QA', 'Note corrigée')])
        self.assertContains(self.client.get(minutes), 'BROUILLON NON SIGNÉ')
        old = self.client.get(minutes, {'version': council.events.first().pk})
        self.assertContains(old, 'VERSION REMPLACÉE')
        self.assertContains(old, '15,00')

    def test_signed_minutes_survive_a_change_of_year(self):
        self.client.post(self.page, self.minutes)
        council = ClassCouncil.objects.get()
        following = AcademicSession.objects.create(year=2026, created_by=self.user)
        Student.objects.filter(pk__in=[self.student.pk, self.boy.pk, self.third.pk]).update(ac_session=following)
        self.institute.current_session = following
        self.institute.save()
        self.assertContains(self.client.get(url('conseils_classe'), {'year': self.year}), 'Lire le PV')
        self.assertContains(self.client.get(url('conseil_pv', council.pk)), 'Koné Awa')
        self.client.post(url('conseil_pv', council.pk), {'reason': 'x'})
        council.refresh_from_db()
        self.assertTrue(council.signed_at)

    def test_rights_and_other_school(self):
        self.client.force_login(self.agent('censeur', 'academic_officer'))
        self.assertEqual(self.client.get(self.page).status_code, 200)
        self.assertEqual(self.client.post(self.page, self.minutes).status_code, 403)
        self.assertEqual(self.limits(tableau_honneur='12').status_code, 403)
        self.client.post(self.page, dict(self.minutes, action='save'))
        council = ClassCouncil.objects.get()
        self.assertIsNone(council.signed_at)
        self.client.force_login(self.agent('lecture', 'director', can_edit=False, allowed_modules=['notes']))
        self.assertEqual(self.client.post(self.page, self.minutes).status_code, 403)
        self.client.force_login(self.agent('voisin', 'admin', self.other))
        self.assertEqual(self.client.get(self.page).status_code, 404)
        self.assertEqual(self.client.post(self.page, self.minutes).status_code, 404)
        self.assertEqual(self.client.get(url('conseil_pv', council.pk)).status_code, 404)
        self.assertEqual(self.client.post(url('conseil_pv', council.pk), {'reason': 'x'}).status_code, 404)
        self.assertNotContains(self.client.get(url('conseils_classe')), '6ème A')
        self.assertFalse(CouncilEvent.objects.exists())

    def test_honour_roll_uses_school_rule_then_signed_minutes(self):
        document = url('print_document', 'tableau_honneur')
        params = dict(classe=self.key, trimestre=1, year=self.year)
        self.assertEqual(self.client.get(document, params).status_code, 400)
        self.limits(tableau_honneur='12')
        names = lambda page: [c['student'].pk for c in page.context['student_cards']]  # noqa: E731
        self.assertEqual(names(self.client.get(document, params)), [self.student.pk])
        self.client.post(self.page, self.minutes)  # le conseil n'accorde rien
        self.assertEqual(self.client.get(document, params).status_code, 400)

    def test_third_term_shows_the_year(self):
        for term, value in ((2, 10), (3, 10)):
            self.mark(self.student, value, term)
        page = self.client.get(self.page.replace('trimestre=1', 'trimestre=3'))
        awa = next(p for p in page.context['pupils'] if p['name'] == 'Koné Awa')
        self.assertEqual((awa['annual'], awa['previous']), (11, 10))
        self.assertContains(page, 'Décision annuelle')


class OrientationTests(ReportCase):
    def test_level_file_and_class_links(self):
        third = Department.objects.create(name='3ème A', short_name='3A', code=301, institute=self.institute, created_by=self.user)
        pupil = self.pupil('Zadi Paul', 'M', '010', third, lv2='Espagnol')
        for term, value in ((1, 10), (2, 12), (3, 14)):
            self.mark(pupil, value, term)
        page = self.client.get(url('rapports_cio'), {'year': self.year})
        self.assertEqual([row['group'].name for row in page.context['rows']], ['3ème A'])
        self.assertContains(page, 'type=cio_fin_annee')
        for kind in ('cio&trimestre=1', 'cio_fin_annee'):
            export = self.client.get(f'{url("excel_students")}?type={kind}&year={self.year}&classe={third.pk}:')
            self.assertIn('spreadsheetml', export['Content-Type'])
        book = load_workbook(BytesIO(self.client.get(url('rapports_cio'), {'year': self.year, 'format': 'xlsx'}).content))
        self.assertEqual(book.sheetnames, ['Trimestre 1', 'Trimestre 2', 'Trimestre 3', 'Année'])
        rows = list(book['Année'].values)
        record = dict(zip(rows[3], rows[4]))
        self.assertEqual((record['NOM_PRENOMS'], record['Mathématiques'], record['MOYENNE'], record['LV2']),
                         ('Zadi Paul', 12.4, 12.4, 'Espagnol'))
        self.assertEqual(self.client.get(url('rapports_cio'), {'format': 'xlsx', 'niveau': 'CM2'}).status_code, 400)

    def test_nothing_to_send(self):
        UserModulePermission.objects.create(user=self.user, can_export=False, allowed_modules=['notes', 'exports_excel'])
        self.assertContains(self.client.get(url('rapports_cio')), 'Aucun élève de CM2')
        self.assertEqual(self.client.get(url('rapports_cio'), {'format': 'xlsx'}).status_code, 403)
