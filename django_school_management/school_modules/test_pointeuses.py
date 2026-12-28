"""Pointeuses : trames simulées, relais, mise à jour des journées, clôture, cloisonnement et droits."""
import importlib.util
import io
import json
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.db import connection
from django.test import Client, SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from openpyxl import load_workbook

from django_school_management.payroll.models import StaffFile

from . import pointeuses, pointeuses_vues
from .models import (
    AccessCard, ClassHours, ClockBadge, ClockDevice, DailyAttendance, FamilyAlert, Passage, PresenceDay, SchoolClosure,
    PresenceSettings, SMSMessage, StaffDay,
)
from .presence import ABIDJAN, record_passage, summary, valid_card
from .test_modules_ecole import SchoolCase, url

RELAY = '/api/v1/pointeuse/passages/'


def frame(*rows):
    """Lignes ATTLOG réelles : code, date, état, vérification, code travail, réservé."""
    return ''.join(f'{pin}\t{stamp}\t0\t{verify}\t0\t0\n' for pin, stamp, verify in rows)


class ClockCase(SchoolCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        # La veille : la date reste plausible quel que soit le jour du test. `rules` donne cours tous les jours.
        self.day = timezone.now().astimezone(ABIDJAN).date() - timedelta(days=1)
        self.device = ClockDevice.objects.create(institute=self.institute, name='Portail', serial='CGK1234567')
        self.card = AccessCard.objects.create(institute=self.institute, number='E-1', pin='12', student=self.student)
        ClockBadge.objects.create(institute=self.institute, user=self.user, badge='7')
        self.box = Client()  # l'appareil n'a ni session ni jeton

    def at(self, hour, day=None):
        return f'{day or self.day} {hour}'

    def push(self, *rows, serial='CGK1234567', slash='', body=None, **query):
        params = '&'.join(f'{key}={value}' for key, value in {'SN': serial, 'table': 'ATTLOG', **query}.items())
        return Client(enforce_csrf_checks=True).generic(
            'POST', f'/iclock/cdata{slash}?{params}', frame(*rows) if body is None else body, content_type='text/plain')

    def rules(self, **values):
        return PresenceSettings.objects.update_or_create(institute=self.institute, defaults={
            'student_start': time(7, 30), 'staff_start': time(7, 30), 'tolerance': 5, 'mark_students': True,
            'student_days': [1, 2, 3, 4, 5, 6, 7], **values})[0]


class ProtocolTests(ClockCase):
    def test_handshake_with_and_without_slash(self):
        for slash in ('', '/'):
            page = self.box.get(f'/iclock/cdata{slash}?SN=CGK1234567&options=all&pushver=2.4.1&language=69')
            self.assertEqual(page.status_code, 200)
            self.assertTrue(page['Content-Type'].startswith('text/plain'))
            lines = page.content.decode().splitlines()
            self.assertEqual(lines[0], 'GET OPTION FROM: CGK1234567')
            self.assertIn('TimeZone=0', lines)
            self.assertIn('Realtime=1', lines)
            # Seuls les passages sont demandés : ni utilisateurs, ni empreintes, ni photos.
            self.assertIn('TransFlag=TransData AttLog', lines)
        self.device.refresh_from_db()
        self.assertIsNotNone(self.device.last_seen)
        self.assertEqual(self.device.details['version'], '2.4.1')
        for path in ('getrequest', 'devicecmd'):
            for slash in ('', '/'):
                self.assertEqual(self.box.get(f'/iclock/{path}{slash}?SN=CGK1234567').content, b'OK\n')

    def test_attlog_is_recorded_once(self):
        rows = [('12', self.at('07:31:00'), 1), ('12', self.at('16:02:00'), 15), ('7', self.at('07:10:00'), 4)]
        reply = self.push(*rows, Stamp='815')
        self.assertEqual((reply.status_code, reply.content), (200, b'OK: 3\n'))
        self.assertEqual(self.push(*rows, slash='/', Stamp='815').content, b'OK: 3\n')
        self.assertEqual(Passage.objects.count(), 3)
        first = Passage.objects.filter(student=self.student).order_by('at').first()
        self.assertEqual((first.method, first.card, first.device), ('finger', self.card, self.device))
        self.assertEqual(first.at, datetime.combine(self.day, time(7, 31), ABIDJAN))
        self.assertEqual(Passage.objects.get(pin='7').user, self.user)
        self.assertIn('ATTLOGStamp=815', self.box.get('/iclock/cdata?SN=CGK1234567&options=all').content.decode())

    def test_unauthorised_devices(self):
        row = ('12', self.at('07:31:00'), 1)
        self.assertEqual(self.push(row, serial='INCONNU999').status_code, 403)
        self.assertEqual(self.push(row, serial='').status_code, 403)
        ClockDevice.objects.update(enabled=False)
        self.assertEqual(self.push(row).status_code, 403)
        ClockDevice.objects.update(enabled=True, mode='bridge')
        self.assertEqual(self.push(row).status_code, 403)
        ClockDevice.objects.update(mode='push')
        self.institute.active = False
        self.institute.save()
        self.assertEqual(self.push(row).status_code, 403)
        self.assertFalse(Passage.objects.exists())

    def test_strangers_are_slowed_down(self):
        codes = [self.push(serial='INCONNU999', body='').status_code for _ in range(pointeuses.STRANGERS_PER_MINUTE + 1)]
        self.assertEqual((codes[0], codes[-1]), (403, 429))
        self.assertEqual(self.push(('12', self.at('07:31:00'), 1)).status_code, 200)

    def test_size_and_rate_limits(self):
        with patch.object(pointeuses, 'MAX_BODY', 50):
            self.assertEqual(self.push(*[('12', self.at('07:31:00'), 1)] * 5).status_code, 413)
        with patch.object(pointeuses, 'POSTS_PER_MINUTE', 0):
            self.assertEqual(self.push(('12', self.at('07:31:00'), 1)).status_code, 429)
        self.assertFalse(Passage.objects.exists())

    def test_biometric_tables_are_never_kept(self):
        secret = 'FP PIN=12\tFID=1\tSize=1024\tValid=1\tTMP=TWFzdGVyRmluZ2Vy'
        for table in ('OPERLOG', 'BIODATA', 'ATTPHOTO', 'options'):
            self.assertEqual(self.push(table=table, body=secret).content, b'OK\n')
        self.assertFalse(Passage.objects.exists())
        self.device.refresh_from_db()
        self.assertNotIn('TWFzdGVy', json.dumps(self.device.details))

    def test_wrong_clock_is_refused_and_reported(self):
        future = (timezone.now().astimezone(ABIDJAN) + timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
        reply = self.push(('12', future, 1), ('12', '2000-01-01 00:03:00', 1), ('12', 'illisible', 1), ('0', self.at('07:00:00'), 1),
                          ('12', self.at('07:31:00'), 1))
        # Toutes les lignes sont acquittées : sinon l'appareil renverrait le lot sans fin.
        self.assertEqual(reply.content, b'OK: 5\n')
        self.assertEqual(Passage.objects.count(), 1)
        self.device.refresh_from_db()
        self.assertEqual(self.device.details['refused']['count'], 4)
        self.assertContains(self.client.get(url('pointeuse', self.device.pk)), 'Date future')
        self.push(('12', future, 1))
        self.device.refresh_from_db()
        self.assertEqual(self.device.details['refused']['count'], 4)
        self.client.post(url('pointeuse', self.device.pk), {'action': 'effacer_refus'})
        self.device.refresh_from_db()
        self.assertNotIn('refused', self.device.details)

    def test_binary_noise_does_not_break(self):
        self.assertEqual(self.push(body=b'\xff\xfe\x00\t\t\t').status_code, 200)
        self.assertFalse(Passage.objects.exists())

    def test_optional_device_key(self):
        self.client.post(url('pointeuse', self.device.pk), {
            'action': 'modifier', 'name': 'Portail', 'serial': 'CGK1234567', 'mode': 'push', 'direction': 'auto', 'require_key': 'on'})
        page = self.client.post(url('pointeuse', self.device.pk), {'action': 'cle'})
        key = page.context['key']
        self.assertContains(page, key)
        row = ('12', self.at('07:31:00'), 1)
        self.assertEqual(self.push(row).status_code, 403)
        self.assertEqual(self.box.get('/iclock/cdata?SN=CGK1234567&options=all&pushcommkey=faux').status_code, 403)
        self.assertEqual(self.box.get(f'/iclock/cdata?SN=CGK1234567&options=all&pushcommkey={key}').status_code, 200)
        self.assertEqual(self.push(row).status_code, 200)
        elsewhere = Client(HTTP_X_FORWARDED_FOR='203.0.113.9')
        self.assertEqual(elsewhere.post('/iclock/cdata?SN=CGK1234567&table=ATTLOG', frame(row), content_type='text/plain').status_code, 403)

    def test_same_code_in_two_schools(self):
        ClockDevice.objects.create(institute=self.other, name='Autre', serial='AUTRE00001')
        self.assertEqual(self.push(('12', self.at('07:31:00'), 1), serial='AUTRE00001').status_code, 200)
        passage = Passage.objects.get()
        self.assertEqual(passage.institute, self.other)
        self.assertIsNone(passage.holder)

    def test_large_batch_uses_few_queries(self):
        rows = [(str(100 + n % 50), self.at(f'{7 + n % 10:02}:{n % 60:02}:00'), 1) for n in range(600)]
        with CaptureQueriesContext(connection) as small:
            self.push(*rows[:20])
        with CaptureQueriesContext(connection) as large:
            self.push(*rows)
        self.assertLessEqual(len(large), len(small) + 6)


class DayTests(ClockCase):
    def test_summary_rules(self):
        def moment(text):
            return datetime.combine(self.day, time.fromisoformat(text), ABIDJAN)
        self.assertEqual(summary([(moment('07:30'), ''), (moment('07:31'), '')], 2)['count'], 1)
        day = summary([(moment('16:00'), ''), (moment('07:30'), ''), (moment('12:00'), '')], 2)
        self.assertEqual((day['arrival'], day['departure'], day['inside']), (time(7, 30), time(16), True))
        day = summary([(moment('07:30'), 'in'), (moment('07:30:30'), 'out')], 2)
        self.assertEqual((day['departure'], day['inside']), (time(7, 30, 30), False))
        self.assertIsNone(summary([(moment('16:00'), 'out')])['arrival'])

    def test_staff_day_follows_the_passages(self):
        self.push(('7', self.at('12:00:00'), 1))
        self.push(('7', self.at('07:10:00'), 1), ('7', self.at('16:30:00'), 1), ('7', self.at('16:30:40'), 1))
        row = StaffDay.objects.get(user=self.user)
        self.assertEqual((row.arrival_time, row.departure_time, row.source), (time(7, 10), time(16, 30), 'Pointeuse'))

    def test_manual_staff_day_is_kept(self):
        StaffDay.objects.create(institute=self.institute, user=self.user, date=self.day, status='leave', source='Manuel')
        self.push(('7', self.at('07:10:00'), 1))
        row = StaffDay.objects.get(user=self.user)
        self.assertEqual((row.status, row.arrival_time, row.source), ('leave', None, 'Manuel'))

    def test_imported_day_is_completed(self):
        StaffDay.objects.create(institute=self.institute, user=self.user, date=self.day, source='ZKTime',
                                arrival_time=time(7), departure_time=time(12))
        self.push(('7', self.at('16:00:00'), 1))
        row = StaffDay.objects.get(user=self.user)
        self.assertEqual((row.arrival_time, row.departure_time, row.source), (time(7), time(16), 'ZKTime'))

    def test_teacher_file_reaches_the_account(self):
        user = self.agent('prof', role='teacher')
        user.employee_or_student_id = 'EMP-001'
        user.save()
        record = StaffFile.objects.create(institute=self.institute, teacher=self.teacher, matricule='P1', last_name='Kouassi')
        card = AccessCard.objects.create(institute=self.institute, number='P-1', pin='30', staff_file=record)
        record_passage(self.institute, datetime.combine(self.day, time(7), ABIDJAN), card=card, method='qr')
        self.assertEqual(StaffDay.objects.get(user=user).arrival_time, time(7))
        rows = self.client.get(url('passages_jour'), {'groupe': 'enseignants', 'jour': self.day}).context['items']
        self.assertEqual([r['arrival'] for r in rows if 'Kouassi' in r['name'] or r['count']], [time(7)])
        others = self.client.get(url('passages_jour'), {'groupe': 'administratifs', 'jour': self.day}).context['items']
        self.assertNotIn('Kouassi', ' '.join(r['name'] for r in others))

    def test_students_only_when_configured(self):
        self.push(('12', self.at('07:50:00'), 1))
        self.assertFalse(DailyAttendance.objects.exists())
        self.rules()
        self.push(('12', self.at('16:00:00'), 1))
        row = DailyAttendance.objects.get()
        self.assertEqual((row.status, row.recorded_by, row.department), ('late', None, self.department))
        # Un passage plus tôt arrive après une coupure : l'élève n'était pas en retard.
        self.push(('12', self.at('07:34:00'), 1))
        self.assertEqual(DailyAttendance.objects.get().status, 'present')

    def test_teacher_call_is_never_replaced(self):
        self.rules()
        DailyAttendance.objects.create(institute=self.institute, student=self.student, department=self.department,
                                       day=self.day, status='excused', recorded_by=self.other_user)
        self.push(('12', self.at('07:50:00'), 1))
        self.assertEqual(DailyAttendance.objects.get().status, 'excused')

    def test_direction_set_by_the_device(self):
        ClockDevice.objects.update(direction='out')
        self.push(('7', self.at('16:00:00'), 1))
        row = StaffDay.objects.get(user=self.user)
        self.assertEqual((row.arrival_time, row.departure_time), (None, time(16)))

    def test_lost_and_expired_cards(self):
        self.card.valid_until = self.day - timedelta(days=1)
        self.card.save()
        self.assertIsNone(valid_card(self.institute, self.day, pin='12'))
        self.push(('12', self.at('07:31:00'), 1))
        self.assertIn('expirée', Passage.objects.get().refused)

    @patch('django_school_management.school_modules.sms_delivery.requests.post')
    def test_messages_are_only_prepared(self, post):
        self.rules(notify_parents=True)
        self.push(('12', self.at('07:50:00'), 1))
        draft = SMSMessage.objects.get()
        self.assertEqual((draft.status, draft.queued_at, draft.category), ('pending', None, 'absence'))
        self.assertIn('07:50', draft.body)
        self.push(('12', self.at('07:20:00'), 1))
        draft.refresh_from_db()
        self.assertEqual(draft.status, 'cancelled')
        post.assert_not_called()


class CloseTests(ClockCase):
    def close(self, **data):
        return self.client.post(url('passages_jour'), {
            'action': 'cloturer', 'jour': self.day.isoformat(), 'classes': [self.department.pk], **data}, follow=True)

    def test_no_absence_before_closing(self):
        self.rules()
        absent = self.add_pupil(self.department)
        self.push(('12', self.at('07:20:00'), 1))
        self.assertFalse(DailyAttendance.objects.filter(student=absent).exists())
        self.assertContains(self.close(), '1 absence(s) enregistrée(s)')
        row = DailyAttendance.objects.get(student=absent)
        self.assertEqual((row.status, row.recorded_by), ('absent', None))
        self.assertEqual(DailyAttendance.objects.get(student=self.student).status, 'present')
        self.assertEqual(PresenceDay.objects.get().absents, 1)
        self.close()
        self.assertEqual(PresenceDay.objects.get().absents, 1)
        # Un passage arrivé en retard par le relais corrige l'absence.
        AccessCard.objects.create(institute=self.institute, number='E-2', pin='13', student=absent)
        self.push(('13', self.at('07:25:00'), 1))
        row.refresh_from_db()
        self.assertEqual(row.status, 'present')

    @patch('django_school_management.school_modules.family_alerts.deliver')
    def test_closing_never_notifies_by_itself(self, deliver):
        self.rules(notify_parents=True)
        with self.captureOnCommitCallbacks(execute=True):
            self.close()
        deliver.assert_not_called()
        self.assertFalse(FamilyAlert.objects.exists())
        self.assertIsNone(SMSMessage.objects.get().queued_at)
        self.client.post(url('passages_jour'), {'action': 'rouvrir', 'jour': self.day.isoformat()})
        self.assertFalse(DailyAttendance.objects.exists())
        self.assertEqual(SMSMessage.objects.get().status, 'cancelled')
        self.assertFalse(PresenceDay.objects.exists())

    def test_reopening_keeps_human_entries(self):
        self.rules()
        self.close()
        DailyAttendance.objects.update(recorded_by=self.user)
        self.client.post(url('passages_jour'), {'action': 'rouvrir', 'jour': self.day.isoformat()})
        self.assertEqual(DailyAttendance.objects.count(), 1)

    def test_closing_is_refused(self):
        self.assertContains(self.close(), 'Activez le remplissage')
        self.rules()
        self.assertContains(self.close(classes=[]), 'au moins une classe')
        self.assertEqual(self.client.post(url('passages_jour'), {
            'action': 'cloturer', 'jour': self.day, 'classes': [self.foreign_department.pk]}).status_code, 404)
        self.client.force_login(self.agent('compta', role='accountant'))
        self.assertEqual(self.close().status_code, 403)
        self.assertFalse(DailyAttendance.objects.exists())


class ClassHoursTests(ClockCase):
    """Double vacation, jours de cours et congés."""

    def close(self, **data):
        return CloseTests.close(self, **data)

    def plan(self, start=time(13), shift=0):
        return ClassHours.objects.create(institute=self.institute, department=self.department,
                                         weekday=(self.day + timedelta(days=shift)).isoweekday(), start=start)

    def test_afternoon_class(self):
        self.rules(student_start=None)
        self.plan()
        self.push(('12', self.at('12:55:00'), 1))
        self.assertEqual(DailyAttendance.objects.get().status, 'present')
        page = self.client.get(url('passages_jour'), {'jour': self.day.isoformat()})
        self.assertEqual(page.context['items'][0]['late'], 0)
        ClassHours.objects.update(start=time(12, 30))
        month = self.client.get(url('pointage_mois'), {'mois': self.day.strftime('%Y-%m')}).context['items'][0]
        self.assertEqual((month['late'], month['late_time']), (1, 25))

    def test_class_without_lessons_that_day(self):
        self.rules()
        self.plan(shift=1)
        self.push(('12', self.at('09:00:00'), 1))
        self.assertFalse(DailyAttendance.objects.exists())
        Passage.objects.all().delete()
        self.assertContains(self.close(), 'n’a pas cours')
        self.assertFalse(DailyAttendance.objects.exists() or PresenceDay.objects.exists())
        page = self.client.get(url('passages_jour'), {'jour': self.day.isoformat()})
        self.assertEqual(page.context['closing'], [])
        self.assertContains(page, 'Pas de cours')

    def test_general_days_and_closures(self):
        self.rules(student_days=[d for d in range(1, 8) if d != self.day.isoweekday()])
        self.assertContains(self.close(), 'n’a pas cours')
        self.rules()
        self.plan(time(7, 30))
        closure = SchoolClosure.objects.create(institute=self.institute, start=self.day, end=self.day, label='Jour férié')
        self.push(('12', self.at('09:00:00'), 1))
        self.assertContains(self.close(), 'Jour sans cours : Jour férié')
        self.assertFalse(DailyAttendance.objects.exists())
        closure.delete()
        Passage.objects.all().delete()
        self.assertContains(self.close(), '1 absence(s)')

    def test_other_school_hours_are_ignored(self):
        self.rules()
        SchoolClosure.objects.create(institute=self.other, start=self.day, end=self.day, label='Ailleurs')
        ClassHours.objects.create(institute=self.other, department=self.foreign_department, weekday=1, start=time(8))
        self.assertContains(self.close(), '1 absence(s)')


class RefusalTests(ClockCase):
    def leave(self):
        self.student.is_dropped = True
        self.student.save()

    def test_pupil_who_left(self):
        self.leave()  # ferme la carte
        AccessCard.objects.update(closed_at=timezone.now() - timedelta(days=5))
        self.rules()
        self.push(('12', self.at('07:20:00'), 1))
        passage = Passage.objects.get()
        self.assertEqual((passage.student, passage.refused), (self.student, 'Élève sorti de l’école'))
        self.assertFalse(DailyAttendance.objects.exists())
        page = self.client.get(url('passages_jour'), {'jour': self.day.isoformat()})
        self.assertContains(page, 'Élève sorti de l’école')
        self.assertEqual(page.context['counts']['seen'], 0)
        self.assertContains(self.client.get(url('codes_inconnus')), '1 passage refusé')
        self.assertEqual([r['refused'] for r in self.client.get('/api/v1/modules/passages/').json()['results']],
                         ['Élève sorti de l’école'])

    def test_passage_before_the_card_was_closed(self):
        self.leave()
        self.push(('12', self.at('07:20:00'), 1))
        self.assertEqual(Passage.objects.get().refused, '')

    def test_disabled_staff(self):
        worker = self.agent('econome', role='econome')
        AccessCard.objects.create(institute=self.institute, number='A-1', pin='40', user=worker)
        other = self.agent('gardien', role='econome')
        ClockBadge.objects.create(institute=self.institute, user=other, badge='41')
        type(worker).objects.filter(pk__in=[worker.pk, other.pk]).update(is_active=False)
        self.push(('40', self.at('07:20:00'), 1), ('41', self.at('07:20:00'), 1), ('7', self.at('07:20:00'), 1))
        self.assertEqual({p.pin: bool(p.refused) for p in Passage.objects.all()}, {'40': True, '41': True, '7': False})
        self.assertEqual(StaffDay.objects.get().user, self.user)

    def test_refused_pupil_is_not_marked_absent(self):
        self.rules()
        self.card.valid_until = self.day - timedelta(days=1)
        self.card.save()
        self.push(('12', self.at('07:20:00'), 1))
        page = self.client.post(url('passages_jour'), {
            'action': 'cloturer', 'jour': self.day.isoformat(), 'classes': [self.department.pk]}, follow=True)
        self.assertContains(page, '1 élève(s) au passage refusé')
        self.assertFalse(DailyAttendance.objects.exists())
        # Dates corrigées : le passage relu compte enfin.
        self.card.valid_until = None
        self.card.save()
        self.client.post(url('codes_inconnus'), {'action': 'retraiter'})
        self.assertEqual(Passage.objects.get().refused, '')
        self.assertEqual(DailyAttendance.objects.get().status, 'present')

    def test_lost_card_stays_refused(self):
        AccessCard.objects.update(status='lost', closed_at=timezone.now())
        self.push(('12', self.at('07:20:00'), 1))
        AccessCard.objects.create(institute=self.institute, number='E-2', pin='12', student=self.student)
        self.client.post(url('codes_inconnus'), {'action': 'retraiter'})
        self.assertEqual(Passage.objects.get().refused, 'Carte déclarée perdue')

    def test_large_batch_reads_people_once(self):
        cards = [AccessCard(institute=self.institute, number=f'G-{n}', pin=str(100 + n), student=self.add_pupil(self.department))
                 for n in range(8)]
        AccessCard.objects.bulk_create(cards)
        with CaptureQueriesContext(connection) as few:
            self.push(('100', self.at('07:20:00'), 1))
        with CaptureQueriesContext(connection) as many:
            self.push(*[(str(100 + n), self.at('07:21:00'), 1) for n in range(8)])
        self.assertLessEqual(len(many), len(few) + 2)


class PageTests(ClockCase):
    def test_add_device_and_guide(self):
        page = self.client.get(url('pointeuses'))
        self.assertContains(page, 'ARTCI')
        self.assertContains(page, 'Les empreintes restent dans l’appareil')
        data = dict(name='Salle des profs', serial='ZK-9876', mode='bridge', direction='auto', location='')
        page = self.client.post(url('pointeuses'), data, follow=True)
        self.assertContains(page, 'relais_pointeuse.py --configurer')
        device = ClockDevice.objects.get(serial='ZK-9876')
        self.assertTrue(device.enabled)
        self.assertContains(self.client.post(url('pointeuses'), data), 'déjà enregistré')
        self.assertContains(self.client.post(url('pointeuses'), dict(data, serial='a b')), 'Recopiez le numéro')
        self.assertIn(b'pyzk', b''.join(self.client.get(url('relais_script')).streaming_content))

    def test_only_direction_authorises(self):
        self.client.force_login(self.agent('info', role='informaticien'))
        self.client.post(url('pointeuses'), dict(name='Portail 2', serial='ZK-9876', mode='push', direction='auto'))
        device = ClockDevice.objects.get(serial='ZK-9876')
        self.assertFalse(device.enabled)
        self.assertEqual(self.client.post(url('pointeuse', device.pk), {'action': 'activer'}).status_code, 403)
        self.client.force_login(self.user)
        self.client.post(url('pointeuse', device.pk), {'action': 'activer'})
        device.refresh_from_db()
        self.assertTrue(device.enabled)

    def test_isolation_and_roles(self):
        foreign = ClockDevice.objects.create(institute=self.other, name='Lointaine', serial='AUTRE00001')
        Passage.objects.create(institute=self.other, device=foreign, pin='99', at=timezone.now())
        self.assertEqual(self.client.get(url('pointeuse', foreign.pk)).status_code, 404)
        self.assertEqual(self.client.post(url('pointeuse', foreign.pk), {'action': 'cle'}).status_code, 404)
        self.assertNotContains(self.client.get(url('pointeuses')), 'Lointaine')
        self.assertContains(self.client.get(url('codes_inconnus')), 'Tous les codes reçus sont rattachés')
        self.assertEqual(self.client.get(url('passages_jour'), {'classe': self.foreign_department.pk}).status_code, 404)
        names = ('pointeuses', 'codes_inconnus', 'pointage_reglages', 'passages_jour', 'pointage_mois')
        for role, expected in (('accountant', [403] * 5), ('educateur', [403, 403, 403, 200, 200]),
                               ('informaticien', [200, 200, 403, 200, 200])):
            self.client.force_login(self.agent(role, role=role))
            self.assertEqual([self.client.get(url(name)).status_code for name in names], expected, role)
        self.client.logout()
        self.assertEqual(self.client.get(url('pointeuses')).status_code, 302)

    def test_computer_agent_does_not_see_students(self):
        self.client.force_login(self.agent('info', role='informaticien'))
        page = self.client.get(url('passages_jour'), {'groupe': 'eleves'})
        self.assertNotEqual(page.context['group'], 'eleves')
        self.assertNotContains(page, 'Koné Awa')

    def test_day_page_filters_and_export(self):
        self.rules()
        now = timezone.now().astimezone(ABIDJAN)
        Passage.objects.create(institute=self.institute, student=self.student, pin='12', at=now.replace(hour=0, minute=1))
        page = self.client.get(url('passages_jour'))
        self.assertEqual(page.context['counts'], {'total': 1, 'seen': 1, 'late': 0, 'inside': 1})
        self.assertContains(page, 'Encore présents')
        self.assertEqual(len(self.client.get(url('passages_jour'), {'etat': 'sans'}).context['items']), 0)
        self.push(('12', self.at('07:45:00'), 1), ('12', self.at('16:00:00'), 1))
        params = {'jour': self.day.isoformat(), 'classe': self.department.pk, 'etat': 'retards'}
        self.assertContains(self.client.get(url('passages_jour'), params), '15 min')
        sheet = load_workbook(io.BytesIO(self.client.get(url('passages_jour'), {**params, 'export': 1}).content)).active
        self.assertEqual([c.value for c in sheet[2]][:5], ['Koné Awa', '6ème A', '07:45', '16:00', 15])

    def test_month_page(self):
        self.rules()
        self.push(('12', self.at('07:45:00'), 1), ('7', self.at('08:00:00'), 1), ('7', self.at('16:30:00'), 1))
        month = self.day.strftime('%Y-%m')
        row = self.client.get(url('pointage_mois'), {'mois': month}).context['items'][0]
        self.assertEqual((row['days'], row['late'], row['late_time'], row['open'], row['absences']), (1, 1, 15, 1, 0))
        rows = self.client.get(url('pointage_mois'), {'mois': month, 'groupe': 'administratifs'}).context['items']
        self.assertEqual([r['time'] for r in rows if r['days']], ['8 h 30'])
        self.assertIn('spreadsheetml', self.client.get(url('pointage_mois'), {'mois': month, 'export': 1})['Content-Type'])

    def test_unknown_codes(self):
        self.push(('55', self.at('07:10:00'), 1), ('56', self.at('07:20:00'), 1))
        self.assertContains(self.client.get(url('codes_inconnus')), '55')
        worker = self.agent('econome', role='econome')
        self.client.post(url('codes_inconnus'), {'pin': '55', 'user': worker.pk})
        self.assertEqual(Passage.objects.get(pin='55').user, worker)
        self.assertEqual(StaffDay.objects.get(user=worker).arrival_time, time(7, 10))
        self.client.post(url('codes_inconnus'), {'pin': '56', 'card': 'e-1'})
        self.assertEqual(Passage.objects.get(pin='56').student, self.student)
        self.card.refresh_from_db()
        self.assertEqual(self.card.pin, '56')

    def test_unknown_codes_stay_in_the_school(self):
        self.push(('55', self.at('07:10:00'), 1))
        AccessCard.objects.create(institute=self.other, number='LOIN', pin='1', student=self.foreign)
        stranger = self.agent('voisin', school=self.other)
        self.assertContains(self.client.post(url('codes_inconnus'), {'pin': '55', 'card': 'LOIN'}), 'Aucune carte active')
        self.client.post(url('codes_inconnus'), {'pin': '55', 'user': stranger.pk})
        self.assertIsNone(Passage.objects.get().holder)

    def test_cards_created_later(self):
        self.push(('60', self.at('07:10:00'), 1))
        AccessCard.objects.create(institute=self.institute, number='E-9', pin='60', student=self.add_pupil(self.department))
        self.client.post(url('codes_inconnus'), {'action': 'retraiter'})
        self.assertIsNotNone(Passage.objects.get().student)

    def test_settings(self):
        data = dict(student_start='', tolerance=5, repeat_minutes=2, mark_students='on', student_days=[1, 2])
        self.assertContains(self.client.post(url('pointage_reglages'), data), 'Indiquez l’heure d’arrivée')
        self.assertFalse(PresenceSettings.objects.exists())
        self.assertEqual(self.client.post(url('pointage_reglages'), dict(data, student_start='07:30')).status_code, 302)
        self.assertTrue(PresenceSettings.objects.get(institute=self.institute).mark_students)
        self.assertEqual(PresenceSettings.objects.get().student_days, [1, 2])

    def test_class_hours_page(self):
        def save(**data):
            return self.client.post(url('pointage_reglages'), {
                'action': 'classe', 'classe-classes': [self.department.pk], 'classe-days': [1, 3],
                'classe-start': '13:00', 'classe-end': '18:00', **data}, follow=True)
        self.assertContains(save(**{'classe-end': '12:00'}), 'Le départ doit suivre')
        self.assertNotEqual(save(**{'classe-classes': [self.foreign_department.pk]}).context['hours'].errors, {})
        self.assertFalse(ClassHours.objects.exists())
        self.assertContains(save(), 'Lundi, mercredi : 13:00 – 18:00')
        save(**{'classe-days': [3], 'classe-start': '07:00'})
        self.assertEqual(list(ClassHours.objects.values_list('weekday', 'start')), [(1, time(13)), (3, time(7))])
        far = ClassHours.objects.create(institute=self.other, department=self.foreign_department, weekday=1, start=time(8))
        holiday = SchoolClosure.objects.create(institute=self.other, start=self.day, end=self.day, label='Ailleurs')
        self.assertNotContains(self.client.get(url('pointage_reglages')), 'Ailleurs')
        for data in ({'action': 'retirer_classe', 'classe': self.foreign_department.pk},
                     {'action': 'retirer_conge', 'conge': holiday.pk}):
            self.assertEqual(self.client.post(url('pointage_reglages'), data).status_code, 404)
        self.client.post(url('pointage_reglages'), {'action': 'retirer_classe', 'classe': self.department.pk})
        self.assertEqual(ClassHours.objects.get(), far)
        page = self.client.post(url('pointage_reglages'), {
            'action': 'conge', 'conge-label': 'Fête', 'conge-kind': 'ferie', 'conge-start': '2026-12-25'}, follow=True)
        self.assertContains(page, 'Fête')
        row = SchoolClosure.objects.get(institute=self.institute)
        self.assertEqual(row.start, row.end)
        self.client.post(url('pointage_reglages'), {'action': 'retirer_conge', 'conge': row.pk})
        self.assertFalse(SchoolClosure.objects.filter(institute=self.institute).exists())

    def test_assistant(self):
        self.push(('55', self.at('07:10:00'), 1))
        ClockDevice.objects.filter(pk=self.device.pk).update(last_seen=timezone.now() - timedelta(days=5))
        page = self.client.get(url('a_traiter'))
        self.assertContains(page, 'pointeuse sans nouvelles')
        self.assertContains(page, 'code de pointage inconnu')

    def test_silent_ignores_weekends(self):
        monday = datetime(2027, 1, 4, 8, tzinfo=ABIDJAN)
        device = ClockDevice(enabled=True, last_seen=datetime(2027, 1, 1, 9, tzinfo=ABIDJAN))
        self.assertEqual(pointeuses.silent([device], monday), [])
        self.assertEqual(pointeuses.silent([device], monday + timedelta(hours=2)), [device])


class RelayApiTests(ClockCase):
    def setUp(self):
        super().setUp()
        ClockDevice.objects.update(mode='bridge')
        self.device.refresh_from_db()
        self.key = self.client.post(url('pointeuse', self.device.pk), {'action': 'cle'}).context['key']

    def send(self, passages, key=None, serial='CGK1234567'):
        return Client(enforce_csrf_checks=True).post(
            RELAY, json.dumps({'serial': serial, 'passages': passages}), content_type='application/json',
            HTTP_AUTHORIZATION='Bearer ' + (key or self.key))

    def test_key_is_shown_once_and_hashed(self):
        self.device.refresh_from_db()
        self.assertNotIn(self.key.split('.')[1], self.device.key_hash)
        self.assertNotContains(self.client.get(url('pointeuse', self.device.pk)), self.key)

    def test_send_and_replay(self):
        rows = [{'pin': '12', 'at': self.at('07:31:00'), 'method': 'finger'}, {'pin': '99', 'at': self.at('07:32:00')}]
        self.assertEqual(self.send(rows).json(), {'received': 2, 'created': 2, 'duplicates': 0, 'unknown': 1, 'refused': 0})
        self.assertEqual(self.send(rows).json()['duplicates'], 2)
        self.assertEqual(Passage.objects.count(), 2)

    def test_refusals(self):
        row = [{'pin': '12', 'at': self.at('07:31:00')}]
        self.assertEqual(self.box.get(RELAY).status_code, 401)
        self.assertEqual(self.send(row, key=f'{self.device.pk}.faux').status_code, 401)
        self.assertEqual(self.send(row, serial='AUTRE00001').status_code, 400)
        self.assertEqual(self.send('x').status_code, 400)
        self.assertEqual(self.send(['x']).status_code, 400)
        self.assertEqual(self.send(row * 501).status_code, 400)
        self.assertEqual(self.send([{'pin': None, 'at': 3}]).json()['refused'], 1)
        old = self.key
        self.client.post(url('pointeuse', self.device.pk), {'action': 'cle'})
        self.assertEqual(self.send(row, key=old).status_code, 401)
        self.client.post(url('pointeuse', self.device.pk), {'action': 'revoquer'})
        self.assertEqual(self.send(row).status_code, 401)
        self.assertFalse(Passage.objects.exists())

    def test_reading_api(self):
        self.send([{'pin': '12', 'at': self.at('07:31:00')}, {'pin': '7', 'at': self.at('07:00:00')}])
        Passage.objects.create(institute=self.other, pin='1', at=timezone.now(), student=self.foreign)
        rows = self.client.get('/api/v1/modules/passages/').json()
        self.assertEqual(rows['count'], 2)
        self.assertEqual(self.client.get('/api/v1/modules/passages/', {'end': self.day - timedelta(days=1)}).json()['count'], 0)
        devices = self.client.get('/api/v1/modules/clock-devices/').json()['results']
        self.assertEqual([d['serial'] for d in devices], ['CGK1234567'])
        self.assertNotIn('key_hash', devices[0])
        day = self.client.get('/api/v1/modules/day-presence/', {'group': 'eleves', 'day': self.day}).json()
        self.assertEqual(day['results'][0]['arrival'], '07:31:00')
        self.client.force_login(self.agent('surveillant', role='educateur'))
        self.assertEqual(self.client.get('/api/v1/modules/passages/').json()['count'], 1)
        self.assertEqual(self.client.get('/api/v1/modules/day-presence/', {'group': 'enseignants'}).status_code, 403)
        self.assertEqual(self.client.get('/api/v1/modules/clock-devices/').status_code, 403)

    def test_real_script_recovers_after_a_cut(self):
        relay = load_relay()
        with tempfile.TemporaryDirectory() as folder:
            export = Path(folder, 'export.csv')
            export.write_text(f'PIN;DateTime\n12;{self.at("07:31:00")}\n12;{self.at("16:00:00")}\n', encoding='utf-8')
            values = dict(adresse='https://ecole.test' + RELAY, serie='CGK1234567', cle=self.key)
            base = relay.ouvrir(Path(folder, 'file.sqlite3'))
            self.addCleanup(base.close)
            options = type('Options', (), {'fichier': str(export), 'format_date': ''})

            def cut_after_receipt(values, data=None):
                self.send(data['passages'])
                raise relay.Erreur('coupure')
            with patch('builtins.print'):
                with patch.object(relay, 'appeler', cut_after_receipt), self.assertRaises(relay.Erreur):
                    relay.executer(base, values, options)
                with patch.object(relay, 'appeler', lambda values, data=None: self.send(data['passages']).json()):
                    relay.executer(base, values, options)
            self.assertEqual(Passage.objects.count(), 2)
            self.assertEqual(base.execute('SELECT COUNT(*) FROM passages WHERE envoye = 0').fetchone()[0], 0)
            base.close()


def load_relay():
    spec = importlib.util.spec_from_file_location('relais_pointeuse', pointeuses_vues.RELAY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RelayFileTests(SimpleTestCase):
    def read(self, text, **options):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'x.csv')
            path.write_text(text, encoding='utf-8')
            return [row[:2] for row in load_relay().lire_fichier(path, **options)]

    def test_formats(self):
        expected = [('12', '2027-01-04 07:31:00')]
        self.assertEqual(self.read('PIN;Date;Heure\n12;04/01/2027;07:31\n'), expected)
        self.assertEqual(self.read('       12\t2027-01-04 07:31:00\t1\t0\t1\t0\n'), expected)
        self.assertEqual(self.read('12,01/04/2027 07:31\n', format_date='%m/%d/%Y'), expected)

    def test_bad_line_sends_nothing(self):
        relay = load_relay()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'x.csv')
            path.write_text('12;2027-01-04 07:31\n13;bientôt\n', encoding='utf-8')
            with self.assertRaisesMessage(relay.Erreur, 'Ligne 2'):
                relay.lire_fichier(path)

    def test_key_only_over_https(self):
        relay = load_relay()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'relais.ini')
            path.write_text('[relais]\nadresse = http://ecole.test/\nserie = A123\ncle = 1.x\n', encoding='utf-8')
            with self.assertRaisesMessage(relay.Erreur, 'https'):
                relay.reglages(path)
