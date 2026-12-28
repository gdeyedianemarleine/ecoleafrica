"""Enseignement technique et professionnel : niveaux, filières, passage, tarifs, bulletins et stages."""
from datetime import date, timedelta
from decimal import Decimal

from django.test import SimpleTestCase
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Batch, Department, Subject
from django_school_management.result.models import SubjectGroup
from django_school_management.students.enrollment_forms import EnrollmentAcademicForm
from django_school_management.students.models import AdmissionStudent, Enrollment, Student

from .bulletins import in_cycle
from .coefficients import level_of, weights_for
from .fee_rules import fee_levels, level_code, restriction, student_terms
from .models import AnnualAcademicResult, FeeSchedule, LevelCoefficient, SchoolConfiguration, StudentExtendedProfile
from .classes_ecole import ChoixClasse, niveau_dossier
from .niveaux import TECHNICAL, VOCATIONAL, parse
from .school_setup import LEVELS, levels_for, teaching_types
from .services_reinscription import (
    compute_and_sync_annual_results, evaluate_student_reenrollment, execute_reenrollment, normalize_level_and_serie,
)
from .technique_models import Filiere, Stage
from .test_modules_ecole import SchoolCase, url
from .views_stats_inscription import capacity_cycle


class ParserTests(SimpleTestCase):
    def test_names(self):
        for label, level, index in [
            ('1ère F2', '1ère F2', ''), ('1ere F2 A · 12', '1ère F2', 'A'), ('Terminale G1 2', 'Tle G1', '2'),
            ('2nde AB', '2nde AB', ''), ('2nde AB B', '2nde AB', 'B'), ('2nde T1 1', '2nde T1', '1'),
            ('Tle B A', 'Tle B', 'A'), ('CAP 1', 'CAP 1', ''), ('cap 1 A', 'CAP 1', 'A'),
            ('CAP 1 Couture', 'CAP 1 Couture', ''), ('CAP 1 Couture B', 'CAP 1 Couture', 'B'),
            ('BT 3 Froid et climatisation 2', 'BT 3 Froid et climatisation', '2'),
        ]:
            found = parse(label)
            self.assertEqual((found.level, found.index), (level, index), label)
            self.assertEqual(level_code(label), level)
            self.assertEqual(level_of(label), level)

    def test_general_levels_are_untouched(self):
        for label in [*[level for level in LEVELS if level not in ('2nde AB', '1ère B', 'Tle B')],
                      '6ème A', 'CP1', 'CP2 A', '2nde B', '2nde A B', '2ndeAB', 'Tle A1', '1ère D 2', 'BTS 1', 'CAPES 1', '']:
            self.assertIsNone(parse(label), label)
        self.assertEqual(level_code('2nde A B'), '2ndeA')
        self.assertEqual(level_code('Tle D A · 4'), 'TleD')
        self.assertEqual(normalize_level_and_serie('Tle D'), ('Terminale', 'D'))

    def test_normalize(self):
        self.assertEqual(normalize_level_and_serie('CAP 1 Couture B'), ('CAP 1', 'Couture'))
        self.assertEqual(normalize_level_and_serie('1ère F2 A'), ('1ère', 'F2'))
        self.assertEqual(restriction('bac', 'Tle F2', 'assigned'), None)
        self.assertTrue(restriction('bac', 'CAP 3 Couture', 'assigned'))
        self.assertEqual(capacity_cycle('CAP 1 Couture A'), 'Professionnel')
        self.assertEqual(capacity_cycle('1ère F2 A'), '2nd Cycle')


class TechnicalCase(SchoolCase):
    def setUp(self):
        super().setUp()
        self.config = SchoolConfiguration.objects.create(
            institute=self.institute, nommage='lettres', enseignement='mixte',
            types_enseignement=['secondaire', 'technique', 'professionnel'])
        self.institute.current_session = self.session
        self.institute.save()

    def track(self, **values):
        return Filiere.objects.create(**{**dict(institute=self.institute, nom='Couture', diplome='CAP',
                                               sigle='Couture', annees=2), **values})

    def pupil(self, name, room, session=None, school=None):
        school = school or self.institute
        level, _, index = room.rpartition(' ')
        dept = Department.objects.filter(institute=school, name=room).first() or Department.objects.create(
            name=room, short_name='T', code=Department.objects.count() + 900, institute=school, created_by=self.user)
        batch, _ = Batch.objects.get_or_create(year=session or self.session, number=1, department=dept)
        person = AdmissionStudent.objects.create(
            name=name, fathers_name='P', mothers_name='M', email='t@x.test', current_address='A',
            permanent_address='A', mobile_number='0700000011', guardian_mobile_number='0700000012',
            department_choice=dept, choosen_department=dept, gender='F', admitted=True, paid=True)
        student = Student.objects.create(
            admission_student=person, registration_number=name.upper()[-20:], semester=self.semester,
            ac_session=session or self.session, batch=batch, guardian_mobile='0700000012', admitted_by=self.user)
        StudentExtendedProfile.objects.create(student=student, niveau_label=level, classe_indice=index)
        return student


class LevelsTests(TechnicalCase):
    def test_undeclared_school_keeps_its_levels(self):
        self.assertEqual(levels_for(self.other), LEVELS)
        self.assertEqual(teaching_types(self.other), ['prescolaire', 'primaire', 'secondaire'])
        self.config.types_enseignement = []
        self.config.enseignement = 'general'
        self.config.save()
        self.assertEqual(levels_for(self.institute), LEVELS)

    def test_proposals_and_tracks(self):
        levels = levels_for(self.institute)
        self.assertNotIn('CM2', levels)
        self.assertTrue({'6ème', *TECHNICAL, *VOCATIONAL} <= set(levels))
        self.assertEqual(len(levels), len(set(levels)))
        self.track()
        self.track(diplome='BAC', sigle='F1', serie_2nde='T1', annees=3, nom='Mécanique')
        self.track(institute=self.other, sigle='Secret')
        levels = levels_for(self.institute)
        self.assertIn('CAP 2 Couture', levels)
        self.assertIn('1ère F1', levels)
        self.assertNotIn('CAP 1', levels)
        self.assertNotIn('CAP 3 Couture', levels)
        self.assertNotIn('CAP 1 Secret', levels)
        self.assertLess(levels.index('CAP 1 Couture'), levels.index('CAP 2 Couture'))

    def test_enrollment_creates_the_class(self):
        self.track()
        page = self.client.get(url('inscription_complete'))
        self.assertContains(page, 'CAP 1 Couture')
        data = dict(nom='TEST', prenoms='Awa', niveau_label='CAP 1 Couture', classe_indice='A', matricule='25T1',
                    date_naissance='2009-05-14', idsexe='F', telephonewh='0707080910')
        self.client.post(url('inscription_complete'), data)
        student = Student.objects.get(registration_number='25T1')
        self.assertEqual(student.admission_student.choosen_department.name, 'CAP 1 Couture A')
        self.assertEqual(student_terms(student), ('CAP 1 Couture', 'unassigned'))
        self.client.post(url('inscription_complete'), dict(data, matricule='25T2', prenoms='B', niveau_label='CAP 1 Secret'))
        self.assertFalse(Student.objects.filter(registration_number='25T2').exists())

    def test_configuration(self):
        self.config.plan = {'CAP 1 Couture': 1}
        self.config.save()
        data = dict(nom='Lycée Démo', secteur='prive', type_etablissement='school', pays='CI', annee=2025,
                    nommage='lettres', exercice='open', ecole=self.institute.pk)
        page = self.client.post(url('configuration'), data)
        self.assertIn('types_enseignement', page.context['form'].errors)
        self.client.post(url('configuration'), dict(data, types_enseignement=['professionnel', 'secondaire']))
        self.config.refresh_from_db()
        self.assertEqual(self.config.types_enseignement, ['professionnel', 'secondaire'])
        self.assertEqual(self.config.enseignement, 'professionnel')
        self.assertEqual(self.config.plan, {'CAP 1 Couture': 1})
        self.client.post(url('configuration'), dict(data, enseignement='general'))
        self.config.refresh_from_db()
        self.assertEqual(teaching_types(self.institute), ['prescolaire', 'primaire', 'secondaire'])

    def test_annual_record_level(self):
        pupil = self.pupil('Annuel', 'CAP 1 Couture A')
        def form(**data):
            return EnrollmentAcademicForm(data, institute=self.institute, academic_session=self.session, user=self.user)
        self.assertEqual(niveau_dossier(pupil.batch.department.name), 'CAP1')
        self.assertTrue(form(niveau_label='CAP 1 Couture', classe_indice='A').is_valid())
        self.assertIn('niveau_label', form(niveau_label='CAP 9', classe_indice='A').errors)
        self.assertNotIn('CAP 1', ChoixClasse(self.other, self.session).niveaux)


class TrackPageTests(TechnicalCase):
    def save(self, **values):
        data = dict(action='create_track', ecole=self.institute.pk, nom='Froid', diplome='CAP', sigle='Froid',
                    annees=3, active='on')
        return self.client.post(url('filieres'), {**data, **values})

    def test_create_and_validate(self):
        self.assertEqual(self.save().status_code, 302)
        track = Filiere.objects.get()
        self.assertIsNone(track.seuil)
        self.assertEqual(track.levels, ['CAP 1 Froid', 'CAP 2 Froid', 'CAP 3 Froid'])
        for wrong in (dict(), dict(sigle='froid'), dict(sigle='Option B'), dict(sigle='Froid 2'), dict(sigle='X', annees=''),
                      dict(sigle='Bois', seuil=21), dict(sigle='Bois', annees=9), dict(diplome='BAC', sigle='C')):
            self.assertEqual(self.save(**wrong).status_code, 200, wrong)
        self.assertEqual(self.save(diplome='BAC', sigle='f1', serie_2nde='t1', annees='').status_code, 302)
        self.assertEqual(Filiere.objects.get(diplome='BAC').levels, ['2nde T1', '1ère F1', 'Tle F1'])
        self.assertEqual(self.save(ecole=self.other.pk, sigle='Bois').status_code, 403)

    def test_used_track_is_protected(self):
        self.save()
        track = Filiere.objects.get()
        self.pupil('Protégée', 'CAP 1 Froid A')
        page = self.save(action='edit_track', filiere=track.pk, sigle='Climatisation')
        self.assertContains(page, 'portent déjà ces niveaux')
        self.client.post(url('filieres'), dict(action='delete_track', ecole=self.institute.pk, filiere=track.pk))
        self.assertTrue(Filiere.objects.filter(pk=track.pk, sigle='Froid').exists())
        self.assertEqual(self.save(action='edit_track', filiere=track.pk, seuil='10,5'.replace(',', '.')).status_code, 302)
        track.refresh_from_db()
        self.assertEqual(track.seuil, Decimal('10.5'))

    def test_subjects_weights_and_programme(self):
        track = self.track()
        pupil = self.pupil('Notée', 'CAP 2 Couture A')
        page = url('filiere', track.pk)
        self.client.post(page, dict(action='save_subjects', ecole=self.institute.pk, matiere=self.subject.pk, type='atelier'))
        row = track.matieres.get()
        self.assertEqual(row.type, 'atelier')
        self.client.post(page, {'action': 'save_subjects', 'ecole': self.institute.pk, f'coef_{row.pk}_1': '4,5',
                                f'type_{row.pk}': 'professionnelle'})
        row.refresh_from_db()
        self.assertEqual(row.type, 'professionnelle')
        self.assertEqual(weights_for(self.institute, pupil.batch.department_id)[self.subject.pk], Decimal('4.5'))
        self.assertFalse(LevelCoefficient.objects.filter(level='CAP 1 Couture').exists())
        self.assertContains(self.client.get(url('subject_coefficients'), {'level': 'CAP 2 Couture'}), '4.5')
        self.client.post(page, dict(action='add_programme', ecole=self.institute.pk))
        self.assertEqual(SubjectGroup.objects.filter(
            department=pupil.batch.department, subjects=self.subject).count(), 3)
        foreign = Subject.objects.create(name='Matière étrangère', subject_code=9999, theory_marks=20, practical_marks=0,
                                         created_by=self.agent('voisin', school=self.other))
        self.assertEqual(self.client.post(page, dict(
            action='save_subjects', ecole=self.institute.pk, matiere=foreign.pk, type='generale')).status_code, 404)

    def test_isolation_rights_and_menu(self):
        track = self.track(institute=self.other, nom='ZZ Secret')
        self.assertEqual(self.client.get(url('filiere', track.pk)).status_code, 404)
        self.assertEqual(self.client.get(url('filieres'), {'modifier': track.pk}).status_code, 404)
        self.assertNotContains(self.client.get(url('filieres')), 'ZZ Secret')
        self.assertContains(self.client.get(url('classes')), url('filieres'))
        self.client.force_login(self.agent('secretariat', 'secretaire'))
        self.assertEqual(self.client.get(url('filieres')).status_code, 403)
        self.assertEqual(self.client.get(url('stages')).status_code, 200)
        self.client.force_login(self.agent('prof', 'teacher'))
        self.assertEqual(self.client.get(url('stages')).status_code, 403)
        self.client.force_login(self.user)
        self.config.types_enseignement = ['secondaire']
        self.config.save()
        self.assertNotContains(self.client.get(url('classes')), url('stages'))
        self.assertContains(self.client.get(url('stages')), 'n’a déclaré')


class LevelTreatmentTests(TechnicalCase):
    def rate(self, level, **values):
        data = dict(academic_session=self.session.pk, level=level, assignment_status='unassigned', status='active',
                    valid_from=timezone.localdate().isoformat(), registration_fee=15000, tuition_fee=90000)
        return self.client.post(url('fee_schedule_create'), {**data, **values})

    def test_rates_do_not_mix(self):
        self.track()
        couture, general = self.pupil('Couturière', 'CAP 1 Couture A'), self.pupil('Littéraire', '2nde A B')
        shared = self.pupil('Tertiaire', '2nde AB A')
        for level in ('CAP 1 Couture', '2nde AB', '2ndeA'):
            self.assertEqual(self.rate(level).status_code, 302, level)
        self.assertEqual(self.rate('CAP 1 Inconnu').status_code, 200)
        self.assertEqual(student_terms(couture)[0], 'CAP 1 Couture')
        self.assertEqual(student_terms(shared)[0], '2nde AB')
        self.assertEqual(student_terms(general)[0], '2ndeA')
        for level, name, others in [('CAP 1 Couture', 'Couturière', ('Littéraire', 'Tertiaire')),
                                    ('2nde AB', 'Tertiaire', ('Littéraire', 'Couturière'))]:
            page = self.client.get(url('fee_schedule_issue', FeeSchedule.objects.get(level=level).pk))
            self.assertContains(page, name)
            for other in others:
                self.assertNotContains(page, other)
        self.assertContains(self.client.get(url('fee_schedule_list')), 'CAP 1 Couture')
        self.assertContains(self.client.get(url('fee_schedule_list'), {'q': 'cap 1 couture'}), 'Tarifs enregistrés · 1')
        self.assertNotIn('CAP 1 Couture', dict(fee_levels(self.other)))

    def test_statistics_and_bulletins(self):
        self.track()
        self.pupil('Une', 'CAP 1 Couture A')
        self.pupil('Deux', 'CAP 2 Couture A')
        self.pupil('Trois', '1ère F2 A')
        page = self.client.get(url('statistiques_hub'), {'tab': 'niveau_statut'})
        self.assertEqual([row['label'] for row in page.context['niveau_rows']],
                         ['6ème', '1ère F2', 'CAP 1 Couture', 'CAP 2 Couture'])
        self.assertTrue(in_cycle(self.institute, 'CAP 1 Couture A', 'pro'))
        self.assertFalse(in_cycle(self.institute, 'CAP 1 Couture A', '9'))
        self.assertTrue(in_cycle(self.institute, 'CAP 2 Couture A', '9'))
        self.assertTrue(in_cycle(self.institute, '1ère F2 A', '2'))
        self.assertFalse(in_cycle(self.institute, 'CAP 1 Couture A', '1'))

    def test_pages_open(self):
        self.track()
        self.pupil('Une', 'CAP 1 Couture A')
        self.pupil('Trois', 'Tle F2 A')
        for name in ('classes', 'class_capacity', 'subject_coefficients', 'impressions_hub', 'fee_schedule_list',
                     'fee_schedule_create', 'reinscription_admin', 'reinscription_collective', 'modif_inscription',
                     'nouveaux_affectes', 'import_assigned', 'transferts_eleves', 'excel_students', 'controle_desps',
                     'recherche_globale', 'notes_hub', 'fiches_examens', 'filieres', 'stages', 'configuration'):
            self.assertEqual(self.client.get(url(name)).status_code, 200, name)


class PassageTests(TechnicalCase):
    def setUp(self):
        super().setUp()
        self.old = AcademicSession.objects.create(year=2024, created_by=self.user)

    def result(self, room, mga, decision, **values):
        pupil = self.pupil(f'Passage {room}', room, self.old)
        level, serie = normalize_level_and_serie(room)
        AnnualAcademicResult.objects.create(**{**dict(
            institute=self.institute, student=pupil, academic_session=self.old, level_code=level, serie=serie,
            mga=Decimal(mga), council_decision=decision, council_closed=True, validation_status='validated'), **values})
        return pupil

    def evaluate(self, pupil):
        return evaluate_student_reenrollment(pupil, self.institute, target_session=self.session, previous_session=self.old)

    def room(self, *names):
        for number, name in enumerate(names):
            Department.objects.create(name=name, short_name='R', code=700 + number, institute=self.institute,
                                      created_by=self.user)

    def test_school_threshold_and_same_speciality(self):
        self.track(seuil=Decimal('12'), annees=3)
        self.track(sigle='Froid', nom='Froid')
        self.room('CAP 2 Couture A', 'CAP 2 Froid A', '5ème A')
        ev = self.evaluate(self.result('CAP 1 Couture A', '12.50', 'admis'))
        self.assertTrue(ev.can_reenroll, ev.blocking_reason)
        self.assertEqual([c['department'].name for c in ev.compatible_departments], ['CAP 2 Couture A'])
        enrollment, _, _ = execute_reenrollment(
            ev.student, self.institute, ev.compatible_departments[0]['department'], self.user,
            target_session=self.session, previous_session=self.old)
        self.assertEqual((enrollment.level, enrollment.previous_level), ('CAP2', 'CAP1'))
        self.assertEqual(enrollment.get_level_display(), 'CAP 2')
        # 11 de moyenne : sous le seuil saisi, même si le général passe à 10.
        ev = self.evaluate(self.result('CAP 1 Couture B', '11', 'redoublant'))
        self.assertEqual(ev.status_badge, 'REDOUBLANT')
        self.assertEqual(ev.authorized_level, 'CAP 1')

    def test_no_threshold_needs_the_council(self):
        self.track()
        self.room('CAP 2 Couture A')
        ev = self.evaluate(self.result('CAP 1 Couture A', '15', 'en_attente'))
        self.assertEqual(ev.blocking_code, 'COUNCIL_DECISION_REQUIRED')
        self.assertTrue(self.evaluate(self.result('CAP 1 Couture B', '9', 'admis')).can_reenroll)

    def test_end_and_unknown_length(self):
        self.track()
        self.assertEqual(self.evaluate(self.result('CAP 2 Couture A', '9', 'admis')).blocking_code, 'END_OF_CYCLE')
        self.assertEqual(self.evaluate(self.result('BEP 1 Bois A', '14', 'admis')).blocking_code, 'TRACK_LENGTH_UNKNOWN')

    def test_technical_second_leads_to_declared_series(self):
        self.track(diplome='BAC', sigle='F1', serie_2nde='T1', annees=3, seuil=10)
        self.room('1ère F1 A', '1ère C A', '1ère F2 A')
        ev = self.evaluate(self.result('2nde T1 A', '11', 'admis'))
        self.assertEqual([c['department'].name for c in ev.compatible_departments], ['1ère F1 A'])
        ev = self.evaluate(self.result('2nde F2 A', '11', 'admis'))
        self.assertEqual([c['department'].name for c in ev.compatible_departments], ['1ère F2 A'])

    def test_sync_never_invents_a_decision(self):
        self.track()
        self.pupil('Sync', 'CAP 1 Couture A', self.old)
        compute_and_sync_annual_results(self.institute, self.old, self.user, publish=True)
        row = AnnualAcademicResult.objects.get(student__registration_number='SYNC')
        self.assertEqual((row.level_code, row.serie, row.council_decision), ('CAP 1', 'Couture', 'en_attente'))
        self.assertFalse(row.council_closed)


class StageTests(TechnicalCase):
    def setUp(self):
        super().setUp()
        self.pupil_ = self.pupil('Stagiaire', 'CAP 1 Couture A')
        self.today = timezone.localdate()
        self.data = dict(action='create_stage', ecole=self.institute.pk, student=self.pupil_.pk, entreprise='Atelier & Fils',
                         tuteur='Yao Marc', debut=(self.today - timedelta(days=30)).isoformat(),
                         fin=(self.today - timedelta(days=1)).isoformat(), note='15.5', appreciation='Sérieuse')

    def post(self, **values):
        return self.client.post(url('stages'), {**self.data, **values})

    def test_life_of_a_stage(self):
        self.assertEqual(self.post().status_code, 302)
        stage = Stage.objects.get()
        self.assertEqual((stage.classe, stage.ac_session), ('CAP 1 Couture A', self.session))
        self.assertContains(self.client.get(url('stages')), 'Atelier &amp; Fils')
        pdf = self.client.get(url('print_stage', stage.pk))
        self.assertEqual(pdf['Content-Type'], 'application/pdf')
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertIn('debut', self.post().context['form'].errors)
        self.assertEqual(self.post(action='edit_stage', stage=stage.pk, tuteur='Autre').status_code, 302)
        stage.refresh_from_db()
        self.assertEqual(stage.tuteur, 'Autre')
        self.client.post(url('stages'), dict(action='delete_stage', ecole=self.institute.pk, stage=stage.pk))
        self.assertFalse(Stage.objects.exists())

    def test_rules(self):
        future = (self.today + timedelta(days=20)).isoformat()
        self.assertIn('note', self.post(fin=future).context['form'].errors)
        self.assertIn('note', self.post(note='21').context['form'].errors)
        self.assertIn('fin', self.post(fin=date(2000, 1, 1).isoformat()).context['form'].errors)
        self.assertIn('student', self.post(student=self.foreign.pk).context['form'].errors)
        self.assertIn('student', self.post(student=self.student.pk).context['form'].errors)
        self.assertEqual(self.post(fin=future, note='').status_code, 302)
        self.assertRedirects(self.client.get(url('print_stage', Stage.objects.get().pk)), url('stages'))

    def test_isolation_and_grades(self):
        abroad = Stage.objects.create(
            institute=self.other, student=self.foreign, classe='X', ac_session=self.session, entreprise='ZZ Secret',
            tuteur='T', debut=date(2025, 1, 1), fin=date(2025, 1, 2))
        self.assertEqual(self.client.get(url('print_stage', abroad.pk)).status_code, 404)
        self.assertEqual(self.client.get(url('stages'), {'modifier': abroad.pk}).status_code, 404)
        self.assertEqual(self.post(action='delete_stage', stage=abroad.pk).status_code, 404)
        self.assertNotContains(self.client.get(url('stages')), 'ZZ Secret')
        self.client.force_login(self.agent('secretariat', 'secretaire'))
        self.assertEqual(self.post().status_code, 302)
        self.assertIsNone(Stage.objects.get(institute=self.institute).note)
        reader = self.agent('sansimpression', 'academic_officer', allowed_modules=['inscription', 'notes'], can_print=False)
        self.client.force_login(reader)
        self.assertEqual(self.client.get(url('print_stage', Stage.objects.get(institute=self.institute).pk)).status_code, 403)
