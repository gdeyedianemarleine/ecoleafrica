"""Primaire et préscolaire : compositions, MGA sur 10, conseil des maîtres, CEPE, droits et cloisonnement."""
from decimal import Decimal

from django.urls import reverse

from django_school_management.academics.models import AcademicSession, Batch, Department
from django_school_management.students.models import AdmissionStudent, Student
from .family_test_utils import force_parent
from .models import (
    AnnualAcademicResult, CepeFile, Composition, CompositionMark, FamilyLink, PrimarySubject, ProfesseurPrincipal,
    StudentExtendedProfile, Teacher,
)
from .primaire import PROGRAMME, class_results
from .services_reinscription import evaluate_student_reenrollment
from .test_modules_ecole import SchoolCase, url


class PrimaryCase(SchoolCase):
    def setUp(self):
        super().setUp()
        self.institute.current_session = self.session
        self.institute.save()
        self.cm2 = self.classroom('CM2 A', 501)
        self.anna, self.bintou, self.carl = (self.pupil(self.cm2, name) for name in ('Anna', 'Bintou', 'Carl'))
        self.key = f'{self.cm2.pk}:'

    def classroom(self, name, code, school=None):
        return Department.objects.create(name=name, short_name=name, code=code, institute=school or self.institute,
                                         created_by=self.user)

    def pupil(self, department, name, index=None):
        person = AdmissionStudent.objects.create(
            name=name, fathers_name='P', mothers_name='M', email=f'{name}@y.test', current_address='A',
            permanent_address='A', mobile_number='0700000009', guardian_mobile_number='0700000008',
            department_choice=department, choosen_department=department, gender='F', admitted=True, paid=True)
        batch, _ = Batch.objects.get_or_create(year=self.session, number=1, department=department)
        student = Student.objects.create(
            admission_student=person, roll=f'R{person.pk}', semester=self.semester, ac_session=self.session, batch=batch,
            guardian_mobile='0700000008', admitted_by=self.user)
        if index is not None:
            StudentExtendedProfile.objects.create(student=student, niveau_label=department.name, classe_indice=index)
        return student

    def scales(self, level='CM2', **values):
        values = values or dict(Lecture=20, Calcul=30)
        for n, (name, scale) in enumerate(values.items()):
            PrimarySubject.objects.create(institute=self.institute, level=level, name=name, scale=scale, position=n)

    def open(self, period, key=None):
        page = self.client.post(url('primaire_compositions'), dict(
            action='create', classe=key or self.key, period=period, held_on='2025-11-20'))
        self.assertEqual(page.status_code, 302)
        return Composition.objects.latest('pk')

    def fill(self, composition, grades, **extra):
        subjects = list(composition.subjects.all())
        composition.refresh_from_db()
        data = {f'note_{student.pk}_{subject.pk}': value for student, values in grades.items()
                for subject, value in zip(subjects, values)}
        return self.client.post(url('primaire_composition', composition.pk),
                                dict(data, action='save', revision=composition.modified.isoformat(), **extra))


class CompositionTests(PrimaryCase):
    def test_subjects_come_from_the_circular_without_scale(self):
        self.client.post(url('primaire_matieres'), dict(niveau='CM2', action='load'))
        rows = PrimarySubject.objects.filter(institute=self.institute, level='CM2')
        self.assertEqual(rows.count(), sum(map(len, PROGRAMME['CM'].values())))
        self.assertFalse(rows.exclude(scale=None).exists())
        page = self.client.post(url('primaire_compositions'), dict(
            action='create', classe=self.key, period=11, held_on='2025-11-20'), follow=True)
        self.assertContains(page, 'Aucune matière n’a de barème')
        self.assertFalse(Composition.objects.exists())
        lecture = rows.get(name='Lecture')
        self.client.post(url('primaire_matieres'), {'niveau': 'CM2', 'action': 'save', f'scale_{lecture.pk}': '0'})
        lecture.refresh_from_db()
        self.assertIsNone(lecture.scale)
        self.client.post(url('primaire_matieres'), {'niveau': 'CM2', 'action': 'save', f'scale_{lecture.pk}': '20'})
        composition = self.open(11)
        self.assertEqual([(s.name, s.scale) for s in composition.subjects.all()], [('Lecture', 20)])

    def test_total_average_rank_and_incomplete(self):
        self.scales()
        composition = self.open(11)
        page = self.fill(composition, {self.anna: ('15', '22,5'), self.bintou: ('10', 'd'), self.carl: ('12', '')})
        self.assertEqual(page.status_code, 302)
        results = class_results(composition)
        self.assertEqual((results[self.anna.pk]['total'], results[self.anna.pk]['average']), (Decimal('37.5'), Decimal('7.50')))
        # Dispensé en calcul : 10 sur 20, soit 5/10.
        self.assertEqual((results[self.bintou.pk]['average'], results[self.bintou.pk]['rank']), (Decimal('5.00'), 2))
        self.assertEqual((results[self.carl.pk]['state'], results[self.carl.pk]['rank']), ('incomplet', None))
        self.assertEqual(results[self.anna.pk]['ranked'], 2)
        # Un barème modifié plus tard ne change pas la composition passée.
        PrimarySubject.objects.update(scale=100)
        self.assertEqual(class_results(composition)[self.anna.pk]['average'], Decimal('7.50'))
        self.assertContains(self.client.get(url('primaire_composition', composition.pk)), '22,5')

    def test_invalid_mark_saves_nothing(self):
        self.scales()
        composition = self.open(11)
        for wrong in ('21', '-1', 'abc', 'NaN'):
            page = self.fill(composition, {self.anna: (wrong, '10')})
            self.assertContains(page, 'de 0 à 20', status_code=400)
            self.assertContains(page, f'value="{wrong}"', status_code=400)
        self.assertFalse(CompositionMark.objects.exists())
        outsider = {f'note_{self.student.pk}_{composition.subjects.first().pk}': '5'}
        self.assertEqual(self.client.post(url('primaire_composition', composition.pk), dict(
            outsider, action='save', revision=composition.modified.isoformat())).status_code, 403)

    def test_one_composition_per_month_and_stale_grid(self):
        self.scales()
        composition = self.open(11)
        self.client.post(url('primaire_compositions'), dict(action='create', classe=self.key, period=11, held_on='2025-11-21'))
        self.assertEqual(Composition.objects.count(), 1)
        page = self.client.post(url('primaire_composition', composition.pk), {
            'action': 'save', 'revision': 'ancienne', f'note_{self.anna.pk}_{composition.subjects.first().pk}': '5'})
        self.assertEqual(page.status_code, 400)
        self.assertFalse(CompositionMark.objects.exists())

    def test_published_is_locked_and_empty_can_be_deleted(self):
        self.scales()
        composition = self.open(11)
        address = url('primaire_composition', composition.pk)
        self.client.post(address, dict(action='publish'))
        composition.refresh_from_db()
        self.assertIsNone(composition.published_at)
        self.fill(composition, {self.anna: ('15', '20')})
        self.client.post(address, dict(action='delete'))
        self.client.post(address, dict(action='publish'))
        self.assertEqual(self.fill(composition, {self.anna: ('1', '1')}).status_code, 400)
        self.assertEqual(class_results(composition)[self.anna.pk]['total'], 35)
        empty = self.open(12)
        self.client.post(url('primaire_composition', empty.pk), dict(action='delete'))
        self.assertFalse(Composition.objects.filter(pk=empty.pk).exists())

    def test_shared_level_is_split_by_index(self):
        shared = self.classroom('CP1', 502)
        first, second = self.pupil(shared, 'Dina', 'A'), self.pupil(shared, 'Eli', 'B')
        self.scales('CP1')
        page = self.client.get(url('primaire_compositions'))
        self.assertContains(page, 'CP1 A')
        composition = self.open(11, f'{shared.pk}:A')
        page = self.client.get(url('primaire_composition', composition.pk))
        self.assertContains(page, first.admission_student.name)
        self.assertNotContains(page, second.admission_student.name)


class YearTests(PrimaryCase):
    def setUp(self):
        super().setUp()
        self.scales(Lecture=10)
        for period, grades in ((11, (6, 4, 2)), (12, (8, 5, 4)), (0, (5, 4, 6))):
            self.fill(self.open(period), {s: (str(g),) for s, g in zip((self.anna, self.bintou, self.carl), grades)})

    def results(self):
        return {r.student_id: r for r in AnnualAcademicResult.objects.filter(academic_session=self.session)}

    def test_mga_and_council(self):
        page = self.client.get(url('primaire_annee'))
        # Anna (7 + 2×5)/3, Bintou (4,5 + 2×4)/3, Carl (3 + 2×6)/3.
        self.assertEqual([row['mga'] for row in page.context['rows']], [Decimal('5.67'), Decimal('4.17'), Decimal('5.00')])
        self.client.post(url('primaire_annee'), dict(classe=self.key))
        self.assertEqual(set(self.results()), {self.anna.pk, self.carl.pk})
        self.assertEqual(self.results()[self.carl.pk].mga, 10)
        self.client.post(url('primaire_annee'), {'classe': self.key, f'decision_{self.bintou.pk}': 'admis'})
        record = self.results()[self.bintou.pk]
        self.assertEqual((record.council_decision, record.council_closed, record.level_code), ('admis', True, 'CM2'))

    def test_published_result_needs_a_reason(self):
        self.client.post(url('primaire_annee'), dict(classe=self.key))
        passage = Composition.objects.get(period=0)
        self.fill(passage, {self.anna: ('7',)})
        self.client.post(url('primaire_annee'), dict(classe=self.key))
        self.assertEqual(self.results()[self.anna.pk].mga, Decimal('11.34'))
        self.client.post(url('primaire_annee'), dict(classe=self.key, motif='Erreur de report'))
        record = self.results()[self.anna.pk]
        self.assertEqual((record.mga, record.version, record.validation_status), (Decimal('14.00'), 2, 'corrected'))
        self.assertEqual(record.annual_rank, 1)
        self.fill(passage, {self.carl: ('10',)})
        self.client.post(url('primaire_annee'), dict(classe=self.key, motif='Copie retrouvée'))
        record = self.results()[self.anna.pk]
        self.assertEqual((record.annual_rank, record.version), (2, 2))

    def test_missing_mark_blocks_the_mga(self):
        CompositionMark.objects.filter(student=self.anna, subject__composition__period=0).delete()
        row = self.client.get(url('primaire_annee')).context['rows'][0]
        self.assertEqual((row['mga'], row['reason']), (None, 'Composition de passage manquante'))

    def next_year(self):
        target = AcademicSession.objects.create(year=2026, created_by=self.user)
        return lambda student: evaluate_student_reenrollment(
            Student.objects.get(pk=student.pk), self.institute, target, self.session)

    def test_reenrollment_follows_the_council(self):
        ce1, ce2 = self.classroom('CE1 A', 503), self.classroom('CE2 A', 504)
        child = self.pupil(ce1, 'Fanta')
        AnnualAcademicResult.objects.create(
            institute=self.institute, student=child, academic_session=self.session, level_code='CE1', mga=Decimal('8.40'),
            council_decision='admis', council_closed=True, validation_status='validated')
        result = self.next_year()(child)
        self.assertTrue(result.can_reenroll)
        self.assertEqual([c['department'] for c in result.compatible_departments], [ce2])

    def test_preschool_moves_up_without_average(self):
        gs, cp1 = self.classroom('GS A', 505), self.classroom('CP1 A', 506)
        result = self.next_year()(self.pupil(gs, 'Gaston'))
        self.assertTrue(result.can_reenroll)
        self.assertEqual([c['department'] for c in result.compatible_departments], [cp1])

    def test_pdf(self):
        composition = Composition.objects.get(period=11)
        for address in (url('primaire_composition_pdf', composition.pk), url('primaire_livret_pdf', self.key)):
            page = self.client.get(address)
            self.assertEqual(page['Content-Type'], 'application/pdf')
            self.assertEqual(page.content.count(b'/Type /Page\n'), 3)
            self.assertEqual(self.client.get(address, {'eleve': self.anna.pk}).content.count(b'/Type /Page\n'), 1)
            self.assertEqual(self.client.get(address, {'eleve': self.student.pk}).status_code, 404)


class PreschoolAndCepeTests(PrimaryCase):
    def test_preschool_has_comments_only(self):
        gs = self.classroom('GS A', 507)
        child = self.pupil(gs, 'Hawa')
        key = f'{gs.pk}:'
        self.client.post(url('primaire_matieres'), dict(niveau='GS', action='add', name='Langage', scale='20'))
        composition = self.open(11, key)
        self.assertIsNone(composition.subjects.get().scale)
        self.assertEqual(self.fill(composition, {child: ('Parle avec aisance.',)}).status_code, 302)
        mark = CompositionMark.objects.get()
        self.assertEqual((mark.score, mark.comment), (None, 'Parle avec aisance.'))
        page = self.client.get(url('primaire_composition', composition.pk))
        self.assertNotContains(page, '>Moyenne<')
        self.assertEqual(self.client.get(url('primaire_composition_pdf', composition.pk))['Content-Type'], 'application/pdf')
        self.assertEqual(self.client.get(url('primaire_annee'), {'classe': key}).status_code, 404)
        self.client.post(url('primaire_compositions'), dict(action='create', classe=key, period=0, held_on='2025-11-20'))
        self.assertEqual(Composition.objects.count(), 1)

    def test_cepe_file(self):
        self.anna.registration_number = '12345678A'
        self.anna.save()
        data = {'classe': self.key, f'note_{self.anna.pk}': 'Vu', f'extrait_{self.anna.pk}': 'on',
                f'photo_{self.anna.pk}': 'on', f'note_{self.bintou.pk}': '', f'photo_{self.bintou.pk}': 'on'}
        self.client.post(url('primaire_cepe'), data)
        rows = {row['student'].pk: row for row in self.client.get(url('primaire_cepe')).context['rows']}
        self.assertEqual(rows[self.anna.pk]['missing'], [])
        self.assertEqual(rows[self.bintou.pk]['missing'], ['matricule', 'extrait de naissance'])
        self.assertFalse(CepeFile.objects.filter(student=self.carl).exists())


class AccessTests(PrimaryCase):
    def setUp(self):
        super().setUp()
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = 'EMP-001'
        self.other_user.save()
        self.scales()
        self.composition = self.open(11)
        self.cp2 = self.classroom('CP2 A', 508)
        self.pupil(self.cp2, 'Ines')
        self.scales('CP2')
        self.foreign_class = self.open(11, f'{self.cp2.pk}:')

    def labels(self):
        page = self.client.get(reverse('account:dashboard'), follow=True)
        return [module['key'] for module in page.context['school_menu']['modules']]

    def test_teacher_sees_only_own_class(self):
        self.client.force_login(self.other_user)
        self.assertNotIn('primaire', self.labels())
        self.assertEqual(self.client.get(url('primaire_composition', self.composition.pk)).status_code, 404)
        ProfesseurPrincipal.objects.create(department=self.cm2, teacher=self.teacher, ac_session=self.session)
        self.assertIn('primaire', self.labels())
        self.assertEqual(self.fill(self.composition, {self.anna: ('10', '10')}).status_code, 302)
        for page in (self.client.get(url('primaire_composition', self.foreign_class.pk)),
                     self.client.get(url('primaire_compositions'), {'classe': f'{self.cp2.pk}:'})):
            self.assertEqual(page.status_code, 404)
        self.assertEqual(self.client.get(url('primaire_matieres')).status_code, 403)
        self.assertEqual(self.client.post(url('primaire_composition', self.composition.pk), dict(action='publish')).status_code, 403)
        self.assertEqual(self.client.post(url('primaire_annee'), dict(classe=self.key)).status_code, 403)
        self.assertFalse(AnnualAcademicResult.objects.exists())

    def test_named_master_replaces_the_assignment(self):
        self.subject.teacher_assignments.create(teacher=self.teacher, department=self.cm2)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(url('primaire_composition', self.composition.pk)).status_code, 200)
        master = Teacher.objects.create(employee_id='EMP-9', name='Maître Yao', designation=self.designation, mobile='0701020309',
                                        email='yao@ecole.test', institute=self.institute, created_by=self.user)
        ProfesseurPrincipal.objects.create(department=self.cm2, teacher=master, ac_session=self.session)
        self.assertEqual(self.client.get(url('primaire_composition', self.composition.pk)).status_code, 404)

    def test_other_school_and_roles(self):
        self.client.force_login(self.agent('ailleurs', 'admin', self.other))
        self.assertNotIn('primaire', self.labels())
        self.assertEqual(self.client.get(url('primaire_composition', self.composition.pk)).status_code, 404)
        self.assertEqual(self.client.get(url('primaire_composition_pdf', self.composition.pk)).status_code, 404)
        self.assertEqual(self.client.get(url('primaire_livret_pdf', self.key)).status_code, 404)
        self.assertEqual(self.client.get(url('primaire_cepe'), {'classe': self.key}).status_code, 404)
        self.assertNotContains(self.client.get(url('primaire_compositions')), 'CM2')
        for role in ('educateur', 'accountant'):
            self.client.force_login(self.agent(role, role))
            self.assertEqual(self.client.get(url('primaire_compositions')).status_code, 403)

    def test_read_only_agent(self):
        agent = self.agent('lecture', 'director', allowed_modules=['notes'], can_edit=False, can_create=False, can_print=False)
        self.client.force_login(agent)
        self.assertEqual(self.client.get(url('primaire_composition', self.composition.pk)).status_code, 200)
        self.assertEqual(self.fill(self.composition, {self.anna: ('1', '1')}).status_code, 403)
        self.assertEqual(self.client.get(url('primaire_composition_pdf', self.composition.pk)).status_code, 403)

    def test_menu_hidden_without_primary_class(self):
        self.assertIn('primaire', self.labels())
        Student.objects.exclude(pk=self.student.pk).update(is_dropped=True)
        self.assertNotIn('primaire', self.labels())
        self.assertEqual(self.client.get(url('primaire_compositions')).status_code, 200)

    def test_parents_see_published_only(self):
        self.fill(self.composition, {self.anna: ('15', '22'), self.bintou: ('20', '30')})
        parent = self.agent('parent', 'parent')
        FamilyLink.objects.create(parent=parent, student=self.anna, institute=self.institute)
        force_parent(self.client, parent)
        address = reverse('parents:home') + f'?enfant={self.anna.pk}&onglet=notes'
        self.assertNotContains(self.client.get(address), 'Composition · Novembre')
        Composition.objects.filter(pk=self.composition.pk).update(published_at='2025-12-01T10:00Z')
        page = self.client.get(address)
        self.assertContains(page, 'Composition · Novembre')
        self.assertContains(page, '7,40/10')
        self.assertContains(page, 'Rang 2 sur 2')
        self.assertNotContains(page, 'Bintou')
