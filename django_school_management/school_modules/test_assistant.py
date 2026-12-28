"""Assistant « À traiter » : nombres exacts, droits, cloisonnement, seuils et nombre de requêtes borné."""
from datetime import date, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester, Subject
from django_school_management.result.models import Result, SubjectGroup
from django_school_management.students.models import AdmissionStudent, Student

from .assistant import Assistant
from .assistant_models import AssistantSettings
from .finance_lists import previous_balances
from .models import (
    CahierDeTexteEntry, CashRegisterSession, ClassCapacity, DailyAttendance, DevoirMaison, EvaluationMark, FeeInvoice,
    GradeDeadline, LevelCoefficient, PreviousYearBalance, ReenrollmentDerogation, SchoolModuleSettings,
    StudentConductAbsence, StudentExtendedProfile, StudentTransferRequest, TeacherAssignment, TimetableSlot,
    TuitionPayment, UserMenuPermission,
)
from .test_logique_scolarite import ScolariteCase
from .test_modules_ecole import url
from .secondaire import provisional
from .views_monecole import _school_averages
from .workspace import Workspace

TODAY = date(2027, 1, 20)  # un mercredi


class AssistantCase(ScolariteCase):
    def setUp(self):
        super().setUp()
        clock = patch('django.utils.timezone.localdate', return_value=TODAY)
        clock.start()
        self.addCleanup(clock.stop)
        self.session.year = 2026
        self.session.save()
        for school in (self.institute, self.other):
            school.current_session = self.session
            school.save()
        self.second = Semester.objects.create(number=2, created_by=self.user)
        self.group = SubjectGroup.objects.create(department=self.department, semester=self.semester)
        self.group.subjects.add(self.subject)
        self.first_term = GradeDeadline.objects.create(
            institute=self.institute, trimestre=1, start_date=date(2026, 9, 14), end_date=date(2026, 12, 4),
            entry_deadline=date(2026, 12, 4), is_locked=True)

    def space(self, user=None):
        request = RequestFactory().get('/')
        request.user, request.session = user or self.user, {}
        return Workspace(request)

    def found(self, user=None, term=None):
        return {alert.key: alert for alert in Assistant(self.space(user)).alerts(term)}

    def professor(self, **assignment):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        if assignment:
            TeacherAssignment.objects.create(teacher=self.teacher, **assignment)
        return self.other_user

    def grade(self, student, value, term=None, subject=None):
        return Result.objects.create(student=student, semester=term or self.semester, subject=subject or self.subject,
                                     theory_marks=value)


class SchoolFileTests(AssistantCase):
    def test_counts_match_the_lists(self):
        for index in range(3):
            self.pupil(f'Sans Matricule {index}')
        Student.objects.filter(admission_student__name='Sans Matricule 0').update(guardian_mobile='')
        AdmissionStudent.objects.filter(name='Sans Matricule 0').update(guardian_mobile_number='')
        found = self.found()
        self.assertEqual({key: found[key].count for key in ('matricule', 'photo', 'naissance', 'contact')},
                         {'matricule': 3, 'photo': 4, 'naissance': 4, 'contact': 1})
        for key in ('matricule', 'photo', 'naissance', 'contact'):
            self.assertEqual(found[key].rows().count(), found[key].count)
        page = self.client.get(found['matricule'].url)
        self.assertEqual(len(page.context['students']), 3)
        StudentExtendedProfile.objects.create(student=found['contact'].rows()[0], contact_mere='0701020304')
        self.assertNotIn('contact', self.found())

    def test_duplicates_need_same_name_and_birth_date(self):
        born = date(2014, 2, 1)
        for name, birth in (('Yao Marc', born), ('YAO MARC ', born), ('Yao Marc', date(2013, 1, 1)), ('Yao Paul', born)):
            person = self.pupil(name).admission_student
            person.date_of_birth = birth
            person.save()
        alert = self.found()['doublons']
        self.assertEqual((alert.count, len(alert.rows())), (2, 2))
        self.assertContains(self.client.get(alert.detail), 'né(e) le 01/02/2014', count=2)

    def test_birth_date_is_completed_once_and_only_in_own_school(self):
        path = url('a_traiter')
        self.client.post(path, dict(action='naissance', eleve=self.student.pk, naissance='2014-02-01'))
        self.admission_student.refresh_from_db()
        self.assertEqual(self.admission_student.date_of_birth, date(2014, 2, 1))
        self.client.post(path, dict(action='naissance', eleve=self.student.pk, naissance='2012-02-01'))
        self.admission_student.refresh_from_db()
        self.assertEqual(self.admission_student.date_of_birth, date(2014, 2, 1))
        other = self.pupil('Futur')
        self.client.post(path, dict(action='naissance', eleve=other.pk, naissance='2030-02-01'))
        other.admission_student.refresh_from_db()
        self.assertIsNone(other.admission_student.date_of_birth)
        refused = self.client.post(path, dict(action='naissance', eleve=self.foreign.pk, naissance='2014-02-01'))
        self.assertEqual(refused.status_code, 404)

    def test_capacity_and_pending_requests(self):
        ClassCapacity.objects.create(department=self.department, ac_session=None, max_students=1)
        self.assertNotIn('effectif', self.found())
        self.pupil('De Trop')
        self.assertIn('2 élèves pour 1 places', self.found()['effectif'].reason)
        ClassCapacity.objects.create(department=self.department, ac_session=self.session, max_students=2)
        self.assertNotIn('effectif', self.found())

        StudentTransferRequest.objects.create(student=self.foreign, from_institute=self.other, to_institute=self.institute)
        StudentTransferRequest.objects.create(student=self.student, from_institute=self.institute, to_institute=self.other)
        ReenrollmentDerogation.objects.create(
            institute=self.institute, student=self.student, from_session=self.session, to_session=self.session,
            from_level='6ème', requested_level='5ème', reason='R', official_reference='N1')
        AdmissionStudent.objects.create(
            name='Admis', email='a@x.test', guardian_mobile_number='1', mobile_number='1', admitted=True, paid=True,
            department_choice=self.department, choosen_department=self.department)
        self.enrollment(status='submitted', full_name='Dossier Soumis')
        found = self.found()
        for key in ('transferts', 'derogations', 'admissions', 'dossiers'):
            self.assertEqual(found[key].count, 1, key)
            self.assertEqual(self.client.get(found[key].url).status_code, 200, key)
        self.assertContains(self.client.get(found['dossiers'].url), 'Dossier Soumis')


class TeachingTests(AssistantCase):
    def test_missing_teacher_and_coefficient(self):
        found = self.found()
        self.assertEqual((found['professeurs'].count, found['coefficients'].count), (1, 1))
        self.assertContains(self.client.get(found['professeurs'].url), '6ème A · Mathématiques')
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        LevelCoefficient.objects.create(institute=self.institute, level='6ème', subject=self.subject, coefficient=4)
        found = self.found()
        self.assertNotIn('professeurs', found)
        self.assertNotIn('coefficients', found)
        self.group.subjects.clear()
        self.assertEqual(self.found()['programme'].count, 1)

    def homework(self, days, kind='devoir_surveille', **extra):
        values = dict(department=self.department, subject=self.subject, teacher=self.teacher, title=f'D{days}{kind}',
                      instructions='I', devoir_type=kind, due_date=TODAY - timedelta(days=days))
        return DevoirMaison.objects.create(**{**values, **extra})

    def test_homework_states_follow_the_guide(self):
        late = self.homework(16)
        self.homework(15)
        self.homework(-2)
        self.homework(30, 'devoir_maison')
        marked = self.homework(20)
        self.homework(16, department=self.foreign_department, teacher=None)
        result = self.grade(self.student, 12)
        EvaluationMark.objects.create(result=result, evaluated_on=marked.due_date, scale=20, score=12)
        alert = self.found()['devoirs']
        self.assertEqual((alert.count, list(alert.rows())), (1, [late]))
        grid = self.client.get(self.client.get(alert.url).context['lines'][0]['url'])
        self.assertEqual(grid.context['sheet']['date'], late.due_date.isoformat())
        page = self.client.get(url('devoirs_notifications'))
        self.assertEqual({row.title: row.etat for row in page.context['page_obj']}, {
            'D16devoir_surveille': 'non-rendu', 'D15devoir_surveille': 'effectue', 'D-2devoir_surveille': 'a-venir',
            'D30devoir_maison': 'effectue', 'D20devoir_surveille': 'rendu'})
        page = self.client.get(url('devoirs_notifications'), {'etat': 'non-rendu'})
        self.assertEqual(list(page.context['page_obj']), [late])
        AssistantSettings.objects.create(institute=self.institute, delai_notes=40)
        self.assertNotIn('devoirs', self.found())
        AssistantSettings.objects.all().delete()
        SchoolModuleSettings.objects.create(institute=self.institute, saisie_mode='moyennes')
        self.assertNotIn('devoirs', self.found())

    def test_missing_marks_before_the_deadline(self):
        SubjectGroup.objects.create(department=self.department, semester=self.second).subjects.add(self.subject)
        term = GradeDeadline.objects.create(
            institute=self.institute, trimestre=2, start_date=date(2026, 12, 7), end_date=date(2027, 3, 12),
            entry_deadline=TODAY + timedelta(days=15))
        self.pupil('Second')
        self.assertNotIn('moyennes-2', self.found())
        term.entry_deadline = TODAY + timedelta(days=14)
        term.save()
        alert = self.found()['moyennes-2']
        self.assertEqual((alert.count, alert.level, alert.due), (1, 'important', term.entry_deadline))
        self.assertIn('2 moyennes manquantes', alert.reason)
        self.grade(self.student, 0, self.second)
        alert = self.found()['moyennes-2']
        self.assertIn('1 moyenne manquante', alert.reason)
        listing = self.client.get(alert.rows()[0]['url'])
        self.assertEqual([s.admission_student.name for s in listing.context['ungraded_students']], ['Second'])
        term.entry_deadline = TODAY - timedelta(days=1)
        term.save()
        self.assertEqual(self.found()['moyennes-2'].level, 'urgent')
        term.is_locked = True
        term.save()
        self.assertNotIn('moyennes-2', self.found())

    def test_second_language_counts_only_its_pupils(self):
        self.first_term.is_locked = False
        self.first_term.save()
        self.group.subjects.clear()
        spanish = Subject.objects.create(name='Espagnol', subject_code=911, theory_marks=20, practical_marks=0,
                                         created_by=self.user)
        self.group.subjects.add(spanish)
        self.assertNotIn('moyennes-1', self.found())
        StudentExtendedProfile.objects.create(student=self.student, lv2='Espagnol')
        self.pupil('Germaniste')
        self.assertIn('1 moyenne manquante', self.found()['moyennes-1'].reason)

    def test_calls_ignore_days_without_activity(self):
        other = Department.objects.create(name='5ème A', short_name='5A', code=501, institute=self.institute)
        pupil = self.pupil('Autre Classe', other)
        self.assertNotIn('appels', self.found())
        DailyAttendance.objects.create(institute=self.institute, department=other, student=pupil, day=TODAY, status='present')
        CahierDeTexteEntry.objects.create(department=other, subject=self.subject, title='S', lesson_content='C',
                                          session_date=TODAY - timedelta(days=1))
        DailyAttendance.objects.create(institute=self.other, department=self.foreign_department, student=self.foreign,
                                       day=TODAY - timedelta(days=2), status='present')
        alert = self.found()['appels']
        self.assertEqual({row['title'] for row in alert.rows()},
                         {'6ème A · 20/01/2027', '6ème A · 19/01/2027', '5ème A · 19/01/2027'})
        self.assertIn('Dont 1 aujourd’hui', alert.reason)
        self.assertEqual(self.client.get(alert.rows()[0]['url']).context['department'], self.department)
        TimetableSlot.objects.create(department=self.department, subject=self.subject, day_of_week=5,
                                     start_time=time(8), end_time=time(9))
        self.assertEqual([row['title'] for row in self.found()['appels'].rows()], ['5ème A · 19/01/2027'])

    def test_closing_is_a_reminder(self):
        self.first_term.is_locked = False
        self.first_term.end_date = TODAY - timedelta(days=29)
        self.first_term.save()
        self.assertEqual(self.found()['cloture-1'].level, 'prevoir')
        self.first_term.end_date = TODAY - timedelta(days=30)
        self.first_term.save()
        self.assertEqual(self.found()['cloture-1'].level, 'urgent')
        self.first_term.refresh_from_db()
        self.assertFalse(self.first_term.is_locked)
        self.assertNotIn('cloture-1', self.found(self.professor(subject=self.subject, department=self.department)))


class FollowUpTests(AssistantCase):
    def setUp(self):
        super().setUp()
        self.first_term.is_locked = False
        self.first_term.save()
        GradeDeadline.objects.create(institute=self.institute, trimestre=2, start_date=date(2026, 12, 7),
                                     end_date=TODAY - timedelta(days=1), is_locked=True)
        self.french = Subject.objects.create(name='Français', subject_code=912, theory_marks=20, practical_marks=0,
                                             created_by=self.user)
        LevelCoefficient.objects.create(institute=self.institute, level='6ème', subject=self.subject, coefficient=3)

    def watch(self, user=None, term=None):
        alert = self.found(user, term).get('suivi')
        return {line['title']: line['reasons'] for line in alert.lines(alert.rows())} if alert else {}

    def test_reasons_and_same_average_as_the_bulletin(self):
        good, falling = self.pupil('Bon Élève'), self.pupil('En Baisse')
        for student, marks in ((self.student, (12, 8, 8, 9)), (good, (14, 14, 13, 13)), (falling, (17, 15, 13, 12))):
            for value, (term, subject) in zip(marks, (
                    (self.semester, self.subject), (self.semester, self.french),
                    (self.second, self.subject), (self.second, self.french))):
                self.grade(student, value, term, subject)
        StudentConductAbsence.objects.create(student=self.student, trimestre=2, month_label='2027-01', absence_hours=9)
        StudentConductAbsence.objects.create(student=self.student, trimestre=2, month_label='2026-12', absence_hours=5)
        StudentConductAbsence.objects.create(student=good, trimestre=2, month_label='2026-01', absence_hours=50)
        self.assertEqual(self.watch(), {
            'Koné Awa': 'moyenne 8,25 ; −2,75 points ; 14 h d’absence', 'En Baisse': 'moyenne 12,75 ; −3,75 points'})
        assistant = Assistant(self.space())
        averages = assistant.averages([1, 2])
        self.assertEqual(averages[self.student.pk], {1: Decimal('11.00'), 2: Decimal('8.25')})
        official = _school_averages(self.space(), self.space().current_students)
        for pk, terms in averages.items():
            self.assertEqual(float(provisional([terms.get(n) for n in (1, 2, 3)], (1, 2, 2))), official[pk])  # circulaire n° 3027
        # Seuils propres à l'école.
        self.client.post(url('a_traiter'), dict(
            action='seuils', moyenne='8', baisse='3', heures_absence=20, jours_absence=5, preavis_notes=14,
            delai_notes=15, rappel_cloture=30))
        self.assertEqual(self.watch(), {'En Baisse': 'moyenne 12,75 ; −3,75 points'})
        self.client.post(url('a_traiter'), dict(action='defaut'))
        self.assertFalse(AssistantSettings.objects.exists())

    def test_conduct_counts_like_the_bulletin(self):
        self.grade(self.student, 9, self.second)
        self.assertEqual(self.watch(), {'Koné Awa': 'moyenne 9'})
        SchoolModuleSettings.objects.create(institute=self.institute, include_conduite_in_average=True)
        StudentConductAbsence.objects.create(student=self.student, trimestre=2, month_label='2027-01', conduct_score=18)
        self.assertEqual(self.watch(), {})

    def test_unexcused_days_and_unfinished_term(self):
        for days in range(5):
            DailyAttendance.objects.create(institute=self.institute, department=self.department, student=self.student,
                                           day=date(2027, 1, 4) + timedelta(days=days), status='absent')
        self.grade(self.student, 15, self.second)
        self.assertEqual(self.watch(), {'Koné Awa': '5 jours d’absence non justifiée à l’appel'})
        GradeDeadline.objects.filter(trimestre=2).update(is_locked=False, end_date=TODAY + timedelta(days=20))
        self.assertIn('2e trimestre (provisoire)', self.found()['suivi'].reason)
        self.grade(self.student, 15)
        self.assertNotIn('suivi', self.found())  # le trimestre terminé sert de référence

    def test_names_reserved_to_management_and_own_teachers(self):
        fifth = Department.objects.create(name='5ème A', short_name='5A', code=501, institute=self.institute)
        outside = self.pupil('Hors Classe', fifth)
        for student in (self.student, outside):
            self.grade(student, 5, self.second)
            self.grade(student, 10, self.second, self.french)
        self.assertEqual(set(self.watch()), {'Koné Awa', 'Hors Classe'})
        teacher = self.professor(subject=self.subject, department=self.department)
        self.assertEqual(self.watch(teacher), {'Koné Awa': 'moyenne dans vos matières 5'})
        self.client.force_login(teacher)
        page = self.client.get(url('a_traiter'), {'regle': 'suivi'})
        self.assertContains(page, 'Koné Awa')
        self.assertNotContains(page, 'Hors Classe')
        for role in ('academic_officer', 'educateur', 'secretaire', 'accountant'):
            self.client.force_login(self.agent('r_' + role, role))
            page = self.client.get(url('a_traiter'), {'regle': 'suivi'})
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, 'Koné Awa')
            self.assertNotIn('suivi', self.found(self.agent('x_' + role, role)))


class FinanceAndRightsTests(AssistantCase):
    def invoice(self, number, days, student=None):
        return FeeInvoice.objects.create(
            institute=self.institute, student=student or self.student, invoice_number=number, invoice_type='tuition',
            due_date=TODAY - timedelta(days=days), total_amount=10000, status='issued',
            issue_date=TODAY - timedelta(days=40))

    def test_finance(self):
        self.invoice('F1', 3)
        self.invoice('F2', -3)
        old = AcademicSession.objects.create(year=2024, created_by=self.user)
        PreviousYearBalance.objects.create(institute=self.institute, student=self.student, ac_session=old, due=20000,
                                           reduction=5000)
        PreviousYearBalance.objects.create(institute=self.other, student=self.foreign, ac_session=old, due=9)
        for number, amount in (('A', 4000), ('B', 1000)):
            TuitionPayment.objects.create(student=self.student, amount=amount, receipt_number=number, ac_session=old)
        for moment in (TODAY, TODAY - timedelta(days=1)):
            CashRegisterSession.objects.create(institute=self.institute, session_date=moment, opened_by=self.user)
        user = self.agent('compta', 'accountant')
        found = self.found(user)
        self.assertEqual(set(found), {'factures', 'caisses', 'reliquats'})
        self.assertEqual([found[key].count for key in ('factures', 'caisses', 'reliquats')], [1, 1, 1])
        self.assertIn('10\u202f000 FCFA', found['reliquats'].reason)
        self.assertEqual(sum(row[4] for row in previous_balances(self.space(user))), 10000)
        TuitionPayment.objects.create(student=self.student, amount=10000, receipt_number='C', ac_session=old)
        self.assertNotIn('reliquats', self.found(user))
        UserMenuPermission.objects.create(user=user, institute=self.institute, menu_item='caisse', granted=False)
        self.assertEqual(set(self.found(user)), {'factures'})

    def test_every_role_sees_only_reachable_links(self):
        self.invoice('F1', 3)
        self.professor(subject=self.subject, department=self.department)
        self.pupil('Sans Matricule')
        self.first_term.is_locked = False
        self.first_term.save()
        users = [self.user, self.other_user] + [self.agent('u_' + role, role) for role in (
            'director', 'academic_officer', 'secretaire', 'accountant', 'econome', 'educateur', 'directeur_etudes')]
        for user in users:
            self.client.force_login(user)
            page = self.client.get(url('a_traiter'))
            self.assertEqual(page.status_code, 200, user)
            for alert in page.context['alerts']:
                for address in filter(None, (alert.url, alert.detail)):
                    answer = self.client.get(address)
                    self.assertEqual(answer.status_code, 200, (user, address))
                for line in (answer.context.get('lines') or [])[:3] if alert.detail else ():
                    self.assertEqual(self.client.get(line['url']).status_code, 200, (user, line['url']))
        self.assertEqual({a.domain for a in self.found(users[5]).values()}, {'finances'})
        self.client.force_login(self.agent('eleve', 'student'))
        self.assertEqual(self.client.get(url('a_traiter')).status_code, 403)
        self.assertNotContains(self.client.get('/dashboard/'), 'id="aTraiter"')

    def test_another_school_sees_nothing(self):
        self.pupil('Sans Matricule')
        self.invoice('F1', 3)
        head = self.agent('voisin', 'admin', self.other)
        self.client.force_login(head)
        for query in ({}, {'regle': 'matricule'}, {'regle': 'naissance'}, {'regle': 'suivi'}):
            page = self.client.get(url('a_traiter'), query)
            self.assertNotContains(page, 'Koné Awa')
            self.assertNotContains(page, 'Sans Matricule<')
        self.assertNotIn('factures', self.found(head))

    def test_settings_need_the_right_and_valid_values(self):
        data = dict(action='seuils', moyenne='25', baisse='2', heures_absence=10, jours_absence=5, preavis_notes=14,
                    delai_notes=15, rappel_cloture=30)
        self.assertTrue(self.client.post(url('a_traiter'), data).context['form'].errors)
        self.client.force_login(self.agent('clerc', 'secretaire'))
        self.assertEqual(self.client.post(url('a_traiter'), dict(data, moyenne='9')).status_code, 403)
        self.assertFalse(AssistantSettings.objects.exists())

    def test_order_and_filters(self):
        self.first_term.is_locked = False
        self.first_term.save()
        page = self.client.get(url('a_traiter'))
        ranks = [('urgent', 'important', 'prevoir').index(a.level) for a in page.context['alerts']]
        self.assertEqual(ranks, sorted(ranks))
        self.assertIn(0, ranks)
        page = self.client.get(url('a_traiter'), {'domaine': 'scolarite', 'gravite': 'important'})
        self.assertEqual({(a.domain, a.level) for a in page.context['alerts']}, {('scolarite', 'important')})
        self.assertContains(self.client.get('/dashboard/'), 'id="aTraiter"')

    def test_queries_do_not_grow_with_pupils(self):
        self.first_term.is_locked = False
        self.first_term.save()
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        self.invoice('F0', 3)

        def fill(start, stop):
            for index in range(start, stop):
                student = self.pupil(f'Élève {index}')
                self.grade(student, 5)
                self.invoice(f'F{index}', 3, student)
                DailyAttendance.objects.create(institute=self.institute, department=self.department, student=student,
                                               day=TODAY - timedelta(days=1), status='absent')
        fill(1, 3)
        with CaptureQueriesContext(connection) as small:
            before = self.found()
        fill(3, 30)
        with self.assertNumQueries(len(small)):
            after = self.found()
        self.assertEqual((before['suivi'].count, after['suivi'].count), (2, 29))
        # Lectures constantes : une à trois par rubrique, quel que soit le nombre d'élèves.
        self.assertLessEqual(len(small), 65)
        for path in ('/dashboard/', url('a_traiter') + '?regle=suivi'):
            self.client.get(path)
            with CaptureQueriesContext(connection) as large:
                self.client.get(path)
            self.assertLessEqual(len(large), 90, path)
