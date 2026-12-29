"""Parcours de l'enseignant : ses classes, ses matières, rien de plus, et aucune saisie perdue."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from django_school_management.academics.models import Department
from django_school_management.accounts.models import User
from django_school_management.result.models import Result
from django_school_management.teachers.models import Teacher

from .models import (CahierDeTexteEntry, DailyAttendance, DeletedGradeLog, DevoirMaison, EvaluationMark, GradeDeadline,
                     SchoolInvitation, TeacherAssignment, TeacherGradeDeadline, TimetableSlot, UserSchoolMembership)
from .personnel_models import StaffDay
from .presence_models import AccessCard
from .test_logique_notes import NotesCase
from .test_modules_ecole import url
from .test_primaire import PrimaryCase


class TeacherCase(NotesCase):
    def setUp(self):
        super().setUp()
        self.institute.current_session = self.session
        self.institute.save()
        self.second = self.pupil('Bamba Issa', number='X2')
        self.teach()
        self.day = f'{self.session.year}-10-05'

    def colleague(self, code='ENS-900', name='Diallo Moussa'):
        return Teacher.objects.create(employee_id=code, name=name, institute=self.institute,
                                      designation=self.teacher.designation, created_by=self.user)

    def said(self, response):
        return ' '.join(str(m) for m in response.context['messages'])


class EvaluationGridTests(TeacherCase):
    def setUp(self):
        super().setUp()
        self.data = dict(tab='evaluations', department=self.department.pk, semester=self.semester.pk,
                         subject=self.subject.pk, scale=20, date=self.day)
        self.first, self.other_key = f'mark_{self.student.pk}', f'mark_{self.second.pk}'

    def revision(self, **changes):
        return self.client.get(url('notes_hub'), {**self.data, **changes}).context['sheet']['revision']

    def save(self, revision=None, **values):
        changes = {k: values.pop(k) for k in list(values) if k in self.data}
        return self.client.post(url('notes_hub'), {
            **self.data, **changes, 'action': 'save_evaluation', 'revision': revision or self.revision(**changes), **values},
            follow=True)

    def values(self, page):
        return {row['student'].pk: row['value'] for row in page.context['sheet']['rows']}

    def test_typed_marks_survive_every_refusal(self):
        typed = {self.first: '12,5', self.other_key: '7'}
        expected = {self.student.pk: '12,5', self.second.pk: '7'}
        old = self.revision()
        self.save(**{self.first: '9'})
        page = self.save(old, **typed)
        self.assertContains(page, 'La grille a changé')
        self.assertEqual(self.values(page), expected)
        GradeDeadline.objects.update_or_create(trimestre=1, institute=self.institute, defaults=dict(
            start_date=date(self.session.year, 11, 1), end_date=date(self.session.year, 12, 20)))
        page = self.save(**typed)
        self.assertContains(page, 'hors du trimestre')
        self.assertEqual(self.values(page), expected)
        GradeDeadline.objects.filter(institute=self.institute).update(is_locked=True)
        page = self.save(**typed)
        self.assertContains(page, 'verrouillée')
        self.assertEqual(self.values(page), expected)
        self.assertEqual(EvaluationMark.objects.get().score, 9)

    def test_wrong_date_is_told_before_typing(self):
        GradeDeadline.objects.update_or_create(trimestre=1, institute=self.institute, defaults=dict(
            start_date=date(self.session.year, 11, 1), end_date=date(self.session.year, 12, 20)))
        page = self.client.get(url('notes_hub'), self.data)
        self.assertContains(page, 'hors du trimestre')
        self.assertNotContains(page, 'Enregistrer les notes')
        future = (timezone.localdate() + timedelta(days=3)).isoformat()
        self.assertContains(self.client.get(url('notes_hub'), {**self.data, 'date': future}), 'ne peut pas être future')

    def test_wrong_mark_can_be_removed_after_confirmation(self):
        self.save(**{self.first: '9', self.other_key: '11'})
        self.save(scale=10, **{self.first: '8'})
        page = self.save(**{self.first: '', self.other_key: '11'})
        self.assertContains(page, 'Confirmez leur retrait')
        self.assertContains(page, 'name="retirer"')
        self.assertEqual(EvaluationMark.objects.count(), 3)
        self.assertContains(self.save(retirer='on', **{self.first: '', self.other_key: '11'}), '1 note(s) retirée(s)')
        self.assertEqual(Result.objects.get(student=self.student).scale_record.normalized_20, Decimal('16'))
        self.assertIn(f'[École {self.institute.pk}]', DeletedGradeLog.objects.get().reason)
        # Dernière note retirée : l'élève redevient « sans note », pas zéro.
        self.save(retirer='on', **{self.first: '9', self.other_key: ''})
        self.assertFalse(Result.objects.filter(student=self.second).exists())

    def test_blank_new_mark_is_not_a_zero_and_absence_is_shown(self):
        DailyAttendance.objects.create(institute=self.institute, department=self.department, student=self.second,
                                       day=self.day, status='absent')
        self.assertContains(self.client.get(url('notes_hub'), self.data), 'Absent à l’appel de ce jour', count=1)
        self.save(**{self.first: '0', self.other_key: ''})
        self.assertEqual([r.student_id for r in Result.objects.all()], [self.student.pk])
        self.assertEqual(EvaluationMark.objects.get().score, 0)

    def test_scales_and_out_of_range(self):
        for scale, good, bad in ((10, '7.5', '10.5'), (20, '15', '21'), (40, '30', '41')):
            self.assertContains(self.save(scale=scale, **{self.first: bad}), f'de 0 à {scale}')
            self.save(scale=scale, **{self.first: good})
        self.assertEqual(Result.objects.get().scale_record.normalized_20, 15)

    def test_other_class_subject_and_pupil_are_refused(self):
        foreign = Department.objects.create(name='5ème B', short_name='5B', code=777, institute=self.institute,
                                            created_by=self.user)
        stranger = self.pupil('Autre', department=foreign, number='X3')
        revision = self.revision()
        for change in ({'department': foreign.pk}, {'subject': self.french.pk}, {f'mark_{stranger.pk}': '10'}):
            response = self.client.post(url('notes_hub'), {
                **self.data, 'action': 'save_evaluation', 'revision': revision, self.first: '10', **change})
            self.assertEqual(response.status_code, 403, change)
        self.assertFalse(EvaluationMark.objects.exists())
        grade = self.mark(self.student, 14, subject=self.french)
        self.assertEqual(self.client.post(url('notes_hub'), dict(action='delete_grade', result_id=grade.pk)).status_code, 404)

    def test_mid_year_change_moves_rights(self):
        self.save(**{self.first: '9'})
        assignment = TeacherAssignment.objects.get()
        assignment.teacher = self.colleague()
        assignment.save()
        response = self.client.post(url('notes_hub'), {**self.data, 'action': 'save_evaluation', 'revision': 'x',
                                                       self.first: '20'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(EvaluationMark.objects.get().score, 9)


class AverageTests(TeacherCase):
    def test_bulk_and_import_name_the_rejected_lines(self):
        base = dict(semester=self.semester.pk, subject=self.subject.pk, scale=20)
        page = self.client.post(url('notes_hub'), dict(base, action='save_class_bulk', **{
            f'mark_{self.student.pk}': '12', f'mark_{self.second.pk}': '25'}), follow=True)
        self.assertIn('Bamba Issa (« 25 »)', self.said(page))
        text = f'matricule;moyenne\n{self.student.registration_number};11\nX2;42\nINCONNU;9\n'
        page = self.client.post(url('notes_hub'), dict(base, action='import_grades_csv', csv_file=SimpleUploadedFile(
            'notes.csv', text.encode())), follow=True)
        said = self.said(page)
        self.assertIn('1 note(s) importée(s)', said)
        self.assertIn('X2 (« 42 »)', said)
        self.assertIn('INCONNU', said)

    def test_last_year_deadline_does_not_close_this_year(self):
        TeacherGradeDeadline.objects.create(teacher=self.teacher, trimestre=1,
                                            deadline_date=date(self.session.year, 1, 15))
        data = dict(self.grade)
        self.assertIn('enregistrée', self.said(self.client.post(url('notes_hub'), data, follow=True)))
        TeacherGradeDeadline.objects.update(deadline_date=date(self.session.year, 9, 15))
        with patch('django.utils.timezone.now', return_value=timezone.make_aware(datetime(self.session.year, 12, 1, 10))):
            self.client.force_login(self.other_user)
            page = self.client.post(url('notes_hub'), dict(data, raw_score='3'), follow=True)
        self.assertIn('verrouillée', self.said(page))
        self.assertEqual(Result.objects.get().scale_record.normalized_20, 12)

    def test_deletion_counter_is_for_management(self):
        self.assertNotContains(self.client.get(url('notes_hub')), 'suppression(s)')
        self.client.force_login(self.user)
        self.assertContains(self.client.get(url('notes_hub')), 'suppression(s)')


class RegisterTests(TeacherCase):
    def post(self, status='present', **extra):
        return self.client.post(url('daily_attendance'), {
            'department': self.department.pk, 'day': self.day, f'status_{self.student.pk}': status,
            f'status_{self.second.pk}': 'present', **extra}, follow=True)

    def open(self):
        return self.client.get(url('daily_attendance'), {'department': self.department.pk, 'day': self.day})

    def test_stale_form_does_not_erase_a_colleague(self):
        first = self.open().context['revision']
        self.assertContains(self.post('absent', revision=first), 'Appel enregistré pour 2')
        page = self.post('late', revision=first, **{f'note_{self.student.pk}': 'arrivé à 8 h'})
        self.assertContains(page, 'Vos choix sont conservés')
        self.assertContains(page, 'Enregistré : Absent')
        self.assertContains(page, 'arrivé à 8 h')
        self.assertEqual(DailyAttendance.objects.get(student=self.student).status, 'absent')
        self.post('late', revision=page.context['revision'])
        self.assertEqual(DailyAttendance.objects.get(student=self.student).status, 'late')
        self.assertContains(self.open(), 'dernier enregistrement')

    def test_day_must_be_in_the_school_year(self):
        self.day = f'{self.session.year - 5}-10-05'
        self.assertContains(self.post(), 'année scolaire')
        self.assertFalse(DailyAttendance.objects.exists())

    def test_other_class_is_refused(self):
        foreign = Department.objects.create(name='5ème B', short_name='5B', code=777, institute=self.institute,
                                            created_by=self.user)
        self.pupil('Autre', department=foreign, number='X3')
        self.assertEqual(self.client.get(url('daily_attendance'), {
            'department': foreign.pk, 'day': self.day}).context['form'].is_valid(), False)


class CourseTests(TeacherCase):
    def entry(self, teacher, user, **extra):
        return CahierDeTexteEntry.objects.create(department=self.department, subject=self.subject, teacher=teacher,
                                                 title='Fractions', lesson_content='x', created_by=user, **extra)

    def test_successor_reads_but_does_not_change_past_lessons(self):
        former = self.colleague()
        row = self.entry(former, self.user)
        homework = DevoirMaison.objects.create(department=self.department, subject=self.subject, teacher=former,
                                               title='DM', instructions='x', due_date=timezone.localdate(), created_by=self.user)
        page = self.client.get(url('cahier_de_texte'))
        self.assertContains(page, 'Fractions')
        self.assertNotContains(page, 'Confirmer la suppression')
        self.assertEqual(self.client.post(url('cahier_de_texte'), dict(action='delete', entry_id=row.pk)).status_code, 403)
        self.assertEqual(self.client.post(url('devoirs_notifications'), dict(
            action='notify', devoir_id=homework.pk)).status_code, 403)

    def test_active_colleague_and_other_subject_stay_private(self):
        other = self.colleague()
        TeacherAssignment.objects.create(teacher=other, subject=self.french, department=self.department)
        CahierDeTexteEntry.objects.create(department=self.department, subject=self.french, teacher=other,
                                          title='Le verbe', lesson_content='x', created_by=self.user)
        self.assertNotContains(self.client.get(url('cahier_de_texte')), 'Le verbe')

    def test_today_lessons_on_dashboard(self):
        day = timezone.localdate()
        day += timedelta(days=day.isoweekday() == 7)
        TimetableSlot.objects.create(day_of_week=day.isoweekday(), start_time=time(8), end_time=time(9), room='B12',
                                     department=self.department, subject=self.subject, teacher=self.teacher)
        with patch('django_school_management.school_modules.views_ecolemedia.timezone.localdate', return_value=day):
            page = self.client.get(url('teacher_dashboard_ecolemedia'))
        self.assertContains(page, 'Faire l’appel')
        self.assertContains(page, 'B12')


class PersonalTests(TeacherCase):
    def clock(self, action):
        return self.said(self.client.post(url('staff_attendance'), {'action': action}, follow=True))

    def test_double_tap_does_not_record_departure(self):
        self.assertIn('Pointez d’abord', self.clock('depart'))
        self.assertIn('Arrivée pointée', self.clock('arrivee'))
        self.assertIn('déjà pointée', self.clock('arrivee'))
        self.assertIsNone(StaffDay.objects.get().departure_time)
        StaffDay.objects.update(arrival_time=time(0))
        self.assertIn('Départ pointé', self.clock('depart'))
        self.assertIsNotNone(StaffDay.objects.get().departure_time)
        self.assertIn('déjà renseignée', self.clock('depart'))

    def test_profile_card_and_name(self):
        AccessCard.objects.create(institute=self.institute, user=self.other_user, number='P-0001', pin='41')
        AccessCard.objects.create(institute=self.institute, user=self.user, number='P-0002', pin='42')
        page = self.client.get(url('espace_personnel'))
        self.assertContains(page, 'P-0001')
        self.assertNotContains(page, 'P-0002')
        for name in ('', 'x' * 200):
            self.assertIn('Indiquez votre nom', self.said(self.client.post(url('espace_personnel'), dict(
                action='update_my_info', first_name='', last_name=name, email='moi@example.org'), follow=True)))

    def test_money_and_administration_are_refused(self):
        # Les bulletins de paie d'autrui sont couverts par test_personnel_pdf.
        for name in ('comptabilite_hub', 'finance_reports', 'tableau_comptable', 'cartes', 'enseignants',
                     'teacher_deadlines'):
            self.assertEqual(self.client.get(url(name)).status_code, 403, name)
        self.assertEqual(self.client.get(url('my_payslips')).status_code, 200)


class TwoSchoolsTests(TeacherCase):
    def setUp(self):
        super().setUp()
        self.other_user.is_active = True
        self.other_user.approval_status = 'a'
        self.other_user.requested_role = 'teacher'
        self.other_user.email = 'prof@example.org'
        self.other_user.save()
        UserSchoolMembership.objects.get_or_create(user=self.other_user, institute=self.institute,
                                                   defaults=dict(role='teacher', is_active=True))
        self.boss = self.agent('patron', role='admin', school=self.other)
        self.other.onboarding_completed = True
        self.other.save()

    def test_second_school_can_create_the_profile(self):
        code = self.other_user.employee_or_student_id
        UserSchoolMembership.objects.create(user=self.other_user, institute=self.other, role='teacher', is_active=True)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(url('enseignants')), 'Créer sa fiche')
        response = self.client.post(url('enseignants'), dict(
            action='create_profile', ecole=self.other.pk, account=self.other_user.pk, employee_id='AUTRE', name='Prof Commun',
            designation_title='Professeur', mobile='', email=''))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.other.teachers.get().employee_id, code)
        self.other_user.refresh_from_db()
        self.assertEqual(self.other_user.employee_or_student_id, code)

    def test_same_code_never_opens_a_homonym_file(self):
        fiche = Teacher.objects.create(employee_id=self.other_user.employee_or_student_id, name='Une autre personne',
                                       institute=self.other, designation=self.teacher.designation, created_by=self.boss)
        invitation = SchoolInvitation.objects.create(institute=self.other, email='prof@example.org', role='teacher',
                                                     invited_by=self.boss)
        from django.urls import reverse
        address = reverse('account:accept_invitation', args=[invitation.token])
        self.client.post(address)
        joined = UserSchoolMembership.objects.filter(user=self.other_user, institute=self.other)
        self.assertFalse(joined.exists())
        fiche.email = 'prof@example.org'
        fiche.save()
        self.client.post(address)
        self.assertTrue(joined.exists())


class PrimaryTeacherTests(PrimaryCase):
    def test_notes_link_leads_to_compositions(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.cm2)
        self.client.force_login(self.other_user)
        self.assertContains(self.client.get(url('teacher_dashboard_ecolemedia')), 'Compositions')
        page = self.client.get(url('notes_hub'), {'department': self.cm2.pk}, follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.request['PATH_INFO'], url('primaire_compositions'))
        other = self.classroom('CM2 B', 502)
        self.pupil(other, 'Zoé')
        self.assertEqual(self.client.get(url('notes_hub'), {'department': other.pk}).status_code, 403)
