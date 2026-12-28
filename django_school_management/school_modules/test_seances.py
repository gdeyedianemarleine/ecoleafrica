"""Séances prévues, faites et à rattraper ; heures proposées à la paie."""
from datetime import time, timedelta
from decimal import Decimal

from django.utils import timezone

from django_school_management.payroll.models import MonthlyVariable, StaffFile
from .assistant import Assistant
from .models import (
    CahierDeTexteEntry, LessonFollowUp, LessonSettings, PastLesson, SchoolClosure, TeacherAssignment, TimetableSlot,
)
from .seances import Register, month_hours
from .test_modules_ecole import SchoolCase, url
from .workspace import Workspace

TODAY = timezone.localdate()


class LessonCase(SchoolCase):
    def setUp(self):
        super().setUp()
        self.institute.current_session = self.session
        self.institute.save()
        self.add_pupil(self.department)
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        # Un jour de cours passé, jamais un dimanche.
        self.day = TODAY - timedelta(days=7)
        if self.day.isoweekday() == 7:
            self.day -= timedelta(days=1)
        self.slot = self.lesson(self.day, 8)
        LessonSettings.objects.create(institute=self.institute, valid_from=TODAY - timedelta(days=60))
        self.prof = self.agent('prof', 'teacher')
        self.prof.employee_or_student_id = self.teacher.employee_id
        self.prof.save()

    def lesson(self, day, hour, length=1):
        return TimetableSlot.objects.create(
            department=self.department, subject=self.subject, teacher=self.teacher, day_of_week=day.isoweekday(),
            start_time=time(hour), end_time=time(hour + length))

    def note(self, day=None, teacher='own', duration=1, **data):
        return CahierDeTexteEntry.objects.create(
            department=self.department, subject=self.subject, teacher=self.teacher if teacher == 'own' else teacher,
            session_date=day or self.day, duration_hours=duration, title='Cours', lesson_content='x', **data)

    def space(self, user=None):
        class Request:
            session = {}
        Request.user = user or self.user
        return Workspace(Request)

    def rows(self, start=None, end=None, user=None):
        return Register(self.space(user), start or self.day, end or self.day).lessons

    def card(self, **extra):
        return {'classe': self.department.pk, 'matiere': self.subject.pk, 'jour': self.day.isoformat(), 'heure': '08:00', **extra}

    def act(self, action, **data):
        from urllib.parse import urlencode
        return self.client.post(url('seance') + '?' + urlencode(self.card()), dict(data, action=action), follow=True)


class RegisterTests(LessonCase):
    def test_done_only_with_a_record_and_closures_excluded(self):
        self.assertEqual([r.state for r in self.rows()], ['non_faite'])
        entry = self.note()
        self.assertEqual([r.state for r in self.rows()], ['faite'])
        entry.delete()
        closed = SchoolClosure.objects.create(institute=self.other, label='Autre', start=self.day, end=self.day)
        self.assertEqual(len(self.rows()), 1)
        closed.institute = self.institute
        closed.save()
        self.assertEqual(self.rows(), [])

    def test_two_lessons_the_same_day(self):
        self.lesson(self.day, 9)
        entry = self.note()
        self.assertEqual(sorted(r.state for r in self.rows()), ['faite', 'non_faite'])
        entry.duration_hours = 2
        entry.save()
        self.assertEqual([r.state for r in self.rows()], ['faite', 'faite'])

    def test_replacement_is_not_credited_to_the_absent_teacher(self):
        from django_school_management.teachers.models import Teacher
        other = Teacher.objects.create(employee_id='EMP-2', name='Remplaçante', designation=self.designation,
                                       institute=self.institute)
        self.note(teacher=other)
        row = self.rows()[0]
        self.assertEqual((row.state, row.replacement), ('remplacee', 'Remplaçante'))
        _, hours = month_hours(self.space(), self.day, self.day)
        self.assertEqual([h['done'] for h in hours], [0])

    def test_today_is_not_missed_yet(self):
        if TODAY.isoweekday() == 7:
            self.skipTest('dimanche')
        slot = TimetableSlot.objects.filter(day_of_week=TODAY.isoweekday()).first() or self.lesson(TODAY, 8)
        self.assertEqual({r.state for r in self.rows(TODAY, TODAY)}, {'du_jour'}, slot)

    def test_moving_a_lesson_keeps_the_past(self):
        weekday = self.slot.day_of_week
        self.slot.day_of_week = weekday % 6 + 1
        self.slot.save()
        kept = PastLesson.objects.get()
        self.assertEqual((kept.day_of_week, kept.until), (weekday, TODAY - timedelta(days=1)))
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual({r.day.isoweekday() for r in self.rows(TODAY - timedelta(days=30), TODAY - timedelta(days=1))}, {weekday})
        self.slot.delete()  # ajouté aujourd'hui sous sa nouvelle forme : rien de plus à garder
        self.assertEqual(PastLesson.objects.count(), 1)
        self.assertEqual(len(self.rows()), 1)

    def test_lesson_counts_from_its_creation(self):
        LessonSettings.objects.all().delete()
        self.assertEqual(self.rows(), [])
        TimetableSlot.objects.filter(pk=self.slot.pk).update(created=timezone.now() - timedelta(days=20))
        self.assertEqual(len(self.rows()), 1)

    def test_deleting_a_class_does_not_fail(self):
        extra = type(self.department).objects.create(name='5ème A', short_name='5A', code=701, institute=self.institute,
                                                     created_by=self.user)
        TimetableSlot.objects.create(department=extra, subject=self.subject, teacher=None, day_of_week=1,
                                     start_time=time(14), end_time=time(15))
        extra.delete()
        self.assertFalse(PastLesson.objects.filter(day_of_week=1, start_time=time(14)).exists())


class ScreenTests(LessonCase):
    def test_teacher_sees_only_own_lessons(self):
        from django_school_management.teachers.models import Teacher
        other = Teacher.objects.create(employee_id='EMP-2', name='Collègue Secret', designation=self.designation,
                                       institute=self.institute)
        self.client.force_login(self.prof)
        self.assertEqual(len(self.client.get(url('seances'), {'du': self.day, 'au': self.day}).context['page_obj'].object_list), 1)
        TeacherAssignment.objects.all().delete()
        self.slot.teacher = other
        self.slot.save()
        PastLesson.objects.update(teacher=other)
        page = self.client.get(url('seances'), {'du': self.day, 'au': self.day})
        self.assertEqual(len(page.context['page_obj'].object_list), 0)
        self.assertNotContains(page, 'Collègue Secret')
        self.assertEqual(self.client.get(url('seance'), self.card()).status_code, 404)

    def test_foreign_school_and_roles(self):
        self.client.force_login(self.agent('voisin', 'admin', self.other))
        self.assertEqual(self.client.get(url('seance'), self.card()).status_code, 404)
        self.assertEqual(self.client.get(url('seances'), {'du': self.day}).context['page_obj'].paginator.count, 0)
        for role in ('accountant', 'educateur', 'secretaire', 'student'):
            self.client.force_login(self.agent('r' + role, role))
            for name in ('seances', 'seances_heures', 'seances_conges'):
                self.assertEqual(self.client.get(url(name)).status_code, 403, (role, name))
        self.client.force_login(self.prof)
        self.assertEqual(self.client.get(url('seances_conges')).status_code, 403)

    def test_reason_is_decided_by_management(self):
        self.client.force_login(self.prof)
        self.act('justifier', reason='Maladie')
        item = LessonFollowUp.objects.get()
        self.assertEqual((item.reason_status, item.teacher), ('pending', self.teacher))
        for action in ('accepter_motif', 'dispenser', 'valider', 'refuser'):
            self.assertEqual(self.act(action, reason='x').status_code, 403, action)
        self.client.force_login(self.user)
        self.act('accepter_motif')
        row = self.rows()[0]
        self.assertTrue(row.justified and row.to_make_up)
        self.act('dispenser')
        self.assertFalse(self.rows()[0].to_make_up)

    def test_makeup_from_declaration_to_validation(self):
        when = self.day + timedelta(days=1)
        self.client.force_login(self.prof)
        slot = dict(makeup_date=when, makeup_start='17:00', makeup_end='18:00')
        self.assertContains(self.act('declarer', **dict(slot, makeup_date=self.day - timedelta(days=1))), 'après la séance')
        self.assertFalse(LessonFollowUp.objects.exists())
        self.act('declarer', **slot)
        self.assertTrue(self.rows()[0].to_make_up)
        self.client.force_login(self.user)
        self.act('valider')
        row = self.rows()[0]
        self.assertTrue(row.made_up and not row.to_make_up)
        self.assertEqual(len(row.follow.history), 2)
        self.client.force_login(self.prof)
        self.assertContains(self.act('declarer', **slot), 'déjà validé')

    def test_future_makeup_and_clash_refused(self):
        future = TODAY + timedelta(days=3)
        self.act('declarer', makeup_date=future, makeup_start='19:00', makeup_end='20:00')
        self.assertContains(self.act('valider'), 'pas encore eu lieu')
        self.assertEqual(LessonFollowUp.objects.get().makeup_status, 'pending')
        busy = self.day + timedelta(days=7)
        self.assertContains(self.act('declarer', makeup_date=busy, makeup_start='08:30', makeup_end='09:30'), 'déjà occupée')

    def test_nobody_decides_for_own_lessons(self):
        self.user.employee_or_student_id = self.teacher.employee_id
        self.user.save()
        self.act('justifier', reason='Voyage')
        self.assertEqual(LessonFollowUp.objects.get().reason_status, 'pending')
        self.assertContains(self.act('accepter_motif'), 'Une autre personne')
        self.assertEqual(LessonFollowUp.objects.get().reason_status, 'pending')

    def test_done_lesson_cannot_be_justified(self):
        self.note()
        self.act('justifier', reason='x')
        self.assertFalse(LessonFollowUp.objects.exists())

    def test_closures_and_export(self):
        data = dict(action='add_closure', kind='ferie', label='Fête', start=self.day, end=self.day - timedelta(days=1))
        self.client.post(url('seances_conges'), data)
        self.assertFalse(SchoolClosure.objects.exists())
        self.client.post(url('seances_conges'), dict(data, end=self.day))
        row = SchoolClosure.objects.get()
        foreign = SchoolClosure.objects.create(institute=self.other, label='X', start=self.day, end=self.day)
        self.assertEqual(self.client.post(url('seances_conges'), dict(
            action='delete_closure', jour=foreign.pk)).status_code, 404)
        self.client.post(url('seances_conges'), dict(action='delete_closure', jour=row.pk))
        self.assertEqual(SchoolClosure.objects.count(), 1)
        book = self.client.get(url('seances'), {'du': self.day, 'export': 1})
        self.assertIn('spreadsheetml', book['Content-Type'])
        for text in ('n’importe', '2026-99-99', '0001-01-01'):
            self.assertEqual(self.client.get(url('seances'), {'du': text, 'au': text}).status_code, 200)


class PayrollProposalTests(LessonCase):
    def setUp(self):
        super().setUp()
        self.staff = StaffFile.objects.create(institute=self.institute, teacher=self.teacher, last_name='Kouassi',
                                              first_names='Jean', matricule='P1', status='active')
        self.month = self.day.replace(day=1)
        self.note()

    def propose(self, hours='1.00', **data):
        return self.client.post(url('seances_heures'), dict(
            mois=f'{self.month:%Y-%m}', professeur=self.teacher.pk, heures=hours, nature='course', **data), follow=True)

    def test_proposal_waits_for_validation(self):
        self.client.get(url('seances_heures'), {'mois': f'{self.month:%Y-%m}'})
        self.assertFalse(MonthlyVariable.objects.exists())
        self.assertContains(self.propose('5.00'), 'ont changé')
        self.assertFalse(MonthlyVariable.objects.exists())
        self.propose()
        item = MonthlyVariable.objects.get()
        self.assertEqual((item.value, item.status, item.staff), (Decimal('1.00'), 'draft', self.staff))
        self.assertEqual({v.kind for v in MonthlyVariable.objects.all()}, {'course'})

    def test_entered_or_validated_value_is_never_replaced(self):
        item = MonthlyVariable.objects.create(institute=self.institute, staff=self.staff, period=self.month, kind='course',
                                              value=40, source='manual', status='draft')
        self.propose()
        item.refresh_from_db()
        self.assertEqual(item.value, 40)
        MonthlyVariable.objects.update(source='timetable', status='validated')
        self.propose()
        item.refresh_from_db()
        self.assertEqual((item.value, item.status), (40, 'validated'))

    def test_only_people_in_charge_of_hours(self):
        for user in (self.prof, self.agent('dir', 'director')):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url('seances_heures')).status_code, 200)
            self.assertEqual(self.propose().status_code, 403)
        self.assertFalse(MonthlyVariable.objects.exists())

    def test_makeup_counts_only_once_validated(self):
        LessonFollowUp.objects.create(
            institute=self.institute, department=self.department, subject=self.subject, teacher=self.teacher,
            day=self.day - timedelta(days=7), start_time=time(8), end_time=time(9), makeup_date=self.day,
            makeup_start=time(17), makeup_end=time(19), makeup_status='pending')
        self.assertEqual(month_hours(self.space(), self.day, self.day)[1][0]['total'], 1)
        LessonFollowUp.objects.update(makeup_status='validated')
        self.assertEqual(month_hours(self.space(), self.day, self.day)[1][0]['total'], 3)


class PointsTests(LessonCase):
    def keys(self, user=None):
        return {a.key: a.count for a in Assistant(self.space(user)).alerts()}

    def test_silent_when_the_register_is_not_used(self):
        self.assertNotIn('seances', self.keys())
        self.note(self.day - timedelta(days=7))
        self.assertIn('seances', self.keys())
        self.assertIn('seances', self.keys(self.prof))

    def test_makeup_waiting(self):
        self.act('declarer', makeup_date=self.day + timedelta(days=1), makeup_start='17:00', makeup_end='18:00')
        self.assertEqual(self.keys()['rattrapages'], 1)
        self.assertNotIn('rattrapages', self.keys(self.prof))
        page = self.client.get(url('a_traiter'), {'regle': 'rattrapages'})
        self.assertContains(page, '/seances/fiche/?classe=')
