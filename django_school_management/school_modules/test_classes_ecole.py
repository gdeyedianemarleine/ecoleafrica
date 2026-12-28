"""Une classe naît à l'inscription ; ailleurs, une seule liste de classes complètes et ordonnées."""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from django_school_management.academics.models import Department
from django_school_management.students.models import Enrollment, Student

from .classes_ecole import ChoixClasse, choix_retenu, cle_classe, classes_de, decouper, filtrer, libelle, par_ordre
from .models import AnnualAcademicResult, ClassCapacity, SchoolConfiguration, StudentExtendedProfile
from .test_logique_scolarite import ScolariteCase
from .test_modules_ecole import url


class NamesTests(SimpleTestCase):
    def test_level_and_index(self):
        for name, expected in {
            '6ème A · 42': ('6ème', 'A'), '6ème': ('6ème', ''), '6e B': ('6ème', 'B'), 'Tle D 2': ('Tle D', '2'),
            'Tle D': ('Tle D', ''), 'Terminale D': ('Tle D', ''), '2nde AB 10': ('2nde AB', '10'),
            '1ère F2 A': ('1ère F2', 'A'), 'CAP 1 B': ('CAP 1', 'B'), 'CP1 A': ('CP1', 'A'), 'Atelier': ('Atelier', ''),
        }.items():
            self.assertEqual(decouper(name), expected, name)
        self.assertEqual((libelle('6ème A · 4', 'A'), libelle('6ème', 'B')), ('6ème A', '6ème B'))

    def test_teaching_order(self):
        names = ['Tle D A', '6ème 10', 'CP1 A', '6ème 2', 'GS A', '3ème A', '2nde C A', 'Atelier']
        self.assertEqual(sorted(names, key=cle_classe),
                         ['GS A', 'CP1 A', '6ème 2', '6ème 10', '3ème A', '2nde C A', 'Tle D A', 'Atelier'])


class ClassesTests(ScolariteCase):
    def setUp(self):
        super().setUp()
        self.institute.current_session = self.session
        self.institute.save()
        self.data = dict(nom='TEST', prenoms='Awa', date_naissance='2012-05-14', idsexe='F',
                         telephonewh='0707080910', matricule='25CI0012A')

    def dept(self, name, code, school=None):
        return Department.objects.create(name=name, short_name=str(code), code=code, institute=school or self.institute)

    def enroll(self, **data):
        self.client.post(url('inscription_complete'), dict(self.data, **data))
        return Student.objects.filter(registration_number=self.data['matricule']).first()

    def test_enrollment_opens_the_class_without_plan(self):
        SchoolConfiguration.objects.create(institute=self.institute, enseignement='general', nommage='lettres', plan={})
        self.dept('4ème Z', 777, self.other)
        for index in ('3', 'AA', ''):
            self.assertIsNone(self.enroll(niveau_label='4ème', classe_indice=index))
        self.assertIsNone(self.enroll(niveau_label='Licence 1', classe_indice='A'))
        self.assertEqual(self.institute.departments.count(), 1)
        student = self.enroll(niveau_label='4ème', classe_indice='Z')
        opened = student.batch.department
        self.assertEqual((opened.name, opened.nom_classe, opened.institute),
                         (f'4ème Z · {self.institute.pk}', '4ème Z', self.institute))
        self.assertEqual(self.other.departments.filter(name='4ème Z').count(), 1)

    def test_existing_class_is_reused_and_described(self):
        ClassCapacity.objects.create(department=self.department, ac_session=self.session, max_students=2)
        data = ChoixClasse(self.institute, self.session).donnees()
        self.assertEqual(data['classes']['6ème']['A'], [1, 2, 1])
        self.assertEqual(self.enroll(niveau_label='6ème', classe_indice='A').batch.department, self.department)
        self.data.update(matricule='25CI0013B', nom='AUTRE')
        self.assertIsNone(self.enroll(niveau_label='6ème', classe_indice='A'))
        self.assertEqual(self.institute.departments.count(), 1)

    def test_technical_school_levels(self):
        SchoolConfiguration.objects.create(institute=self.institute, enseignement='professionnel', types_enseignement=['professionnel'],
                                           nommage='chiffres', plan={})
        levels = ChoixClasse(self.institute, self.session).niveaux
        self.assertIn('CAP 1', levels)
        self.assertNotIn('CE1', levels)
        self.assertIn('6ème', levels)  # déjà ouvert dans cette école

    def test_single_ordered_list_with_old_shared_level(self):
        shared, last = self.dept('5ème', 501), self.dept('Tle D A · 9', 901)
        for name, section in (('Un', 'B'), ('Deux', 'A'), ('Trois', 'A')):
            StudentExtendedProfile.objects.update_or_create(
                student=self.pupil(name, shared), defaults=dict(classe_indice=section))
        self.pupil('Quatre', last)
        self.dept('CP1 A', 101)  # vide : absente des listes
        students = Student.objects.filter(admission_student__choosen_department__institute=self.institute)
        classes = classes_de(students)
        self.assertEqual([(c['label'], c['count']) for c in classes],
                         [('6ème A', 1), ('5ème A', 2), ('5ème B', 1), ('Tle D A', 1)])
        self.assertEqual(filtrer(students, f'{shared.pk}:A').count(), 2)
        self.assertEqual(filtrer(students, str(shared.pk), 'B').count(), 1)
        self.assertEqual(filtrer(students, 'x').count(), 0)
        self.assertEqual(choix_retenu(classes, str(shared.pk), 'B'), f'{shared.pk}:B')
        self.assertEqual([d.nom_classe for d in par_ordre(self.institute.departments.all())],
                         ['CP1 A', '6ème A', '5ème', 'Tle D A'])

    def test_other_pages_offer_whole_classes_only(self):
        foreign = self.dept('3ème K', 333, self.other)
        for name, extra in (('exports_excel_hub', {}), ('notes_hub', {}), ('recherche_globale', {'target': 'eleves', 'criterion': 'classe'}),
                            ('edition_rapide_lv2_matricules', {}), ('profs_hub', {})):
            page = self.client.get(url(name), extra)
            self.assertContains(page, '6ème A', msg_prefix=name)
            for field in ('name="indice"', 'name="classe_indice"', '3ème K', 'name="ind_'):
                self.assertNotContains(page, field, msg_prefix=name)
        page = self.client.get(url('edition_rapide_lv2_matricules'), {'department': foreign.pk})
        self.assertEqual(page.context['students'], [])
        # Ancienne adresse avec un indice séparé.
        page = self.client.get(url('edition_rapide_lv2_matricules'), {'department': self.department.pk, 'indice': 'B'})
        self.assertEqual(page.context['students'], [])

    def test_assigned_import_opens_the_class(self):
        def send(**extra):
            upload = SimpleUploadedFile('l.csv', 'Matricule;Nom;Classe\n0012;Élève;6ème D'.encode())
            return self.client.post(url('import_assigned'), dict(
                niveau_label='6ème', classe_indice='D', file=upload, **{'action': 'preview', **extra}))
        ticket = send().context['ticket']
        self.assertFalse(Department.objects.filter(name='6ème D').exists())
        self.assertEqual(send(action='confirm', ticket=ticket).status_code, 302)
        draft = Enrollment.objects.get()
        self.assertEqual((draft.department.name, draft.level, draft.status), ('6ème D', '6eme', 'draft'))

    def test_even_distribution_between_open_classes(self):
        second = self.dept('6ème B', 602)
        for number in range(6):
            pupil = self.pupil(f'Élève {number}')
            pupil.admission_student.gender = 'F' if number % 2 else 'M'
            pupil.admission_student.save()
        page = url('repartition_auto')
        self.client.post(page, dict(niveau='6ème'))
        self.assertFalse(second.batch_set.exists())
        newcomer = self.pupil('Nouveau', second)
        ClassCapacity.objects.create(department=second, ac_session=self.session, max_students=3)
        self.client.post(page, dict(niveau='6ème'))
        rows = {row['name']: row for row in self.client.get(page, dict(niveau='6ème')).context['summary']}
        self.assertEqual((rows['6ème A']['total'], rows['6ème B']['total']), (5, 3))
        moved = Student.objects.filter(admission_student__choosen_department=second)
        self.assertEqual({s.batch.department for s in moved}, {second})
        before = set(moved.values_list('pk', flat=True))
        from django_school_management.result.models import Result
        Result.objects.create(student=newcomer, semester=self.semester, subject=self.subject, theory_marks=12)
        self.assertIn('notes', self.texts(self.client.post(page, dict(niveau='6ème'))))
        self.assertEqual(set(moved.values_list('pk', flat=True)), before)


class ReenrollmentPagesTests(ScolariteCase):
    def setUp(self):
        super().setUp()
        from django_school_management.academics.models import AcademicSession
        self.next = AcademicSession.objects.create(year=2026, created_by=self.user)
        self.institute.current_session = self.next
        self.institute.save()
        self.enrollment(self.student)
        AnnualAcademicResult.objects.create(
            institute=self.institute, student=self.student, academic_session=self.session, level_code='6ème',
            mga=12, avg_t1=12, avg_t2=12, avg_t3=12, council_decision='admis', council_closed=True,
            validation_status='validated')

    def test_individual_page(self):
        page = url('reinscription_ancien_detail', self.student.pk)
        response = self.client.get(page)
        self.assertEqual(response.context['choix_classe'].niveaux, ['5ème'])
        self.assertContains(response, 'data-indice')
        self.client.post(page, dict(niveau_label='4ème', classe_indice='A', nom='KONE', prenoms='AWA'))
        self.assertFalse(self.institute.departments.filter(name='4ème A').exists())
        self.client.post(page, dict(niveau_label='5ème', classe_indice='C', nom='KONE', prenoms='AWA'))
        self.student.refresh_from_db()
        self.assertEqual((self.student.batch.department.name, self.student.ac_session), ('5ème C', self.next))

    def test_collective_page(self):
        page = url('reinscription_collective')
        response = self.client.get(page)
        self.assertContains(response, f'name="classe_{self.student.pk}"')
        self.assertContains(response, 'value="5ème|A"')
        self.client.post(page, {'action': 'execute_collective', 'student_ids': [self.student.pk],
                                f'classe_{self.student.pk}': '5ème|B'})
        self.student.refresh_from_db()
        self.assertEqual(self.student.batch.department.name, '5ème B')
