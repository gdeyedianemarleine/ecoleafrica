"""Modèles, exports et imports École Média, et remplissage du fichier de moyennes d'AGFNE."""
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from django_school_management.academics.models import Department, Subject
from django_school_management.payroll.models import StaffFile
from django_school_management.result.models import Result
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher

from .fichiers_echange import OFFICERS, PUPILS, TEACHERS, read_table
from .fichiers_import import level_of
from .models import (
    ClassCapacity, EvaluationMark, ExchangeSettings, GradeDeadline, GradeScaleRecord, SchoolConfiguration,
    SchoolModuleSettings, SchoolPolicy, StudentConductAbsence,
)
from .services import csv_response, export_tabular_response
from .test_modules_ecole import SchoolCase, url


def pupil(matricule='0012345', surname='Bamba', given='Ali', sex='M', level='6EME', series='', code='', **more):
    cells = dict(born=('5', '3', '2014'), place='Bouaké', contact='0707070707', father='Bamba Issa', mother='Koffi Aya')
    cells.update(more)
    return [matricule, surname, given, sex, level, series, code, '', '', *cells['born'], cells['place'],
            cells['contact'], cells['father'], cells['mother']]


def as_csv(headers, *rows, mark=';', encoding='utf-8-sig'):
    return SimpleUploadedFile('liste.csv', '\n'.join(mark.join(map(str, r)) for r in (headers, *rows)).encode(encoding))


def as_xlsx(*rows, name='liste.xlsx'):
    book = Workbook()
    for row in rows:
        book.active.append(list(row))
    out = BytesIO()
    book.save(out)
    return SimpleUploadedFile(name, out.getvalue())


class ExchangeCase(SchoolCase):
    page = 'fichiers_echange'

    def preview(self, kind, upload, **data):
        self.upload = upload
        return self.client.post(url(self.page), dict(data, onglet=kind, action='preview', file=upload))

    def confirm(self, reply, kind, **data):
        self.upload.seek(0)
        return self.client.post(url(self.page), dict(
            data, onglet=kind, action='confirm', ticket=reply.context['ticket'], count=reply.context['good'],
            file=self.upload), follow=True)

    def errors(self, reply, line=0):
        return ' '.join(reply.context['rows'][line].errors)

    def sheet(self, **params):
        reply = self.client.get(url(self.page), dict(params, format='xlsx'))
        self.assertEqual(reply.status_code, 200)
        return load_workbook(BytesIO(reply.content)).worksheets[0]


class ReadingTests(ExchangeCase):
    def test_separators_encodings_and_zeros(self):
        for mark in ';,\t':
            for encoding in ('utf-8', 'utf-8-sig', 'cp1252', 'utf-16'):
                table = read_table(as_csv(('Matricule', 'Prénom'), ('007', 'Zoé'), mark=mark, encoding=encoding))
                self.assertEqual(table, [(1, ['Matricule', 'Prénom']), (2, ['007', 'Zoé'])], (mark, encoding))
        self.assertEqual(read_table(as_xlsx(['007', date(2014, 3, 5)]))[0][1], ['007', '05/03/2014'])

    def test_unsafe_files_are_refused(self):
        for upload in (as_xlsx(['=1+1']), SimpleUploadedFile('x.xlsx', b'nope'), SimpleUploadedFile('x.pdf', b'a'),
                       SimpleUploadedFile('x.csv', b'PK\x03\x04'), SimpleUploadedFile('x.csv', b'a' * (2 * 1024**2 + 1)),
                       as_csv(PUPILS, *([pupil()] * 520))):
            reply = self.preview('eleves', upload)
            self.assertTrue(reply.context['problems'], upload.name)
            self.assertNotIn('ticket', reply.context)

    def test_levels(self):
        offered = ['6ème', '2nde A', '2nde C', '1ère A', '1ère D', 'Tle D', 'CM2']
        for text, series, expected in [
            ('6EME', '', '6ème'), ('6e', '', '6ème'), ('Sixième', '', '6ème'), ('6ème 3', '', '6ème'), ('2NDE', 'C', '2nde C'),
            ('Seconde A', '', '2nde A'), ('1ere', 'A1', '1ère A'), ('1re D 2', '', '1ère D'), ('TLE', '', 'Tle D'),
            ('Terminale', 'D', 'Tle D'), ('cm2', '', 'CM2')]:
            self.assertEqual(level_of(text, series, offered), expected, text)
        for text, series in [('5eme', ''), ('2nde', ''), ('2nde', 'AB'), ('Tle', 'C'), ('', ''), ('Licence', '')]:
            with self.assertRaises(Exception, msg=text):
                level_of(text, series, offered)


class PupilTests(ExchangeCase):
    def test_empty_models_follow_the_guide(self):
        self.assertEqual((len(PUPILS), len(TEACHERS), len(OFFICERS)), (16, 11, 11))
        for kind, columns in (('eleves', PUPILS), ('enseignants', TEACHERS), ('administratifs', OFFICERS)):
            sheet = self.sheet(onglet=kind, fichier='modele')
            self.assertEqual([c.value for c in sheet[1]], list(columns))
            self.assertEqual(sheet.max_row, 1)
            self.assertTrue(sheet['A1'].font.bold)
            self.assertEqual(sheet.freeze_panes, 'A2')
            self.assertEqual(sheet.column_dimensions['A'].number_format, '@')
            text = self.client.get(url(self.page), dict(onglet=kind, fichier='modele', format='csv')).content.decode('utf-8')
            self.assertEqual(text, '\ufeff' + ';'.join(columns) + '\r\n')

    def test_nothing_is_written_before_confirmation(self):
        departments = Department.objects.count()
        reply = self.preview('eleves', as_csv(PUPILS, pupil()))
        self.assertEqual(reply.context['good'], 1)
        self.assertEqual((Student.objects.count(), Department.objects.count()), (2, departments))
        choices = reply.context['choices'][0]
        self.assertEqual(choices['choices'][0], ('later', '6ème · à répartir plus tard'))
        # La classe et le statut restent à choisir : sans eux, rien n'est inscrit.
        self.assertContains(self.confirm(reply, 'eleves', statut='Affecté'), 'Choisissez la classe')
        self.assertContains(self.confirm(reply, 'eleves', classe_0='B'), 'Choisissez le statut')
        self.assertEqual((Student.objects.count(), Department.objects.count()), (2, departments))
        self.assertContains(self.confirm(reply, 'eleves', classe_0='B', statut='Affecté'), '1 élève(s) inscrit(s)')
        student = Student.objects.get(registration_number='0012345')
        self.assertEqual(student.admission_student.choosen_department.name, '6ème B')
        self.assertEqual(student.admission_student.choosen_department.institute, self.institute)
        profile = student.extended_profile
        self.assertEqual((profile.niveau_label, profile.classe_indice, profile.statut_affecte, profile.nationalite),
                         ('6ème', 'B', 'Affecté', ''))
        self.assertEqual((student.guardian_mobile, student.admission_student.date_of_birth), ('0707070707', date(2014, 3, 5)))

    def test_precise_errors(self):
        SchoolPolicy.objects.update_or_create(institute=self.institute, defaults=dict(official_code='000190'))
        reply = self.preview('eleves', as_csv(
            PUPILS, pupil(), pupil(given='Autre'), pupil('MAT001', 'Koné', 'Awa'), pupil('EXT099', 'Étranger', 'Élève'),
            pupil('A1', contact='707070707'), pupil('A2', 'Un', born=('31', '2', '2014')), pupil('A3', 'Deux', sex='X'),
            pupil('A4', 'Trois', code='999'), pupil('A5', 'Quatre', level='2nde'), pupil('=A6', 'Cinq'), pupil('A7', '')))
        for line, words in enumerate(['répété', 'répété', 'déjà inscrit', 'déjà utilisé', 'dix chiffres', '31/2/2014',
                                      'M ou F', 'code établissement', 'série manquante', 'invalide', 'nom manquant']):
            self.assertIn(words, self.errors(reply, line))
        self.assertNotIn('Autre école', reply.content.decode())
        self.assertFalse(reply.context['ticket'])

    def test_column_order_and_count(self):
        moved = list(PUPILS)
        moved[4], moved[5] = moved[5], moved[4]
        self.assertContains(self.preview('eleves', as_csv(moved, pupil())), 'Colonne 5')
        self.assertContains(self.preview('eleves', as_csv(PUPILS[:-1], pupil()[:-1])), '16 colonnes, 15 trouvée')
        self.assertContains(self.preview('eleves', as_csv(pupil(), pupil())), 'en-têtes')

    def test_balanced_classes_and_capacity(self):
        SchoolConfiguration.objects.create(institute=self.institute, nommage='chiffres', plan={'4ème': 2, '5ème': 1})
        rows = [pupil(f'N{n}', f'Nom{n}', sex='MF'[n % 2], level='4EME') for n in range(4)] + [pupil('N9', 'Cinquième', level='5e')]
        reply = self.preview('eleves', as_xlsx(PUPILS, *rows))
        fourth, fifth = reply.context['choices']
        # Quatre élèves : de deux à quatre classes au plus, puis chaque indice, ouvert à l'inscription.
        self.assertEqual([value for value, _ in fourth['choices']][:5], ['auto:2', 'auto:3', 'auto:4', '1', '2'])
        self.assertEqual(fifth['choices'][0], ('1', '5ème 1 · à ouvrir'))
        full = Department.objects.create(name='4ème 2', short_name='42', code=990, institute=self.institute)
        limit = ClassCapacity.objects.create(department=full, ac_session=self.session, max_students=1)
        self.assertContains(self.confirm(reply, 'eleves', classe_0='auto:2', classe_1='1', statut='Affecté'), 'place(s) disponible(s)')
        self.assertFalse(Student.objects.filter(registration_number__startswith='N').exists())
        limit.delete()
        self.confirm(reply, 'eleves', classe_0='auto:2', classe_1='1', statut='Affecté')
        count = Student.objects.filter(admission_student__choosen_department__name='4ème 1').values_list(
            'admission_student__gender', flat=True)
        self.assertEqual(sorted(count), ['F', 'M'])
        self.assertTrue(Student.objects.filter(registration_number='N9', extended_profile__classe_indice='1').exists())

    def test_changed_file_is_refused(self):
        reply = self.preview('eleves', as_csv(PUPILS, pupil()))
        self.upload = as_csv(PUPILS, pupil('AUTRE'))
        self.assertContains(self.confirm(reply, 'eleves', classe_0='B', statut='Affecté'), 'le fichier a changé')
        self.assertEqual(Student.objects.count(), 2)

    def test_export_comes_back_identical(self):
        self.admission_student.name = '=Koné Awa'
        self.admission_student.date_of_birth = date(2013, 9, 7)
        self.admission_student.save()
        Student.objects.filter(pk=self.student.pk).update(registration_number='0001')
        ExchangeSettings.objects.create(institute=self.institute, drenet_code='012')
        sheet = self.sheet(onglet='eleves', fichier='export', niveau='6ème')
        self.assertEqual(sheet.max_row, 2)
        row = [c.value for c in sheet[2]]
        self.assertEqual(row[:5] + row[8:12], ['0001', '=Koné', 'Awa', 'F', '6ème', '012', 7, 9, 2013])
        self.assertEqual((sheet['A2'].data_type, sheet['B2'].data_type, sheet['N2'].value), ('s', 's', '0700000002'))
        reply = self.client.get(url(self.page), dict(onglet='eleves', fichier='export', format='csv'))
        self.assertIn("0001;'=Koné;Awa", reply.content.decode())
        upload = SimpleUploadedFile('retour.csv', reply.content)
        self.assertEqual(read_table(upload)[1][1][:3], ['0001', '=Koné', 'Awa'])
        upload.seek(0)
        self.assertIn('déjà inscrit', self.errors(self.preview('eleves', upload)))

    def test_rights(self):
        self.client.force_login(self.agent('prof', 'teacher'))
        self.assertEqual(self.client.get(url(self.page)).status_code, 403)
        self.client.force_login(self.agent('scolarite', allowed_modules=['inscription', 'controle_desps'],
                                           can_create=False, can_export=False))
        self.assertEqual(self.client.get(url(self.page)).status_code, 200)
        self.assertEqual(self.client.get(url(self.page), dict(onglet='eleves', fichier='export')).status_code, 403)
        self.assertEqual(self.client.get(url(self.page), dict(onglet='administratifs')).status_code, 403)
        self.assertEqual(self.preview('eleves', as_csv(PUPILS, pupil())).status_code, 403)
        self.assertEqual(self.client.post(url(self.page), dict(onglet='eleves', action='settings')).status_code, 403)


class StaffTests(ExchangeCase):
    def line(self, matricule='E10', role='MATHS', **more):
        cells = dict(name='Yao', cycle='C', sex='F', born='05/03/1985', hired='01/09/2015', phone='0102030405')
        cells.update(more)
        return [matricule, cells['name'], 'Marie', role, cells['cycle'], cells['sex'], 'Daloa', cells['born'],
                '14/09/2020', cells['hired'], cells['phone']]

    def test_teachers(self):
        reply = self.preview('enseignants', as_csv(TEACHERS, self.line(), self.line('EMP-001', name='KOUASSI')))
        self.assertIn('fiche existante', reply.context['rows'][1].warnings[0])
        self.assertFalse(StaffFile.objects.exists())
        self.confirm(reply, 'enseignants')
        file = StaffFile.objects.get(matricule='E10')
        self.assertEqual((file.institute, file.subject, file.function, file.hire_date),
                         (self.institute, 'Mathématiques', 'enseignant', date(2015, 9, 1)))
        self.assertEqual((file.post.cycle, file.post.arrived_on), ('C', date(2020, 9, 14)))
        self.assertEqual(file.teacher.name, 'YAO Marie')
        # Une fiche existante est complétée, jamais remplacée.
        self.teacher.refresh_from_db()
        self.assertEqual((self.teacher.name, self.teacher.mobile, self.teacher.date_of_birth),
                         ('Kouassi Jean', '0701020304', date(1985, 3, 5)))
        Teacher.objects.create(employee_id='EXT', name='Ailleurs Prof', institute=self.other, designation=self.designation)
        sheet = self.sheet(onglet='enseignants', fichier='export')
        rows = {row[0].value: row for row in sheet.iter_rows(min_row=2)}
        self.assertEqual(set(rows), {'E10', 'EMP-001'})
        self.assertEqual([c.value for c in rows['E10']][3:7], ['Mathématiques', 'C', 'F', 'Daloa'])
        self.assertTrue(rows['E10'][7].is_date)
        self.assertEqual(rows['E10'][7].number_format, 'dd/mm/yyyy')

    def test_officers(self):
        reply = self.preview('administratifs', as_csv(
            OFFICERS, self.line('A1', 'compta'), self.line('A2', 'fondateur'), self.line('A3', 'xyz'),
            self.line('A4', 'edu', born='1985-03-05'), self.line('A5', 'de', cycle='P'), self.line('EMP-001', 'de'),
            self.line('A6', 'cais', hired='01/01/1980')))
        for line, words in ((2, 'non reconnue'), (3, 'jj/mm/aaaa'), (4, 'L pour lycée'), (5, 'enseignant'), (6, 'antérieure')):
            self.assertIn(words, self.errors(reply, line))
        self.confirm(reply, 'administratifs')
        self.assertEqual(StaffFile.objects.get(matricule='A1').function, 'comptable')
        self.assertEqual(StaffFile.objects.count(), 2)
        StaffFile.objects.create(institute=self.other, matricule='B1', last_name='Étranger', function='comptable')
        sheet = self.sheet(onglet='administratifs', fichier='export')
        self.assertEqual([(r[0].value, r[3].value) for r in sheet.iter_rows(min_row=2)],
                         [('A1', 'compta'), ('A2', 'fondateur')])


class MarkTests(ExchangeCase):
    def setUp(self):
        super().setUp()
        self.course = dict(classe=f'{self.department.pk}:', trimestre=self.semester.pk, matiere=self.subject.pk)
        self.head = [('Matricule', 'Nom', 'Prénoms', 'Note 1', 'Note 2', 'Note 3'),
                     ('Coefficient', '', '', 1, 2, 1), ('Date', '', '', '05/10/2025', '12/10/2025', '')]

    def test_model_import_and_export(self):
        self.assertEqual(self.sheet(onglet='notes', fichier='modele', **self.course)['A6'].value, 'MAT001')
        reply = self.preview('notes', as_csv(*self.head, ('MAT001', 'Koné', 'Awa', '12,5', '15', '')), **self.course)
        self.assertEqual(reply.context['good'], 1)
        self.assertFalse(Result.objects.exists())
        self.confirm(reply, 'notes', **self.course)
        marks = list(EvaluationMark.objects.order_by('evaluated_on').values_list('scale', 'score'))
        self.assertEqual(marks, [(20, Decimal('12.5')), (40, Decimal(30))])
        self.assertEqual(GradeScaleRecord.objects.get().normalized_20, Decimal('13.75'))
        sheet = self.sheet(onglet='notes', fichier='export', **self.course)
        self.assertEqual([sheet.cell(r, 5).value for r in (2, 3, 4)], [None, 2, 40])
        self.assertEqual(sheet['D6'].value, 12.5)
        # Le fichier exporté se réimporte sans rien changer.
        out = self.client.get(url(self.page), dict(self.course, onglet='notes', fichier='export')).content
        reply = self.preview('notes', SimpleUploadedFile('notes.xlsx', out), **self.course)
        self.confirm(reply, 'notes', **self.course)
        self.assertEqual(EvaluationMark.objects.count(), 2)
        self.assertEqual(GradeScaleRecord.objects.get().normalized_20, Decimal('13.75'))

    def test_homework_counts_twice_when_chosen(self):
        self.client.post(url(self.page), dict(onglet='notes', action='settings', homework_weight=2))
        self.assertEqual(ExchangeSettings.objects.get().homework_weight, 2)
        reply = self.preview('notes', as_csv(*self.head, ('MAT001', '', '', 12, 15, '')), **self.course)
        self.assertEqual(reply.context['rows'][0].data['after'], Decimal('14.00'))
        self.confirm(reply, 'notes', **self.course)
        self.assertEqual(GradeScaleRecord.objects.get().normalized_20, 14)
        # La grille de saisie applique la même règle.
        page = self.client.get(url('notes_hub'), dict(
            tab='evaluations', department=self.department.pk, semester=self.semester.pk, subject=self.subject.pk,
            date='2025-10-05', scale=20))
        self.assertContains(page, 'data-sum="6000" data-count="2"')

    def test_previous_average_is_kept(self):
        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, theory_marks=10)
        reply = self.preview('notes', as_csv(*self.head, ('MAT001', '', '', 14, '', '')), **self.course)
        self.assertEqual(reply.context['rows'][0].data['after'], 12)
        self.confirm(reply, 'notes', **self.course)
        self.assertEqual(GradeScaleRecord.objects.get().normalized_20, 12)

    def test_errors_and_lock(self):
        reply = self.preview('notes', as_csv(*self.head, ('MAT001', '', '', 21, '', ''), ('EXT099', '', '', 10, '', '')), **self.course)
        self.assertIn('de 0 à 20', self.errors(reply))
        self.assertIn('absent de cette classe', self.errors(reply, 1))
        self.assertContains(self.preview('notes', as_csv(*self.head, ('MAT001', '', '', '', '', 9)), **self.course), 'Note 3 : date')
        self.assertContains(self.preview('notes', as_csv(self.head[0], ('Coefficient', '', '', 3), self.head[2],
                                                         ('MAT001', '', '', 9)), **self.course), 'coefficient 1')
        foreign = dict(self.course, classe=f'{self.foreign_department.pk}:')
        self.assertEqual(self.client.get(url(self.page), dict(foreign, onglet='notes', fichier='export')).status_code, 404)
        reply = self.preview('notes', as_csv(*self.head, ('MAT001', '', '', 9)), **self.course)
        GradeDeadline.objects.update_or_create(trimestre=1, defaults=dict(is_locked=True))
        self.assertContains(self.confirm(reply, 'notes', **self.course), 'verrouillée')
        self.assertFalse(Result.objects.exists())
        GradeDeadline.objects.all().delete()
        SchoolModuleSettings.objects.create(institute=self.institute, saisie_mode='moyennes')
        self.assertContains(self.preview('notes', as_csv(*self.head, ('MAT001', '', '', 9)), **self.course), 'directement les moyennes')


class AgfneTests(SchoolCase):
    def setUp(self):
        super().setUp()
        spelling = Subject.objects.create(name='Orthographe/Grammaire', subject_code=77, theory_marks=20,
                                          practical_marks=0, created_by=self.user)
        for subject, score in ((self.subject, 14), (spelling, 11)):
            Result.objects.create(student=self.student, semester=self.semester, subject=subject, theory_marks=score)
        Result.objects.create(student=self.foreign, semester=self.semester, subject=self.subject, theory_marks=3)
        StudentConductAbsence.objects.create(student=self.student, trimestre=1, conduct_score=16)

    def book(self, *codes):
        book = Workbook()
        sheet = book.active
        sheet.title = 'Feuille AGFNE'
        sheet.append(['LYCÉE TEST'])
        sheet.append(['N°', 'MATHEMATIQUES', 'Matricule', 'Nom', 'Colonne libre', 'Orthographe', 'Conduite', 'Moyenne Générale'])
        for number, code in enumerate(codes, 1):
            sheet.append([number, 5, code, 'NOM', 'à garder', None, None, None])
        sheet['E3'].font = Font(italic=True)
        sheet.column_dimensions['D'].width = 33
        book.create_sheet('Deuxième')['A1'] = 'intacte'
        out = BytesIO()
        book.save(out)
        return out.getvalue()

    def send(self, content, name='ACTU 6EME.xlsx.xls', **data):
        return self.client.post(url('export_grades'), dict(
            data, semester=self.semester.pk, source=SimpleUploadedFile(name, content)))

    def test_same_file_comes_back_filled(self):
        reply = self.send(self.book('mat001'), action='download')
        self.assertIn('ACTU_6EME.xlsx.xls', reply['Content-Disposition'])
        book = load_workbook(BytesIO(reply.content))
        sheet = book['Feuille AGFNE']
        self.assertEqual([c.value for c in sheet[2]], ['N°', 'MATHEMATIQUES', 'Matricule', 'Nom', 'Colonne libre',
                                                       'Orthographe', 'Conduite', 'Moyenne Générale'])
        self.assertEqual([c.value for c in sheet[3]], [1, 14, 'mat001', 'NOM', 'à garder', 11, 16, 12.5])
        self.assertTrue(sheet['E3'].font.italic)
        self.assertEqual(sheet.column_dimensions['D'].width, 33)
        self.assertEqual(book['Deuxième']['A1'].value, 'intacte')

    def test_unmatched_lines_are_listed_and_left_alone(self):
        content = self.book('MAT001', 'EXT099', '', 'MAT001')
        reply = self.send(content)
        report = reply.context['report']
        self.assertEqual((report['matched'], report['total']), (1, 4))
        self.assertEqual([(i['line'], i['reason'].split(' dans')[0]) for i in report['unmatched']],
                         [(4, 'Matricule inconnu'), (5, 'Matricule vide'), (6, 'Matricule en double')])
        sheet = load_workbook(BytesIO(self.send(content, action='download').content)).worksheets[0]
        self.assertEqual([sheet.cell(r, 2).value for r in (3, 4, 5, 6)], [14, 5, 5, 5])

    def test_level_filter_and_bad_files(self):
        self.assertEqual(self.send(self.book('MAT001'), level='6ème', action='preview').context['report']['matched'], 1)
        self.assertContains(self.send(self.book('MAT001'), level='3ème'), 'Fichier non préparé')
        self.assertContains(self.send(b'\xd0\xcf\x11\xe0' + b'0' * 50, 'actu.xls'), 'Excel 97-2003')
        self.assertContains(self.send(as_xlsx(['Nom'], ['X']).read()), 'colonne Matricule est introuvable')
        reply = self.send(as_xlsx(['Matricule', 'Nom'], ['MAT001', 'X']).read(), action='download')
        self.assertContains(reply, 'Aucune colonne de matière')


class WriterTests(SchoolCase):
    def test_cell_types_and_csv(self):
        reply = export_tabular_response('x.xlsx', ['Matricule', 'Téléphone', 'Date', 'Montant', 'Note', 'Actif'], [
            [12, '0102030405', date(2026, 1, 2), Decimal('5000.00'), Decimal('12.50'), True], ['=1', '', None, 1, '\x0b', False]],
            'Liste [1]')
        sheet = load_workbook(BytesIO(reply.content)).active
        self.assertEqual([c.value for c in sheet[2]][:2] + [c.value for c in sheet[2]][3:], ['12', '0102030405', 5000, 12.5, 'Oui'])
        self.assertEqual((sheet['B2'].number_format, sheet['C2'].number_format, sheet['C2'].is_date), ('@', 'dd/mm/yyyy', True))
        self.assertEqual((sheet['A3'].data_type, sheet.title), ('s', 'Liste  1 '))
        text = csv_response('x', ['A'], [['=1'], [date(2026, 1, 2)]]).content.decode()
        self.assertEqual(text, "\ufeffA\r\n'=1\r\n02/01/2026\r\n")

    def test_csv_exports_have_one_mark_and_no_formula(self):
        self.admission_student.name = '=Koné Awa'
        self.admission_student.save()
        text = self.client.get(url('recherche_globale'), dict(
            target='eleves', criterion='nom', searched=1, q_nom='Koné', export='csv')).content.decode()
        self.assertEqual(text.count('\ufeff'), 1)
        self.assertNotIn(';=Koné', text)
        self.assertIn(";'=Koné Awa;", text)
