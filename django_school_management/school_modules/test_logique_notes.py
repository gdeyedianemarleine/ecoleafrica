"""Règles communes aux saisies de notes, bulletins, contrôles DESPS et fiches d'examens."""
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from bs4 import BeautifulSoup
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from openpyxl import Workbook, load_workbook

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester, Subject
from django_school_management.result.models import Result
from django_school_management.students.models import AdmissionStudent, Student

from .models import (
    DecoExamCandidate, DespsCrossCheckRun, ExamCenter, GradeDeadline, GradeScaleRecord, SchoolModuleSettings,
    StudentConductAbsence, SubjectCoefficient, TeacherAssignment, TeacherGradeDeadline,
)
from .test_modules_ecole import SchoolCase, url


def csv_file(text, name='fichier.csv'):
    return SimpleUploadedFile(name, text.encode())


class NotesCase(SchoolCase):
    def setUp(self):
        super().setUp()
        self.french = Subject.objects.create(name='Français', subject_code=102, theory_marks=20, practical_marks=0,
                                             created_by=self.user)
        self.grade = dict(action='save_single', student=self.student.pk, semester=self.semester.pk,
                          subject=self.subject.pk, raw_score='12', scale='20')

    def pupil(self, name, department=None, session=None, number='X1'):
        department = department or self.department
        session = session or self.session
        person = AdmissionStudent.objects.create(
            name=name, fathers_name='P', mothers_name='M', email=f'{number}@y.test', current_address='A',
            permanent_address='A', mobile_number='0700000019', guardian_mobile_number='0700000018',
            department_choice=department, choosen_department=department, gender='M', admitted=True, paid=True)
        return Student.objects.create(
            admission_student=person, roll=number, registration_number=number, semester=self.semester,
            ac_session=session, batch=Batch.objects.get_or_create(year=session, number=1, department=department)[0],
            guardian_mobile='0700000018', admitted_by=self.user)

    def last_year(self):
        return AcademicSession.objects.create(year=self.session.year - 1, created_by=self.user)

    def mark(self, student, value, subject=None, semester=None):
        return Result.objects.create(student=student, semester=semester or self.semester,
                                     subject=subject or self.subject, theory_marks=value)

    def teach(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        self.client.force_login(self.other_user)

    def tabs(self, name, **params):
        page = BeautifulSoup(self.client.get(url(name), params).content, 'html.parser')
        bar = page.select_one('[role=tablist]')
        found = bar.select('[role=tab]')
        for tab in found:
            panel = page.find(id=tab['aria-controls'])
            self.assertEqual(panel['role'], 'tabpanel')
            self.assertEqual(panel['aria-labelledby'], tab['id'])
            self.assertEqual('is-active' in panel['class'], tab['aria-selected'] == 'true')
        self.assertEqual(len(page.select('[role=tabpanel]')), len(found))
        active = [tab['aria-controls'] for tab in found if tab['aria-selected'] == 'true']
        self.assertEqual(len(active), 1)
        return [tab['aria-controls'] for tab in found], active[0]


class TabTests(NotesCase):
    ALL = ['tab-' + key for key in (
        'evaluations', 'bulk', 'single', 'import', 'ungraded', 'lock', 'results', 'annual', 'deleted')]

    def test_workflow_order_and_deep_links(self):
        self.assertEqual(self.tabs('notes_hub'), (self.ALL, 'tab-evaluations'))
        for tab in self.ALL:
            self.assertEqual(self.tabs('notes_hub', tab=tab[4:])[1], tab)
        self.assertEqual(self.tabs('notes_hub', department=self.department.pk)[1], 'tab-bulk')
        self.assertEqual(self.tabs('notes_hub', tab='inconnu')[1], 'tab-evaluations')

    def test_tabs_follow_mode_and_rights(self):
        settings = SchoolModuleSettings.objects.create(institute=self.institute, saisie_mode='notes')
        direct = {'tab-bulk', 'tab-single', 'tab-import'}
        shown, active = self.tabs('notes_hub', tab='bulk')
        self.assertFalse(direct & set(shown))
        self.assertEqual(active, 'tab-evaluations')
        settings.saisie_mode = 'moyennes'
        settings.save()
        self.assertEqual(self.tabs('notes_hub')[1], 'tab-bulk')
        settings.delete()
        self.client.force_login(self.agent(role='directeur_etudes', allowed_modules=['notes'], can_edit=False))
        shown, active = self.tabs('notes_hub')
        self.assertFalse((direct | {'tab-deleted'}) & set(shown))
        self.assertEqual(active, 'tab-results')
        self.assertEqual(self.tabs('conduite_absences', tab='bulk'), (['ca-tab-history'], 'ca-tab-history'))

    def test_tab_and_choices_kept_after_post(self):
        reply = self.client.post(url('notes_hub') + f'?tab=bulk&department={self.department.pk}', {
            'action': 'save_class_bulk', 'semester': self.semester.pk, 'subject': self.subject.pk, 'scale': '40',
            f'mark_{self.student.pk}': '30'}, follow=True)
        self.assertEqual(reply.context['active_tab'], 'bulk')
        self.assertEqual(reply.context['selected_dept'], str(self.department.pk))
        self.assertEqual(reply.context['choix'], dict(
            semester=str(self.semester.pk), subject=str(self.subject.pk), scale='40'))
        reply = self.client.post(url('notes_hub'), dict(action='toggle_lock_trimestre', trimestre=1), follow=True)
        self.assertEqual(reply.context['active_tab'], 'lock')

    def test_conduct_tabs(self):
        self.assertEqual(self.tabs('conduite_absences'),
                         (['ca-tab-bulk', 'ca-tab-single', 'ca-tab-history'], 'ca-tab-bulk'))
        month = timezone.localdate().strftime('%Y-%m')
        reply = self.client.post(url('conduite_absences') + f'?classe={self.batch.pk}', dict(
            action='single', student=self.student.pk, trimestre=1, month_label=month, absence_hours=1), follow=True)
        self.assertEqual(reply.context['active_tab'], 'single')
        self.assertEqual(reply.request['QUERY_STRING'], f'classe={self.batch.pk}&tab=single')


class EntryRuleTests(NotesCase):
    def deadline(self, **values):
        return GradeDeadline.objects.create(institute=self.institute, trimestre=1, **values)

    def test_school_deadline_closes_every_teacher_entry(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        term = self.deadline(entry_deadline=yesterday)
        self.teach()
        self.client.post(url('notes_hub'), self.grade)
        self.client.post(url('notes_hub'), {**self.grade, 'action': 'save_class_bulk', 'student': '',
                                            f'mark_{self.student.pk}': '12'})
        self.client.post(url('notes_hub'), {**self.grade, 'action': 'import_grades_csv', 'student': '',
                                            'csv_file': csv_file('matricule;moyenne\nMAT001;12\n')})
        sheet = self.client.get(url('notes_hub'), dict(
            department=self.department.pk, semester=self.semester.pk, subject=self.subject.pk)).context['sheet']
        self.assertTrue(sheet['locked'])
        self.assertFalse(Result.objects.exists())
        # Une échéance personnelle vaut dérogation.
        personal = TeacherGradeDeadline.objects.create(
            teacher=self.teacher, trimestre=1, deadline_date=timezone.localdate() + timedelta(days=2))
        self.client.post(url('notes_hub'), self.grade)
        self.assertEqual(Result.objects.count(), 1)
        personal.delete()
        term.entry_deadline = timezone.localdate()
        term.save()
        self.client.post(url('notes_hub'), dict(self.grade, raw_score='15'))
        self.assertEqual(Result.objects.get().total_marks, 15)

    def test_direction_keeps_hand_and_shared_date_is_informative(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        term = self.deadline(entry_deadline=yesterday)
        self.client.post(url('notes_hub'), self.grade)
        self.assertEqual(Result.objects.count(), 1)
        self.assertContains(self.client.get(url('grade_deadlines')), 'Date dépassée')
        term.delete()
        GradeDeadline.objects.update_or_create(institute=None, trimestre=1, defaults=dict(entry_deadline=yesterday))
        self.teach()
        self.client.post(url('notes_hub'), dict(self.grade, raw_score='16'))
        self.assertEqual(Result.objects.get().total_marks, 16)

    def test_unlock_warns_when_date_is_past(self):
        self.deadline(entry_deadline=timezone.localdate() - timedelta(days=1), is_locked=True)
        reply = self.client.post(url('notes_hub'), dict(action='toggle_lock_trimestre', trimestre=1), follow=True)
        self.assertContains(reply, 'est passée')

    def test_lock_covers_conduct(self):
        self.deadline(is_locked=True)
        data = dict(action='single', student=self.student.pk, trimestre=1, absence_hours=2, conduct_score=5,
                    month_label=timezone.localdate().strftime('%Y-%m'))
        self.assertContains(self.client.post(url('conduite_absences'), data), 'verrouillée')
        self.client.post(url('conduite_absences'), {**data, 'action': 'bulk_class', f'abs_{self.student.pk}': '2'})
        self.assertFalse(StudentConductAbsence.objects.exists())
        self.client.post(url('conduite_absences'), dict(data, trimestre=2))
        self.assertEqual(StudentConductAbsence.objects.get().trimestre, 2)

    def test_import_without_usable_line_is_an_error(self):
        for upload in ({}, {'csv_file': csv_file('matricule;moyenne\nEXT099;12\n')}):
            reply = self.client.post(url('notes_hub'), {
                'action': 'import_grades_csv', 'semester': self.semester.pk, 'subject': self.subject.pk, **upload},
                follow=True)
            self.assertEqual([m.level_tag for m in reply.context['messages']], ['alert-danger'])
            self.assertContains(reply, 'fa-times-circle')

    def test_empty_result_is_not_graded(self):
        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject)
        params = dict(tab='ungraded', nc_semester=self.semester.pk, nc_subject=self.subject.pk)
        self.assertIn(self.student, self.client.get(url('notes_hub'), params).context['ungraded_students'])

    def test_evaluations_read_only_when_school_enters_averages(self):
        SchoolModuleSettings.objects.create(institute=self.institute, saisie_mode='moyennes')
        page = self.client.get(url('notes_hub'), dict(
            tab='evaluations', department=self.department.pk, semester=self.semester.pk, subject=self.subject.pk,
            date='2025-10-05', scale=20))
        self.assertContains(page, 'Consultation seule')
        self.assertNotContains(page, 'Enregistrer les notes')


class AverageTests(NotesCase):
    def test_conduct_counts_the_same_everywhere(self):
        SchoolModuleSettings.objects.create(institute=self.institute, include_conduite_in_average=True)
        SubjectCoefficient.objects.create(department=self.department, subject=self.subject, coefficient=3)
        self.mark(self.student, 10)
        StudentConductAbsence.objects.create(student=self.student, trimestre=1, conduct_score=18, month_label='2025-10')
        card = self.client.get(url('print_document', 'bulletin'), {'student': self.student.pk}).context['student_cards'][0]
        self.assertEqual(card['average'], 12)
        self.assertEqual(self.client.get(url('notes_hub')).context['annual_rows'][0]['t1'], 12)
        self.assertEqual(self.client.get(url('remontee_desps')).context['ready_rows'][0]['average'], 12)
        self.client.post(url('controle_desps'), {
            'check_type': 'moyennes', 'external_file': csv_file('matricule;nom;moyenne\nMAT001;KONE;12\n')})
        self.assertEqual(DespsCrossCheckRun.objects.get().matched_count, 1)

    def test_previous_year_conduct_excluded(self):
        SchoolModuleSettings.objects.create(institute=self.institute, include_conduite_in_average=True)
        self.mark(self.student, 10)
        StudentConductAbsence.objects.create(student=self.student, trimestre=1, conduct_score=2, absence_hours=30,
                                             month_label='2024-10')
        card = self.client.get(url('print_document', 'bulletin'), {'student': self.student.pk}).context['student_cards'][0]
        self.assertEqual((card['average'], card['absence_hours'], card['conduct_score']), (10, None, None))
        self.assertEqual(self.client.get(url('notes_hub')).context['annual_rows'][0]['t1'], 10)

    def test_control_uses_weights_and_ignores_empty_marks(self):
        SubjectCoefficient.objects.create(department=self.department, subject=self.subject, coefficient=3)
        self.mark(self.student, 16)
        self.mark(self.student, 8, self.french)
        Result.objects.create(student=self.student, subject=self.subject, semester=Semester.objects.create(number=2))
        self.client.post(url('controle_desps'), {
            'check_type': 'moyennes', 'external_file': csv_file('matricule;nom;moyenne\nMAT001;KONE;14\n')})
        run = DespsCrossCheckRun.objects.get()
        self.assertEqual((run.matched_count, run.discrepancies), (1, []))

    def test_transfer_rounds_like_report_card(self):
        # (10,01 + 10,00) / 2 = 10,005 : arrondi à 10,01 au bulletin.
        for subject, score in ((self.subject, '10.01'), (self.french, '10.00')):
            GradeScaleRecord.objects.create(result=self.mark(self.student, 10, subject), raw_score=score, scale=20)
        card = self.client.get(url('print_document', 'bulletin'), {'student': self.student.pk}).context['student_cards'][0]
        self.assertEqual(card['average'], Decimal('10.01'))
        self.assertEqual(self.client.get(url('remontee_desps')).context['ready_rows'][0]['average'], 10.01)

    def test_former_pupils_left_out_of_desps_files(self):
        gone = self.pupil('Ancien Élève', session=self.last_year(), number='OLD1')
        self.mark(gone, 11)
        self.mark(self.student, 12)
        rows = self.client.get(url('remontee_desps')).context
        self.assertEqual([r['matricule'] for r in rows['ready_rows'] + rows['blocked_rows']], ['MAT001'])
        self.client.post(url('controle_desps'), {'external_file': csv_file('matricule;nom\nMAT001;KONÉ AWA\n')})
        self.assertEqual(DespsCrossCheckRun.objects.get().missing_in_external, [])
        reply = self.client.post(url('desps'), dict(action='export', profile='standard', code='012345'))
        sheet = load_workbook(BytesIO(reply.content)).active
        self.assertEqual([row[1].value for row in sheet.iter_rows(min_row=2)], ['MAT001'])
        book = Workbook()
        book.active.append(['num', 'idmatiere', 'idevaluation', 'idtrimestre', 'niveau', 'classe', 'idee', 'nom',
                            'prenoms', 'datenaiss', 'moyenne', 'matricule'])
        book.active.append([1] + [None] * 10 + ['OLD1'])
        stream = BytesIO()
        book.save(stream)
        reply = self.client.post(url('export_grades'), dict(
            semester=self.semester.pk, subject=self.subject.pk,
            source=SimpleUploadedFile('moy.xlsx', stream.getvalue())))
        self.assertContains(reply, 'inconnu')


class ExamTests(NotesCase):
    def department_named(self, name, code):
        return Department.objects.create(name=name, short_name=name[:5], code=code, institute=self.institute,
                                         created_by=self.user)

    def sync(self, exam, **data):
        self.client.post(url('fiches_examens'), dict(action='sync_from_enrolled', exam_type=exam, **data))
        return DecoExamCandidate.objects.filter(exam_type=exam)

    def test_only_exam_classes_are_registered(self):
        self.pupil('Sixième Trois', self.department_named('6ème 3', 701), number='S63')
        self.pupil('Troisième Un', self.department_named('3ème 1', 702), number='T31')
        self.pupil('Terminale Un', self.department_named('Tle D 1', 703), number='TD1')
        self.pupil('Terminale Deux', self.department_named('Tle C 2', 704), number='TC2')
        self.assertEqual(list(self.sync('BEPC').values_list('matricule', flat=True)), ['T31'])
        self.assertEqual(dict(self.sync('BAC').values_list('matricule', 'serie_exam')), {'TD1': 'D', 'TC2': 'C'})

    def test_sync_keeps_official_data(self):
        self.pupil('Troisième Un', self.department_named('3ème 1', 702), number='T31')
        self.pupil('Aka Neuf', self.department_named('3ème 2', 705), number='T32')
        center = ExamCenter.objects.create(institute=self.institute, name='CENTRE')
        self.client.post(url('fiches_examens'), dict(
            action='import_deco_file', exam_type='BEPC', center=center.pk,
            deco_file=csv_file('matricule;nom;numero_table\nT31;TROISIEME UN;BEP-0001\n')))
        rows = {c.matricule: c for c in self.sync('BEPC')}
        self.assertEqual((rows['T31'].table_number, rows['T31'].center), ('BEP-0001', center))
        self.assertEqual(rows['T32'].table_number, 'BEP-0002')

    def test_import_does_not_mix_columns(self):
        self.client.post(url('fiches_examens'), dict(
            action='import_deco_file', exam_type='BEPC',
            deco_file=csv_file('matricule;nom;prenoms;classe\nT31;KONE;AWA;3ème 1\n')))
        saved = DecoExamCandidate.objects.get()
        self.assertEqual((saved.full_name, saved.table_number, saved.birth_date), ('KONE AWA', 'BEP-0001', ''))

    def test_previous_session_not_printed(self):
        for number, session in (('OLD', self.last_year()), ('NEW', self.session)):
            DecoExamCandidate.objects.create(institute=self.institute, matricule=number, full_name='CANDIDAT ' + number,
                                             exam_type='BEPC', ac_session=session)
        for page in (url('print_examen_doc', 'bordereau', 'BEPC'), url('fiches_examens')):
            reply = self.client.get(page)
            self.assertContains(reply, 'CANDIDAT NEW')
            self.assertNotContains(reply, 'CANDIDAT OLD')
        self.assertContains(self.client.get(url('fiches_examens'), {'annee': 'toutes'}), 'CANDIDAT OLD')

    def test_malformed_values_are_refused(self):
        page = url('fiches_examens')
        candidate = dict(action='add_candidate', matricule='M1', full_name='NOM')
        for data in (dict(candidate, center='abc'), dict(action='delete_center', center_id='x'),
                     dict(action='delete_candidate', candidate_id=''), dict(candidate, exam_type='CEPE'),
                     dict(candidate, serie_exam='ZZ'), dict(action='sync_from_enrolled', exam_type='CEPE')):
            self.assertEqual(self.client.post(page, data).status_code, 404, data)
        self.client.post(page, dict(candidate, matricule='9' * 41))
        self.assertFalse(DecoExamCandidate.objects.exists())
        self.assertEqual(self.client.get(url('print_examen_doc', 'bordereau', 'BEPC'), {'center': 'x'}).status_code, 404)
        control = url('controle_desps')
        for params in ({'run': 'x'}, {'export_run': 'x'}):
            self.assertEqual(self.client.get(control, params).status_code, 404)
        sample = 'matricule;nom;moyenne\nMAT001;KONE;nan\n'
        for data in (dict(department='x'), dict(department=self.foreign_department.pk), dict(check_type='z')):
            reply = self.client.post(control, dict(data, external_file=csv_file(sample)))
            self.assertEqual(reply.status_code, 404)
        self.client.post(control, dict(external_file=SimpleUploadedFile('x.xlsx', b'PK\x03\x04\x00')))
        self.assertFalse(DespsCrossCheckRun.objects.exists())
        self.client.post(control, dict(external_file=csv_file(sample)))
        self.assertIsNone(DespsCrossCheckRun.objects.get().discrepancies[0]['external_avg'])
