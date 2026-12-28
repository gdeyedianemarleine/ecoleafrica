"""Subvention de l'État, autorisations, examens nationaux et échéances : règles, droits et cloisonnement."""
from datetime import date, timedelta
from io import BytesIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from openpyxl import load_workbook
from pypdf import PdfReader

from django_school_management.academics.models import AcademicSession, Department
from django_school_management.teachers.models import Teacher
from .assistant import Assistant
from .models import (
    AuthorizationDocument, DailyAttendance, DemarcheOfficielle, ExamRegistration, ExamStateFee, FeeInvoice, Filiere,
    OfficialAuthorization, OfficialDeadline, SchoolConfiguration, SchoolPolicy, StudentExtendedProfile, SubsidyLine,
    SubsidyMovement, SubsidyRate, SubsidyStatement, TuitionPayment, UserMenuPermission,
)
from .test_modules_ecole import SchoolCase, url
from .workspace import Workspace

TODAY = date(2025, 12, 10)
PDF = b'%PDF-1.4 piece secrete'


class ObligationCase(SchoolCase):
    def setUp(self):
        super().setUp()
        clock = patch('django.utils.timezone.localdate', side_effect=lambda value=None, *a: value.date() if value else TODAY)
        clock.start()
        self.addCleanup(clock.stop)
        for school in (self.institute, self.other):
            school.current_session = self.session
            school.save()

    def classroom(self, name, code, school=None):
        return Department.objects.create(name=name, short_name=name[:5], code=code, institute=school or self.institute,
                                         created_by=self.user)

    def affect(self, *students):
        for student in students:
            StudentExtendedProfile.objects.update_or_create(student=student, defaults={'statut_affecte': 'Affecté'})

    def found(self, user=None):
        request = RequestFactory().get('/')
        request.user, request.session = user or self.user, {}
        return {alert.key: alert for alert in Assistant(Workspace(request)).alerts()}

    def roles(self, name, *args, allowed=(), refused=()):
        for role, code in [*((r, 200) for r in allowed), *((r, 403) for r in refused)]:
            self.client.force_login(self.agent(f'x_{role}_{name}', role))
            self.assertEqual(self.client.get(url(name, *args)).status_code, code, role)
        self.client.force_login(self.user)


class SubsidyTests(ObligationCase):
    def setUp(self):
        super().setUp()
        self.page = url('subventions')
        self.affect(self.student, self.foreign)
        self.second = self.add_pupil(self.classroom('3ème A', 301))
        self.affect(self.second)
        self.plain = self.add_pupil(self.classroom('5ème A', 501))

    def rate(self, amount, *levels):
        return self.client.post(self.page, dict(action='set_rates', ac_session=self.session.pk, amount=amount,
                                                reference='Convention n° 12', levels=levels))

    def prepare(self, label='1er versement', share='1/3', **data):
        self.client.post(self.page, dict(action='add_statement', label=label, share=share,
                                         reference_date='2025-10-15', **data))
        return SubsidyStatement.objects.get(label=label)

    def act(self, statement, action, **data):
        return self.client.post(url('subvention', statement.pk), dict(action=action, **data), follow=True)

    def closed(self):
        self.rate(100000, '6eme', '3eme')
        statement = self.prepare(share='1/1')
        self.act(statement, 'close')
        statement.refresh_from_db()
        return statement

    def test_statement_keeps_only_assigned_pupils_and_freezes_amounts(self):
        page = self.client.get(self.page)
        self.assertContains(page, 'Montant à saisir pour cette année : 6ème, 3ème')
        self.assertEqual(SubsidyRate.objects.count(), 0)
        self.rate(100000, '6eme')
        statement = self.prepare()
        self.assertEqual(set(statement.lines.values_list('student_id', flat=True)), {self.student.pk, self.second.pk})
        self.assertContains(self.act(statement, 'close'), 'Saisissez d’abord le montant officiel pour : 3ème')
        self.rate(140000, '3eme')
        self.act(statement, 'close')
        self.assertEqual({x.level: x.amount for x in statement.lines.all()}, {'6eme': 33333, '3eme': 46667})
        self.rate(200000, '6eme', '3eme')
        self.assertEqual(self.client.get(self.page).context['totals']['expected'], 80000)
        for action in ('refresh', 'close', 'exclude'):
            self.assertEqual(self.act(statement, action, line=1, reason='x').status_code, 403)

    def test_one_amount_for_every_class_of_a_level(self):
        for code, name in ((801, 'CM2 A'), (802, 'CM2 B'), (803, 'Tle D 2')):
            self.affect(self.add_pupil(self.classroom(name, code)))
        self.rate(1000, 'CM2', 'TleD')
        self.assertEqual(set(self.prepare().lines.values_list('level', flat=True)), {'6eme', '3eme', 'CM2', 'TleD'})

    def test_shares_never_exceed_the_year(self):
        self.prepare('A', '2/3')
        self.assertEqual(self.prepare('B', '1/2').lines.count(), 0)
        self.assertEqual(self.prepare('C', '1/3').lines.count(), 2)
        first = SubsidyStatement.objects.get(label='A')
        line = first.lines.get(student=self.student)
        self.act(first, 'exclude', line=line.pk, reason='')
        line.refresh_from_db()
        self.assertFalse(line.excluded)
        self.act(first, 'exclude', line=line.pk, reason='Absent')
        self.prepare('D', '2/3')
        self.assertContains(self.act(first, 'include', line=line.pk), 'couvrent déjà')
        line.refresh_from_db()
        self.assertTrue(line.excluded)

    def test_presence_flags_and_choices_survive_refresh(self):
        DailyAttendance.objects.create(institute=self.institute, student=self.student, department=self.department,
                                       day=date(2025, 10, 15), status='absent', recorded_by=self.user)
        self.second.is_dropped = True
        self.second.save()
        statement = self.prepare()
        gone, absent = statement.lines.get(student=self.second), statement.lines.get(student=self.student)
        self.assertTrue(gone.excluded)
        self.assertIn('Absent à l’appel', absent.flag)
        self.act(statement, 'include', line=gone.pk)
        self.act(statement, 'exclude', line=absent.pk, reason='Parti en août')
        self.act(statement, 'refresh')
        self.assertEqual({x.student_id: (x.excluded, x.reason) for x in statement.lines.all()},
                         {self.second.pk: (False, ''), self.student.pk: (True, 'Parti en août')})
        DemarcheOfficielle.objects.create(institute=self.institute, student=self.student, type='renoncement',
                                          statut='valide', date=date(2025, 9, 10))
        self.assertIn('Renoncement validé', self.prepare('Autre').lines.get(student=self.student).flag)

    def test_movements_gap_and_cancellation(self):
        statement = self.closed()
        data = dict(kind='mandate', date='2025-11-20', amount=150000, reference='M-1')
        self.act(statement, 'add_movement', **data)
        self.assertContains(self.act(statement, 'add_movement', **dict(data, reference='m-1')), 'déjà enregistrée')
        self.assertContains(self.act(statement, 'add_movement', **dict(data, reference='F', date='2026-01-01')), 'future')
        self.assertContains(self.act(statement, 'add_movement', **dict(data, reference='F', date='2025-01-01')), 'précéder')
        self.assertContains(self.act(statement, 'add_movement', **dict(data, reference='F', amount=0)), 'errorlist')
        self.act(statement, 'add_movement', **dict(data, kind='payment', amount=120000, reference='V-1'))
        self.assertEqual(self.client.get(self.page).context['totals'],
                         {'expected': 200000, 'mandated': 150000, 'received': 120000, 'gap': 80000})
        self.assertIn('subvention-mandats', self.found())
        self.assertContains(self.act(statement, 'cancel', reason='Erreur'), 'Annulez d’abord')
        move = SubsidyMovement.objects.get(kind='payment')
        self.act(statement, 'cancel_movement', movement=move.pk, reason='Doublon')
        self.assertEqual(self.client.get(self.page).context['totals']['received'], 0)
        self.assertEqual(SubsidyMovement.objects.count(), 2)

    def test_state_money_never_touches_families(self):
        statement = self.closed()
        TuitionPayment.objects.create(student=self.student, amount=5000, receipt_number='R1', ac_session=self.session)
        before = self.client.get(url('comptabilite_hub')).context
        payments = TuitionPayment.objects.count()
        self.act(statement, 'add_movement', kind='payment', date='2025-11-20', amount=90000, reference='V-9')
        page = self.client.get(url('comptabilite_hub'))
        self.assertEqual(page.context['total_recettes'], before['total_recettes'])
        self.assertEqual(page.context['solde_net'], before['solde_net'])
        self.assertEqual(page.context['recettes_etat'], 90000)
        self.assertEqual(TuitionPayment.objects.count(), payments)
        self.assertFalse(FeeInvoice.objects.exists())
        self.assertNotIn('factures', self.found())
        self.assertContains(self.client.get(url('finance_list', 'etat')), 'V-9')
        self.assertNotContains(self.client.get(url('finance_list', 'versements')), 'V-9')

    def test_exports(self):
        self.student.admission_student.name = '=Awa <b>'
        self.student.admission_student.save()
        statement = self.closed()
        book = self.client.get(url('subvention', statement.pk), {'export': 'excel'})
        rows = list(load_workbook(BytesIO(book.content)).active.iter_rows(values_only=True))
        self.assertEqual({row[5] for row in rows[1:]}, {100000})
        self.assertIn('=Awa <b>', [row[1] for row in rows])
        pdf = self.client.get(url('subvention', statement.pk), {'export': 'pdf'})
        text = PdfReader(BytesIO(pdf.content)).pages[0].extract_text()
        self.assertIn('=Awa <b>', text)
        self.assertIn('200 000 FCFA', text)
        self.assertNotIn('PROVISOIRE', text)

    def test_carried_amount_from_an_earlier_year(self):
        old = AcademicSession.objects.create(year=2023, created_by=self.user)
        data = dict(action='add_carried', ac_session=old.pk, label='Solde 2023', reference_date='2024-06-01', carried=500000)
        self.assertContains(self.client.post(self.page, data), 'errorlist')
        self.client.post(self.page, dict(data, note='État papier n° 4'))
        self.assertEqual(self.client.get(self.page).context['totals']['gap'], 500000)
        self.assertEqual(self.client.get(url('subvention', SubsidyStatement.objects.get().pk)).status_code, 200)

    def test_other_school_roles_and_closed_year(self):
        foreign = SubsidyStatement.objects.create(institute=self.other, ac_session=self.session, label='Ailleurs', share='1/1',
                                                  reference_date=TODAY)
        self.assertNotContains(self.client.get(self.page), 'Ailleurs')
        for response in (self.client.get(url('subvention', foreign.pk)), self.act(foreign, 'close')):
            self.assertEqual(response.status_code, 404)
        mine = self.prepare()
        other_line = SubsidyLine.objects.create(statement=foreign, student=self.foreign, name='X', classroom='Y', level='Z')
        self.assertEqual(self.act(mine, 'exclude', line=other_line.pk, reason='x').status_code, 404)
        self.roles('subventions', allowed=['comptable', 'econome'], refused=['caissiere', 'secretaire', 'teacher'])
        self.client.force_login(self.agent('caisse', 'caissiere'))
        self.assertEqual(self.client.get(url('finance_list', 'etat')).status_code, 404)
        self.assertNotContains(self.client.get(url('comptabilite_hub')), 'Subvention de l’État reçue')
        self.client.force_login(self.user)
        SchoolPolicy.objects.update_or_create(institute=self.institute, defaults={'finance_mode': 'closed'})
        self.assertEqual(self.act(mine, 'refresh').status_code, 403)
        self.assertEqual(self.client.get(self.page).status_code, 200)


class AuthorizationTests(ObligationCase):
    def setUp(self):
        super().setUp()
        self.page = url('autorisations')
        self.data = dict(action='add_item', kind='ouverture', number='N-77', authority='Ministère',
                         issued_on='2020-01-05', remind_days=60)

    def test_document_is_encrypted_and_stays_in_the_school(self):
        self.client.post(self.page, dict(self.data, file=SimpleUploadedFile('a.pdf', PDF)))
        document = AuthorizationDocument.objects.get()
        self.assertNotIn(b'secrete', bytes(document.content))
        page = self.client.get(url('autorisation_piece', document.pk))
        self.assertEqual((page.content, page['X-Content-Type-Options']), (PDF, 'nosniff'))
        self.client.force_login(self.agent('voisin', 'admin', self.other))
        self.assertEqual(self.client.get(url('autorisation_piece', document.pk)).status_code, 404)
        self.assertNotContains(self.client.get(self.page), 'N-77')
        self.assertEqual(self.client.post(self.page, dict(self.data, action='edit_item', item=document.authorization_id)
                                          ).status_code, 404)
        self.assertEqual(self.client.post(self.page, dict(action='delete_document', document=document.pk)).status_code, 404)

    def test_invalid_input(self):
        for change in ({'expires_on': '2019-01-01'}, {'issued_on': '2026-01-01'}, {'kind': 'autre'}, {'kind': 'enseigner'},
                       {'file': SimpleUploadedFile('a.pdf', b'<html>')}):
            self.assertContains(self.client.post(self.page, dict(self.data, **change)), 'errorlist')
        self.assertFalse(OfficialAuthorization.objects.exists())

    def test_people_register_needs_its_own_right(self):
        stranger = Teacher.objects.create(employee_id='EXT', name='Externe', designation=self.designation, mobile='1',
                                          email='e@x.test', institute=self.other, created_by=self.user)
        data = dict(self.data, registre='personnes', kind='enseigner', who=f't{self.teacher.pk}')
        page = self.client.get(self.page, {'registre': 'personnes'})
        self.assertEqual(page.context['bare'], [self.teacher.name])
        self.assertContains(self.client.post(self.page, dict(data, who=f't{stranger.pk}')), 'errorlist')
        self.client.post(self.page, dict(data, file=SimpleUploadedFile('a.pdf', PDF), expires_on='2025-12-20'))
        item = OfficialAuthorization.objects.get()
        self.assertEqual((item.holder, item.teacher, item.person), (self.teacher.name, self.teacher, True))
        self.assertIn('autorisations', self.found())
        director = self.agent('directeur', 'director')
        UserMenuPermission.objects.create(user=director, institute=self.institute, menu_item='personnel', granted=False)
        self.client.force_login(director)
        self.assertEqual(self.client.get(self.page).status_code, 200)
        self.assertEqual(self.client.get(self.page, {'registre': 'personnes'}).status_code, 403)
        self.assertEqual(self.client.get(url('autorisation_piece', AuthorizationDocument.objects.get().pk)).status_code, 404)
        self.assertNotIn('autorisations', self.found(director))
        self.roles('autorisations', refused=['secretaire', 'econome', 'teacher', 'informaticien'])

    def test_alerts_then_archive(self):
        self.client.post(self.page, dict(self.data, expires_on='2025-12-09'))
        self.assertEqual(self.found()['autorisations-expirees'].count, 1)
        item = OfficialAuthorization.objects.get()
        self.client.post(self.page, dict(action='archive', item=item.pk, reason=''))
        self.assertIn('autorisations-expirees', self.found())
        self.client.post(self.page, dict(action='archive', item=item.pk, reason='Renouvelée'))
        self.assertNotIn('autorisations-expirees', self.found())
        self.assertContains(self.client.get(self.page, {'etat': 'archives'}), 'Renouvelée')

    def test_agreement_already_configured_is_offered(self):
        SchoolConfiguration.objects.create(institute=self.institute, agrement='AG-9', date_agrement=date(2011, 1, 1))
        self.assertContains(self.client.get(self.page), 'AG-9')
        self.assertContains(self.client.get(self.page, {'reprendre': 1}), 'value="AG-9"')


class ExamTests(ObligationCase):
    def setUp(self):
        super().setUp()
        self.page = url('inscriptions_examens')
        self.third = self.add_pupil(self.classroom('3ème A', 301))

    def post(self, action, student=None, **data):
        return self.client.post(self.page, dict(dict(action=action, examen='BEPC', **data), **(
            {'eleve': student.pk} if student else {})), follow=True)

    def item(self):
        return ExamRegistration.objects.get(student=self.third)

    def test_candidates_by_class(self):
        for code, name in enumerate(['CM2 A', 'Tle D 1', 'CAP 3 Couture', 'CAP 2 Couture', 'BEP 1 Froid', '1ère D 1'], 700):
            self.add_pupil(self.classroom(name, code))
        page = self.client.get(self.page)
        self.assertEqual(page.context['exams'], ['CEPE', 'BEPC', 'BAC', 'CAP'])
        self.assertEqual(page.context['unknown'], ['BEP 1 Froid'])
        Filiere.objects.create(institute=self.institute, nom='Froid', diplome='BEP', sigle='Froid', annees=1)
        self.assertIn('BEP', self.client.get(self.page).context['exams'])
        self.assertEqual(self.client.get(self.page, {'examen': 'BT'}).status_code, 404)

    def test_steps_follow_the_proofs(self):
        self.assertEqual(self.found()['examens-demarches'].count, 1)
        paid = dict(online_on='2025-11-01', paid_on='2025-11-05', paid_amount=2000, receipt='TP-1')
        self.assertContains(self.post('save', self.third, paid_on='2025-11-05'), 'vont ensemble')
        self.assertContains(self.post('save', self.third, **dict(paid, validated_on='2025-11-09')), 'Une validation suit')
        self.post('save', self.third, **paid)
        self.assertEqual(self.item().status, 'paid')
        self.assertEqual(self.found()['examens-recus'].count, 1)
        self.post('validate', eleves=[self.third.pk], date='2025-11-09')
        self.assertEqual(self.item().status, 'paid')
        self.post('check', eleves=[self.third.pk])
        self.assertEqual((self.item().status, self.item().checked_by), ('checked', self.user))
        self.post('save', self.third, **dict(paid, receipt='TP-2'))
        self.assertEqual((self.item().status, self.item().checked_at), ('paid', None))
        self.post('check', eleves=[self.third.pk])
        self.post('validate', eleves=[self.third.pk], date='2025-11-09')
        self.assertEqual(self.item().status, 'validated')
        self.assertContains(self.post('save', self.third, **dict(paid, validated_on='2025-11-09')), 'Une validation suit')
        self.assertEqual(self.item().receipt, 'TP-2')
        self.assertFalse({'examens-recus', 'examens-demarches'} & set(self.found()))

    def test_state_fee_is_not_school_income(self):
        self.assertContains(self.client.get(self.page), 'Aucun droit saisi pour le BEPC')
        income = self.client.get(url('comptabilite_hub')).context['total_recettes']
        self.post('set_fee', **{'droit-amount': 1500, 'droit-reference': 'Communiqué 1'})
        self.assertEqual(ExamStateFee.objects.get().institute, self.institute)
        self.post('save', self.third, online_on='2025-11-01', paid_on='2025-11-05', paid_amount=2000, receipt='TP-1')
        self.assertContains(self.client.get(self.page), 'Montant différent du droit saisi')
        self.assertEqual(self.client.get(url('comptabilite_hub')).context['total_recettes'], income)
        rows = list(load_workbook(BytesIO(self.client.get(self.page, {'export': 1}).content)).active.iter_rows(values_only=True))
        self.assertIn('TP-1', rows[1])

    def test_other_school_and_roles(self):
        self.foreign_department.name = '3ème Z'
        self.foreign_department.save()
        self.assertNotContains(self.client.get(self.page), 'Étranger')
        self.assertEqual(self.client.get(self.page, {'eleve': self.foreign.pk}).status_code, 404)
        self.assertEqual(self.post('save', self.foreign, online_on='2025-11-01').status_code, 404)
        self.assertEqual(self.post('online', eleves=[self.third.pk, self.foreign.pk], date='2025-11-01').status_code, 404)
        self.assertEqual(self.post('save', self.student, online_on='2025-11-01').status_code, 404)
        self.assertFalse(ExamRegistration.objects.exists())
        self.roles('inscriptions_examens', allowed=['secretaire', 'directeur_etudes'], refused=['teacher', 'caissiere', 'student'])


class DeadlineTests(ObligationCase):
    def setUp(self):
        super().setUp()
        self.page = url('echeances')

    def add(self, **data):
        return self.client.post(self.page, dict(dict(
            action='add_item', title='Fiche de rentrée', kind='rentree', due_on='2025-12-12', remind_days=7), **data), follow=True)

    def test_nothing_prefilled_then_reminder_then_done(self):
        self.client.get(self.page)
        self.assertFalse(OfficialDeadline.objects.exists())
        self.add()
        self.add(title='Lointaine', due_on='2026-03-01')
        self.assertEqual(self.found()['echeances'].count, 1)
        item = OfficialDeadline.objects.get(title='Fiche de rentrée')
        self.client.post(self.page, dict(action='edit_item', item=item.pk, title=item.title, kind='rentree',
                                         due_on='2025-12-01', remind_days=7, reference='Circulaire 9'))
        self.assertEqual(self.found()['echeances-retard'].due, date(2025, 12, 1))
        self.client.post(self.page, dict(action='done', item=item.pk))
        item.refresh_from_db()
        self.assertEqual((item.done_on, item.done_by), (TODAY, self.user))
        self.assertFalse({'echeances', 'echeances-retard'} & set(self.found()))
        self.client.post(self.page, dict(action='undo', item=item.pk))
        self.assertIn('echeances-retard', self.found())

    def test_exam_deadline_raises_the_exam_alert(self):
        self.add_pupil(self.classroom('3ème A', 301))
        self.assertEqual(self.found()['examens-demarches'].level, 'prevoir')
        OfficialDeadline.objects.create(institute=self.other, title='Z', kind='examens', due_on=TODAY)
        self.assertEqual(self.found()['examens-demarches'].level, 'prevoir')
        self.add(kind='examens')
        self.assertEqual(self.found()['examens-demarches'].level, 'important')

    def test_other_school_and_roles(self):
        foreign = OfficialDeadline.objects.create(institute=self.other, title='Ailleurs', kind='autre',
                                                  due_on=TODAY - timedelta(1))
        self.assertNotContains(self.client.get(self.page), 'Ailleurs')
        self.assertNotIn('echeances-retard', self.found())
        for action in ('done', 'edit_item', 'delete_item'):
            self.assertEqual(self.client.post(self.page, dict(action=action, item=foreign.pk)).status_code, 404)
        self.roles('echeances', allowed=['secretaire'], refused=['teacher', 'comptable', 'student'])
        reader = self.agent('lecteur', 'secretaire', allowed_modules=['inscription'], can_create=False, can_edit=False,
                            can_delete=False)
        self.client.force_login(reader)
        self.assertEqual(self.client.get(self.page).status_code, 200)
        self.assertEqual(self.add().status_code, 403)
        self.assertEqual(OfficialDeadline.objects.count(), 1)
