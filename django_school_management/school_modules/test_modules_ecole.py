"""Archives, SMS, relances, reliquats et réglages propres à chaque école."""
import base64
import hashlib
import hmac
import io
import os
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Batch, Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result
from django_school_management.students.models import AdmissionStudent, Student

from .finance_lists import carry_balance, previous_balances
from .models import (
    AnnualAcademicResult, AutoReminderSchedule, FeeConfig, FeeReduction, GradeDeadline, PageVisit, PreviousYearBalance,
    SchoolModuleSettings, SMSMessage, SMSTransactionNotification, StudentConductAbsence, TuitionPayment,
    UserModulePermission,
)
from .sms_delivery import arrears, daily, run_reminders, school_scope, send_queued
from .tests import SchoolModulesFixtureMixin
from .views_finance import legacy_balances

User = get_user_model()
TWILIO = dict(TWILIO_ACCOUNT_SID='AC' + 'a' * 32, TWILIO_AUTH_TOKEN='dummy', TWILIO_FROM_NUMBER='+12345678901',
              TWILIO_MESSAGING_SERVICE_SID='', TWILIO_WEBHOOK_URL='')


def url(name, *args):
    return reverse('school_modules:' + name, args=args)


class SchoolCase(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.other = InstituteProfile.objects.create(name='Autre école', active=True, school_code='0287')
        self.foreign_department = Department.objects.create(
            name='6ème Z', short_name='6Z', code=626, institute=self.other, created_by=self.user)
        person = AdmissionStudent.objects.create(
            name='Élève Étranger', fathers_name='P', mothers_name='M', email='x@y.test', current_address='A',
            permanent_address='A', mobile_number='0700000009', guardian_mobile_number='0700000008',
            department_choice=self.foreign_department, choosen_department=self.foreign_department, gender='M',
            admitted=True, paid=True)
        self.foreign = Student.objects.create(
            admission_student=person, roll='099', registration_number='EXT099', semester=self.semester,
            ac_session=self.session, batch=Batch.objects.create(year=self.session, number=9, department=self.foreign_department),
            guardian_mobile='0700000008', admitted_by=self.user)

    def agent(self, name='agent', role='academic_officer', school=None, **permission):
        user = User.objects.create_user(username=name, password='Zk8!pomme-verte', requested_role=role,
                                        approval_status='a', institute=school or self.institute)
        if permission:
            UserModulePermission.objects.create(user=user, **permission)
        return user


class ArchiveTests(SchoolCase):
    def test_only_own_school(self):
        TuitionPayment.objects.create(student=self.foreign, amount=99000, receipt_number='EXT-1')
        TuitionPayment.objects.create(student=self.student, amount=5000, receipt_number='OWN-1', ac_session=self.session)
        page = self.client.get(url('archives_hub'), {'session': self.session.pk})
        self.assertContains(page, 'Koné Awa')
        self.assertNotContains(page, 'Étranger')
        page = self.client.get(url('archives_hub'), {'session': self.session.pk, 'vue': 'versements'})
        self.assertContains(page, 'OWN-1')
        self.assertNotContains(page, 'EXT-1')
        self.assertEqual(page.context['total'], 5000)
        unused = AcademicSession.objects.create(year=1999, created_by=self.user)
        self.assertEqual(self.client.get(url('archives_hub'), {'session': unused.pk}).status_code, 403)

    def test_class_of_the_year_and_results(self):
        old = AcademicSession.objects.create(year=2023, created_by=self.user)
        AnnualAcademicResult.objects.create(
            institute=self.institute, student=self.student, academic_session=old, level_code='6ème',
            classe_label='6ème Ancienne', mga=Decimal('13.25'), council_decision='admis', validation_status='validated')
        page = self.client.get(url('archives_hub'), {'session': old.pk, 'vue': 'resultats'})
        self.assertContains(page, '6ème Ancienne')
        self.assertContains(page, '13,25')
        export = self.client.get(url('archives_hub'), {'session': old.pk, 'vue': 'resultats', 'export': 1})
        self.assertIn('spreadsheetml', export['Content-Type'])

    def test_archive_login_is_limited(self):
        data = dict(action='add_archive_login', username='lecteur', password='123456', years=[self.session.pk])
        self.client.post(url('archives_hub'), data)
        self.assertFalse(User.objects.filter(username='lecteur').exists())
        self.client.post(url('archives_hub'), dict(data, password='Zk8!pomme-verte'))
        reader = User.objects.get(username='lecteur')
        self.assertEqual(reader.institute, self.institute)
        self.client.force_login(reader)
        page = self.client.get(url('archives_hub'))
        self.assertContains(page, 'Koné Awa')
        self.assertNotContains(page, 'vue=versements')
        self.assertEqual(self.client.get(url('archives_hub'), {'vue': 'versements'}).status_code, 403)
        self.assertEqual(self.client.get(url('archives_hub'), {'export': 1}).status_code, 403)
        self.assertEqual(self.client.post(url('archives_hub'), data).status_code, 403)
        for name in ('notes_hub', 'comptabilite_hub', 'sms_hub', 'inscription_hub', 'recherche_globale'):
            self.assertEqual(self.client.get(url(name)).status_code, 403, name)

    def test_foreign_and_plain_agents(self):
        self.agent('voisin', school=self.other)
        page = self.client.post(url('archives_hub'), dict(action='add_archive_login', username='voisin'), follow=True)
        self.assertContains(page, 'indisponible')
        self.assertFalse(UserModulePermission.objects.filter(user__username='voisin').exists())
        clerk = self.agent('scolarite')
        self.client.post(url('archives_hub'), dict(action='add_archive_login', username='scolarite'))
        rights = UserModulePermission.objects.get(user=clerk)
        self.assertIn('notes', rights.allowed_modules)
        self.assertEqual(rights.archive_sessions, ['2025 - 2026'])
        self.client.post(url('archives_hub'), dict(action='remove_archive_login', user_id=clerk.pk))
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(url('archives_hub')).status_code, 403)
        self.client.force_login(self.agent('sansdroit'))
        self.assertEqual(self.client.get(url('archives_hub')).status_code, 403)


@patch.dict(os.environ, TWILIO)
class SmsTests(SchoolCase):
    def setUp(self):
        super().setUp()
        mock = patch('django_school_management.school_modules.sms_delivery.requests.post')
        self.post = mock.start()
        self.addCleanup(mock.stop)
        self.reply(201, sid='SM1')

    def reply(self, status, **payload):
        self.post.return_value.status_code = status
        self.post.return_value.json.return_value = payload

    def message(self, **data):
        return SMSMessage.objects.create(**{**dict(institute=self.institute, recipient_phone='07 00 00 00 02',
                                                   body='Bonjour', student=self.student), **data})

    def test_nothing_leaves_without_request(self):
        old = self.message()
        SMSTransactionNotification.objects.create(student=self.student, notification_type='overdue',
                                                  recipient_phone='0700000002', body='Ancien')
        daily()
        self.post.assert_not_called()
        self.client.post(url('sms_hub'), dict(action='send_queue', message=[old.pk]))
        old.refresh_from_db()
        self.assertEqual((old.status, old.provider_id, old.recipient_phone), ('sent', 'SM1', '+2250700000002'))
        self.assertEqual(self.post.call_args.kwargs['data']['To'], '+2250700000002')
        self.client.post(url('sms_hub'), dict(action='send_queue', message=[old.pk]))
        self.post.assert_called_once()

    def test_other_school_untouched(self):
        foreign = self.message(institute=self.other)
        self.client.post(url('sms_hub'), dict(action='send_queue', message=[foreign.pk]))
        self.client.post(url('sms_hub'), dict(action='send_queue', scope='all'))
        self.client.post(url('sms_hub'), dict(action='cancel_sms', message=[foreign.pk]))
        foreign.refresh_from_db()
        self.assertEqual((foreign.status, foreign.queued_at), ('pending', None))
        self.post.assert_not_called()

    def test_failures_are_reported(self):
        import requests
        bad = self.message(recipient_phone='12')
        self.client.post(url('sms_hub'), dict(action='send_queue', message=[bad.pk]))
        bad.refresh_from_db()
        self.assertEqual((bad.status, bad.error), ('failed', 'Numéro de téléphone invalide.'))
        self.reply(400, code=21610)
        refused = self.message()
        self.client.post(url('sms_hub'), dict(action='send_queue', message=[refused.pk]))
        refused.refresh_from_db()
        self.assertEqual(refused.status, 'failed')
        self.assertIn('21610', refused.error)
        self.post.side_effect = requests.Timeout()
        lost = self.message()
        self.client.post(url('sms_hub'), dict(action='send_queue', message=[lost.pk]))
        lost.refresh_from_db()
        self.assertEqual(lost.status, 'unknown')
        # Un sort incertain n'est jamais renvoyé, même sur demande groupée.
        calls = self.post.call_count
        self.client.post(url('sms_hub'), dict(action='send_queue', message=[lost.pk]))
        self.assertEqual(self.post.call_count, calls)
        self.assertContains(self.client.get(url('sms_hub')), '21610')

    def test_throttle_then_retry_and_expiry(self):
        self.reply(429)
        item = self.message(queued_at=timezone.now())
        scope = SMSMessage.objects.filter(pk=item.pk)
        self.assertEqual(send_queued(scope, 2), (0, 1))
        for _ in range(3):
            send_queued(scope, 2)
        item.refresh_from_db()
        self.assertEqual((item.status, item.attempts), ('failed', 4))
        late = self.message(queued_at=timezone.now() - timedelta(days=6))
        send_queued(SMSMessage.objects.filter(pk=late.pk), 2)
        late.refresh_from_db()
        self.assertEqual(late.status, 'failed')

    def test_without_provider(self):
        item = self.message()
        with patch.dict(os.environ, TWILIO_AUTH_TOKEN=''):
            page = self.client.post(url('sms_hub'), dict(action='send_queue', message=[item.pk]), follow=True)
        self.assertContains(page, 'rien n’a été envoyé')
        item.refresh_from_db()
        self.assertEqual((item.status, item.queued_at), ('pending', None))

    def test_monthly_reminder_once_and_isolated(self):
        FeeConfig.objects.create(department=self.foreign_department, statut='Non Affecté', scolarite_annuelle=70000)
        FeeConfig.objects.create(department=self.department, statut='Non Affecté', droit_inscription=20000, scolarite_annuelle=80000)
        today = timezone.localdate().replace(day=20)
        AutoReminderSchedule.objects.create(title='Ancienne', day_of_month=1, created_by=self.user)
        item = AutoReminderSchedule.objects.create(
            title='Relance', day_of_month=15, institute=self.institute, message_template='Solde {eleve} : {montant}')
        TuitionPayment.objects.create(student=self.student, amount=1000, receipt_number='R1', payment_type='inscription')
        expected = arrears(school_scope(self.institute), self.session)[0][1]
        self.assertEqual(run_reminders(today.replace(day=14)), 0)
        self.assertEqual(run_reminders(today), 1)
        self.assertEqual(run_reminders(today.replace(day=21)), 0)
        sms = SMSMessage.objects.get()
        self.assertEqual((sms.institute, sms.student, sms.body),
                         (self.institute, self.student, f'Solde Kone Awa : {expected:.0f}'))
        item.refresh_from_db()
        self.assertEqual(item.last_run_on, today)

    def test_reminder_screen(self):
        hub = url('comptabilite_hub')
        self.client.post(hub, dict(action='add_reminder', title='X', day_of_month='abc'))
        self.assertFalse(AutoReminderSchedule.objects.exists())
        self.client.post(hub, dict(action='add_reminder', title='X', day_of_month='1'))
        item = AutoReminderSchedule.objects.get()
        self.assertEqual((item.institute, item.last_run_on), (self.institute, timezone.localdate()))
        self.client.post(hub, dict(action='toggle_reminder', reminder_id=item.pk))
        item.refresh_from_db()
        self.assertFalse(item.is_active)
        foreign = AutoReminderSchedule.objects.create(title='Ailleurs', institute=self.other)
        self.assertEqual(self.client.post(hub, dict(action='toggle_reminder', reminder_id=foreign.pk)).status_code, 404)
        self.assertNotContains(self.client.get(url('fiche_preparametrage')), 'Ailleurs')

    def receive(self, data, token='dummy'):
        address = 'http://testserver' + url('receive_sms')
        text = address + ''.join(key + data[key] for key in sorted(data))
        signature = base64.b64encode(hmac.new(token.encode(), text.encode(), hashlib.sha1).digest()).decode()
        return self.client.post(url('receive_sms'), data, HTTP_X_TWILIO_SIGNATURE=signature)

    def test_inbound(self):
        self.message(status='sent', sent_at=timezone.now(), recipient_phone='+2250700000002')
        self.client.logout()
        data = dict(From='+2250700000002', Body='Merci', MessageSid='SMin', AccountSid=TWILIO['TWILIO_ACCOUNT_SID'])
        self.assertEqual(self.receive(data, 'faux').status_code, 404)
        self.assertEqual(self.client.post(url('receive_sms'), data).status_code, 404)
        self.assertEqual(self.receive(data).status_code, 200)
        self.receive(data)
        self.receive(dict(data, From='+2250799999999', MessageSid='SMinconnu'))
        reply = SMSMessage.objects.get(direction='inbound')
        self.assertEqual((reply.institute, reply.student, reply.body), (self.institute, self.student, 'Merci'))
        self.client.force_login(self.user)
        self.assertContains(self.client.get(url('sms_hub')), 'Merci')

    def test_messages_from_data(self):
        page = url('sms_from_data')
        room = f'{self.department.pk}:'
        month = timezone.localdate().strftime('%Y-%m')
        self.institute.current_session = self.session
        self.institute.save()
        StudentConductAbsence.objects.create(student=self.student, month_label=month, absence_hours=6, trimestre=1)
        data = dict(type='absence', classe=room, mois=month)
        preview = self.client.get(page, data)
        self.assertContains(preview, 'Kone Awa : 6 h d&#x27;absence')
        self.assertFalse(SMSMessage.objects.exists())
        self.client.post(page, dict(data, eleve=[self.student.pk, self.foreign.pk]))
        sms = SMSMessage.objects.get()
        self.assertEqual((sms.category, sms.status, sms.queued_at), ('absence', 'pending', None))
        self.client.post(page, dict(data, eleve=[self.student.pk]))
        self.assertEqual(SMSMessage.objects.count(), 1)
        average = dict(type='moyenne', classe=room, trimestre=1)
        self.assertContains(self.client.get(page, average), 'Aucune donnée')
        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, theory_marks=14)
        self.assertContains(self.client.get(page, average), 'moyenne du trimestre 1 14.00/20')
        self.assertContains(self.client.get(page, dict(type='absence', classe=f'{self.foreign_department.pk}:', mois=month)),
                            'Choisissez une classe')
        self.client.force_login(self.agent('caisse', 'accountant'))
        self.assertEqual(self.client.get(page).status_code, 403)
        self.assertNotContains(self.client.get(url('sms_hub')), '6 h d')
        self.post.assert_not_called()


class FinanceListTests(SchoolCase):
    def test_lists_are_scoped(self):
        TuitionPayment.objects.create(student=self.foreign, amount=700, receipt_number='EXT-1')
        TuitionPayment.objects.create(student=self.student, amount=500, receipt_number='OWN-1')
        for kind in ('versements', 'supprimes', 'reductions', 'abandons', 'sans-versement', 'reliquats',
                     'reliquats-passes', 'depenses', 'nature'):
            page = self.client.get(url('finance_list', kind))
            self.assertEqual(page.status_code, 200, kind)
            self.assertNotContains(page, 'Étranger')
            self.assertEqual(self.client.get(url('finance_list', kind), {'export': 1}).status_code, 200)
        self.assertContains(self.client.get(url('finance_list', 'versements'), {'q': 'awa'}), 'OWN-1')
        self.assertEqual(self.client.get(url('finance_list', 'inconnu')).status_code, 404)
        self.client.force_login(self.agent('surveillant', 'educateur'))
        self.assertEqual(self.client.get(url('finance_list', 'versements')).status_code, 403)

    def test_drop_reinstate_and_cancelled_reduction(self):
        hub = url('comptabilite_hub')
        self.client.post(hub, dict(action='mark_dropped', student_id=self.student.pk))
        self.assertContains(self.client.get(url('finance_list', 'abandons')), 'Koné Awa')
        self.client.post(hub, dict(action='reinstate', student_id=self.student.pk))
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_dropped)
        self.assertEqual(self.client.post(hub, dict(action='reinstate', student_id=self.foreign.pk)).status_code, 404)
        item = FeeReduction.objects.create(student=self.student, amount=100, reduction_type='inscription')
        self.client.post(hub, dict(action='cancel_reduction', reduction_id=item.pk))
        item.refresh_from_db()
        self.assertEqual(item.cancelled_by, self.user)
        self.client.post(hub, dict(action='add_inkind', student=self.student.pk, quantity='abc'))
        self.assertContains(self.client.get(url('finance_list', 'nature')), 'Aucune ligne')

    def test_debt_follows_reenrollment(self):
        FeeConfig.objects.create(department=self.department, statut='Non Affecté', droit_inscription=20000, scolarite_annuelle=80000)
        space = school_scope(self.institute)
        TuitionPayment.objects.create(student=self.student, amount=1000, receipt_number='A', payment_type='inscription')
        before = next(legacy_balances(space))
        new = AcademicSession.objects.create(year=2026, created_by=self.user)
        carry_balance(self.institute, self.student, new)
        self.student.ac_session = new
        self.student.save()
        space.session = new
        row = next(previous_balances(space))
        self.assertEqual((row[1], row[4]), (self.session, before['reste']))
        # Le versement de l'an passé ne solde pas l'année nouvelle.
        self.assertEqual(next(legacy_balances(space))['paid'], 0)
        self.client.post(url('comptabilite_hub'), dict(
            action='record_payment', student=self.student.pk, amount=int(before['reste']), payment_type='inscription',
            ac_session=self.session.pk))
        self.assertEqual(list(previous_balances(space)), [])
        self.assertEqual(PreviousYearBalance.objects.count(), 1)


class SchoolSettingTests(SchoolCase):
    def test_calendar_and_modes_are_per_school(self):
        GradeDeadline.objects.update_or_create(institute=None, trimestre=1, defaults=dict(is_locked=False))
        self.client.post(url('notes_hub'), dict(action='toggle_lock_trimestre', trimestre=1))
        self.assertTrue(GradeDeadline.calendar(self.institute)[1].is_locked)
        self.assertFalse(GradeDeadline.calendar(self.other)[1].is_locked)
        self.client.post(url('toggle_conduite_moyenne'), dict(include_conduite='on'))
        self.assertTrue(SchoolModuleSettings.for_school(self.institute).include_conduite_in_average)
        self.assertFalse(SchoolModuleSettings.for_school(self.other).include_conduite_in_average)
        self.assertEqual(self.client.post(url('parametrage_hub'), dict(action='update_mode', saisie_mode='x')).status_code, 403)

    def test_split_terms(self):
        page = url('grade_deadlines')
        data = dict(action='split', rentree='2025-09-08', arret_1='2025-12-05', arret_2='2026-03-13',
                    arret_3='2026-06-05', delai=5)
        self.client.post(page, dict(data, arret_2='2025-10-01'))
        self.assertFalse(GradeDeadline.objects.filter(institute=self.institute).exists())
        self.client.post(page, data)
        terms = GradeDeadline.calendar(self.institute)
        self.assertEqual([(t.start_date, t.end_date, t.entry_deadline) for t in (terms[1], terms[2])], [
            (date(2025, 9, 8), date(2025, 12, 5), date(2025, 12, 10)),
            (date(2025, 12, 6), date(2026, 3, 13), date(2026, 3, 18))])
        self.assertFalse(GradeDeadline.objects.filter(institute=self.other).exists())
        reply = self.client.post(url('notes_hub'), {
            'action': 'save_evaluation', 'department': self.department.pk, 'semester': self.semester.pk,
            'subject': self.subject.pk, 'date': '2026-01-10', 'scale': '20', f'mark_{self.student.pk}': '12'}, follow=True)
        self.assertContains(reply, 'hors du trimestre 1')

    def test_input_mode_enforced(self):
        grade = dict(action='save_single', student=self.student.pk, semester=self.semester.pk, subject=self.subject.pk,
                     raw_score='12', scale='20')
        self.client.post(url('parametrage_hub'), dict(action='update_mode', saisie_mode='notes', bulletin_cycle='1'))
        self.client.post(url('notes_hub'), grade)
        self.assertFalse(Result.objects.exists())
        self.client.post(url('parametrage_hub'), dict(action='update_mode', saisie_mode='mixte', bulletin_cycle='1'))
        self.client.post(url('notes_hub'), grade)
        self.assertEqual(Result.objects.get().total_marks, 12)

    def test_excel_grades(self):
        import openpyxl
        book = openpyxl.Workbook()
        book.active.append(['Matricule', 'Moyenne'])
        book.active.append(['MAT001', 13.5])
        book.active.append(['EXT099', 19])
        stream = io.BytesIO()
        book.save(stream)
        self.client.post(url('notes_hub'), dict(
            action='import_grades_csv', semester=self.semester.pk, subject=self.subject.pk, scale='20',
            csv_file=SimpleUploadedFile('notes.xlsx', stream.getvalue())))
        self.assertEqual(Result.objects.get().student, self.student)

    def test_missing_grades_are_not_zero(self):
        data = dict(export_type='moyennes_annuelles', file_format='csv')
        text = self.client.post(url('exports_excel_hub') + '?autres=1', data).content.decode('utf-8-sig')
        self.assertIn('Non classé', text)
        self.assertNotIn('Redouble', text)
        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, theory_marks=8)
        # Une année incomplète, ou sans résultat validé, ne donne aucune décision.
        text = self.client.post(url('exports_excel_hub') + '?autres=1', data).content.decode('utf-8-sig')
        self.assertIn('Année incomplète', text)
        text = self.client.post(url('exports_excel_hub'), dict(data, export_type='cio', trimestre='2')).content.decode('utf-8-sig')
        self.assertIn('Non classé', text)
        self.assertEqual(self.client.post(url('exports_excel_hub'), dict(data, date_start='x')).status_code, 400)

    def test_visits(self):
        self.client.get(url('notes_hub'), {'q': 'secret'})
        self.client.get(url('notes_hub'))
        visit = PageVisit.objects.get(route='notes_hub')
        self.assertEqual((visit.hits, visit.institute, visit.user), (2, self.institute, self.user))
        self.assertContains(self.client.get(url('login_history')), 'Saisie des notes')
        PageVisit.objects.create(institute=self.other, user=self.other_user, route='archives_hub', day=date.today(),
                                 last_at=timezone.now())
        self.assertNotContains(self.client.get(url('login_history')), 'prof_qa')

    def test_password_rules(self):
        self.client.post(url('password_activation'), dict(user_id=self.other_user.pk, new_password='123456',
                                                          confirm_password='123456'))
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.post(url('password_activation'), dict(user_id=self.other_user.pk, new_password='123456',
                                                          confirm_password='123456'))
        self.other_user.refresh_from_db()
        self.assertTrue(self.other_user.check_password('Password123!'))
