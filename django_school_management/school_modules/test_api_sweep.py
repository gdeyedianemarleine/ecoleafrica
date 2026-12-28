"""Toutes les adresses /api/ : aucune erreur serveur, aucune donnée d'une autre école, règles métier tenues."""
import re
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.management import call_command
from django.urls import URLPattern, get_resolver
from django.utils import timezone
from rest_framework.test import APIClient

from django_school_management.academics.models import Subject
from django_school_management.platform_admin.models import (
    BackupRun, CriticalApprovalRequest, OperatorRoleAssignment, PlatformRole, SaaSInvoice, SaaSPayment,
    SupportAccessGrant,
)
from django_school_management.result.models import Result
from .billing import balances
from .models import (
    AcademicSession, AnnualAcademicResult, AutoReminderSchedule, DailyAttendance, DecoExamCandidate, DeletedGradeLog,
    ExamCenter, FeeInvoice, FeeReduction, GradeDeadline, GradeScaleRecord, InKindFee, PaymentAllocation,
    PromotionRuleConfig, ReenrollmentDerogation, SchoolExpense, StudentConductAbsence, TeacherAssignment,
    TimetableSlot, TuitionPayment,
)
from .test_isolation_sweep import MARK, IsolationSweepTests
from .test_modules_ecole import SchoolCase

M = '/api/v1/modules/'


def routes(patterns=None, prefix=''):
    """Chaque adresse sous /api/, avec {pk} à la place de l'identifiant."""
    for item in get_resolver().url_patterns if patterns is None else patterns:
        text = prefix + re.sub(r'\(\?P<(\w+)>(?:[^()]|\([^()]*\))*\)', r'{\1}', str(item.pattern))
        text = re.sub(r'<(?:\w+:)?(\w+)>', r'{\1}', text).replace('^', '').replace('$', '').replace('\\Z', '')
        if patterns is None and not text.startswith('api/'):
            continue
        if isinstance(item, URLPattern):
            if '{format}' not in text and '.' not in text.replace('swagger.json', ''):
                yield '/' + text.replace('\\', '').replace('/?', '/')
        else:
            yield from routes(item.url_patterns, text)


class ApiCase(SchoolCase):
    def setUp(self):
        super().setUp()
        # Le parcours dépasse volontairement la limite horaire d'un compte.
        limit = patch('rest_framework.throttling.SimpleRateThrottle.allow_request', return_value=True)
        limit.start()
        self.addCleanup(limit.stop)
        self.api = APIClient(raise_request_exception=False)
        self.api.force_login(self.user)

    def login(self, user):
        self.api.force_login(user)

    def send(self, method, path, data=None, expected=None):
        page = getattr(self.api, method)(path, data, format='json')
        if expected:
            self.assertEqual(page.status_code, expected, (path, getattr(page, 'data', '')))
        return page

    def second_teacher(self):
        """Un professeur affecté à la classe, avec un accès à l'application."""
        user = self.agent('prof', 'teacher')
        user.employee_or_student_id = self.teacher.employee_id
        user.save()
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        return user


class ApiSweepTests(ApiCase, IsolationSweepTests):
    test_every_page = None  # Les pages ont leur propre parcours.

    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        self.foreign.registration_number = f'{MARK}M'
        self.foreign.save()
        DailyAttendance.objects.create(institute=self.other, department=self.foreign_department, student=self.foreign,
                                       day=today, status='absent', note=MARK)
        StudentConductAbsence.objects.create(student=self.foreign, trimestre=1, month_label='2025-01')
        SchoolExpense.objects.create(institute=self.other, label=MARK, amount=1)
        AnnualAcademicResult.objects.create(institute=self.other, student=self.foreign, academic_session=self.session,
                                            classe_label=MARK, mga=10, validation_status='validated')
        invoice = FeeInvoice.objects.create(institute=self.other, student=self.foreign, invoice_number=f'{MARK}F',
                                            invoice_type='tuition', issue_date=today, due_date=today,
                                            total_amount=900, status='issued')
        PaymentAllocation.objects.create(student=self.foreign, amount=5, idempotency_key=MARK, receipt_number=f'{MARK}R',
                                         transaction_reference=MARK, transaction_status='completed',
                                         payment_method='especes', payment_date=timezone.now(),
                                         allocations_json=[{'invoice_id': invoice.pk, 'amount': 5}])
        ExamCenter.objects.create(institute=self.other, name=MARK)

    def sweep(self):
        paths, problems, read = sorted(set(routes())), [], 0
        self.assertGreater(len(paths), 100)
        for path in paths:
            keys = ([''] if '{' not in path else
                    [str(self.foreign.pk), str(self.student.pk), '1', '999999', 'abc', '9' * 25])
            for key in keys:
                for query in ('', '?search=' + MARK[:4], '?student=abc&department=0&start=x&start_date=x&page=x'):
                    address = re.sub(r'\{\w+\}', key, path) + query
                    page = self.api.get(address)
                    read += page.status_code == 200
                    if page.status_code >= 500:
                        problems.append((address, page.status_code))
                    elif not page.streaming and MARK in page.content.decode('utf-8', 'ignore'):
                        problems.append((address, 'fuite'))
        return problems, read

    def test_every_route(self):
        problems, read = self.sweep()
        self.assertEqual(problems, [])
        self.assertGreater(read, 60)

    def test_every_route_for_other_roles(self):
        for user in (self.second_teacher(), self.agent('caisse', 'caissiere'), self.agent('info', 'informaticien')):
            with self.subTest(role=user.requested_role):
                self.login(user)
                self.assertEqual(self.sweep()[0], [])

    def test_anonymous_reads_nothing(self):
        self.api.logout()
        for path in set(routes()):
            page = self.api.get(re.sub(r'\{\w+\}', '1', path))
            self.assertIn(page.status_code, (302, 401, 403, 404, 405), path)

    def test_foreign_keys_refused_on_creation(self):
        """Un identifiant d'une autre école, passé dans le corps, est toujours refusé."""
        semester, year = self.semester.pk, self.session.pk
        foreign = {'student': self.foreign.pk}
        cases = {
            'tuition-payments': {**foreign, 'amount': 10}, 'fee-reductions': {**foreign, 'amount': 10},
            'in-kind-fees': {**foreign, 'item_name': 'Rame'}, 'reenrollment-derogations': {
                **foreign, 'requested_level': '5ème', 'reason': 'x', 'official_reference': 'D-1'},
            'conduct-absences': {**foreign, 'month_label': f'{timezone.localdate():%Y-%m}'},
            'fee-configs': {'department': self.foreign_department.pk, 'statut': 'Affecté'},
            'class-capacities': {'department': self.foreign_department.pk, 'max_students': 5},
            'subject-coefficients': {'department': self.foreign_department.pk, 'subject': self.subject.pk, 'coefficient': 2},
            'teacher-assignments': {'teacher': self.teacher.pk, 'subject': self.subject.pk,
                                    'department': self.foreign_department.pk, 'semester': semester},
            'professeurs-principaux': {'teacher': self.teacher.pk, 'department': self.foreign_department.pk,
                                       'ac_session': year},
            'exam-candidates': {'exam_type': 'BEPC', 'matricule': 'X1', 'full_name': 'X',
                                'center': ExamCenter.objects.get(name=MARK).pk},
            'grade-scales': {'result': Result.objects.get(student=self.foreign).pk, 'raw_score': 5, 'scale': 20},
            'staff-attendance': {'user': self.agent('dehors', 'teacher', self.other).pk,
                                 'date': str(timezone.localdate())},
        }
        known = {path.split('/')[4] for path in routes() if path.startswith(M)}
        for name, data in cases.items():
            with self.subTest(route=name):
                self.assertIn(name, known)
                errors = self.send('post', f'{M}{name}/', data, 400).data
                self.assertTrue({'student', 'department', 'center', 'result', 'user', 'non_field_errors'} & set(errors), errors)

    def test_bodies_that_are_not_objects(self):
        for path in sorted(set(routes())):
            if '{' in path or 'platform' in path:
                continue
            for method in ('post', 'put', 'patch'):
                page = getattr(self.api, method)(path, [1], format='json')
                self.assertLess(page.status_code, 500, path)


class DocumentationTests(ApiCase):
    def test_reserved_and_complete(self):
        page = self.api.get('/api/swagger.json', HTTP_ACCEPT='application/json')
        self.assertEqual(page.status_code, 200)
        paths = page.json()['paths']
        self.assertTrue(any('report-cards' in path for path in paths))
        self.assertNotIn('snippets', page.content.decode())
        self.assertEqual(self.api.get('/api/docs/').status_code, 200)
        self.login(self.agent('commis'))
        for path in ('/api/docs/', '/api/redoc/', '/api/swagger.json'):
            self.assertEqual(self.api.get(path).status_code, 403)
        self.api.logout()
        self.assertEqual(self.api.get('/api/docs/').status_code, 403)
        self.assertEqual(self.api.get('/api-auth/login/').status_code, 302)


class StudentApiTests(ApiCase):
    url = '/api/v1/students/'

    def test_history_is_real_and_follows_the_role(self):
        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, total_marks=14,
                              theory_marks=14, practical_marks=0)
        DailyAttendance.objects.create(institute=self.institute, department=self.department, student=self.student,
                                       day=date(2025, 1, 6), status='absent')
        path = f'{self.url}{self.student.pk}/academic_history/'
        data = self.send('get', path, expected=200).data
        self.assertEqual([(row['subject'], row['score_20']) for row in data['results']], [('Mathématiques', 14)])
        self.assertEqual(len(data['attendance']), 1)
        self.login(self.agent('surveillant', 'educator'))
        data = self.send('get', path, expected=200).data
        self.assertEqual((data['results'], data['academic_records']), ([], []))
        self.assertEqual(len(data['attendance']), 1)

    def test_export_is_a_workbook(self):
        page = self.api.get(self.url + 'export/')
        self.assertIn('spreadsheetml', page['Content-Type'])
        self.login(self.agent('sansexport', can_export=False))
        self.assertEqual(self.api.get(self.url + 'export/').status_code, 403)

    def test_no_creation_outside_enrollment(self):
        self.send('post', self.url, {}, 405)
        self.send('patch', f'{self.url}{self.student.pk}/', {'is_dropped': True}, 405)
        self.send('patch', f'{self.url}applications/{self.admission_student.pk}/', {'paid': True}, 405)

    def test_bulk_action_stays_in_the_school(self):
        path = self.url + 'bulk_action/'
        both = [self.student.pk, self.foreign.pk]
        self.assertEqual(self.send('post', path, {'action': 'deactivate', 'student_ids': both}, 200).data['affected_count'], 1)
        self.foreign.refresh_from_db()
        self.assertFalse(self.foreign.is_dropped)
        self.assertEqual(self.api.get(self.url).data['count'], 0)
        self.assertEqual(self.api.get(self.url + '?status=dropped').data['count'], 1)
        self.assertEqual(self.send('post', path, {'action': 'activate', 'student_ids': both}, 200).data['affected_count'], 1)
        self.login(self.agent('lecture', can_edit=False))
        self.send('post', path, {'action': 'deactivate', 'student_ids': both}, 403)
        self.login(self.second_teacher())
        self.send('post', path, {'action': 'deactivate', 'student_ids': both}, 403)


class ReadingApiTests(ApiCase):
    def test_classes(self):
        rows = self.send('get', '/api/v1/academics/classes/', expected=200).data['results']
        self.assertEqual([(row['name'], row['students'], row['girls'], row['boys']) for row in rows], [('6ème A', 1, 1, 0)])
        self.send('get', f'/api/v1/academics/classes/{self.foreign_department.pk}/', expected=404)

    def test_report_cards(self):
        path = '/api/v1/academics/report-cards/'
        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, total_marks=14,
                              theory_marks=14, practical_marks=0)
        card = self.send('get', f'{path}?class={self.department.pk}&term=1', expected=200).data[0]
        self.assertEqual((card['average'], card['rank'], card['size']), (Decimal('14.00'), 1, 1))
        self.assertEqual(card['subjects'][0]['name'], 'Mathématiques')
        self.assertIsNone(self.send('get', f'{path}?student={self.student.pk}&term=annuel', expected=200).data[0]['average'])
        for query in (f'class={self.foreign_department.pk}', f'student={self.foreign.pk}', 'class=abc', 'term=4', ''):
            self.send('get', f'{path}?{query}', expected=400)
        self.login(self.second_teacher())
        self.send('get', f'{path}?class={self.department.pk}', expected=403)

    def test_absences_follow_assignments(self):
        for student, school, department in ((self.student, self.institute, self.department),
                                            (self.foreign, self.other, self.foreign_department)):
            DailyAttendance.objects.create(institute=school, department=department, student=student,
                                           day=date(2025, 1, 6), status='late')
        path = '/api/v1/academics/absences/'
        self.assertEqual(self.send('get', path, expected=200).data['count'], 1)
        self.assertEqual(self.send('get', path + '?start=2025-02-01', expected=200).data['count'], 0)
        self.login(self.agent('libre', 'teacher'))
        self.assertEqual(self.send('get', path, expected=200).data['count'], 0)
        self.login(self.agent('caisse', 'caissiere'))
        self.send('get', path, expected=403)

    def test_finance(self):
        today = timezone.localdate()
        invoice = FeeInvoice.objects.create(institute=self.institute, student=self.student, invoice_number='F1',
                                            invoice_type='tuition', issue_date=today, total_amount=900,
                                            due_date=today - timedelta(days=1), status='partially_paid')
        PaymentAllocation.objects.create(student=self.student, amount=300, idempotency_key='k', receipt_number='R1',
                                         transaction_reference='T1', transaction_status='completed',
                                         payment_method='especes', payment_date=timezone.now(),
                                         allocations_json=[{'invoice_id': invoice.pk, 'amount': 300}])
        row = self.send('get', '/api/v1/payments/invoices/', expected=200).data['results'][0]
        self.assertEqual((row['paid'], row['remaining'], Decimal(row['overdue'])), (300, 600, 600))
        self.assertEqual(balances(FeeInvoice.objects.all())[0]._allocated, 300)
        self.send('get', f'/api/v1/payments/invoices/{invoice.pk}/', expected=200)
        self.assertEqual(self.send('get', '/api/v1/payments/receipts/', expected=200).data['count'], 1)
        data = self.send('get', '/api/v1/payments/balances/', expected=200).data
        self.assertIn(600, [line['remaining'] for line in data['results']])
        self.login(self.second_teacher())
        for name in ('invoices', 'receipts', 'balances'):
            self.send('get', f'/api/v1/payments/{name}/', expected=403)
        self.send('get', '/api/v1/teachers/', expected=403)


class ModuleRuleTests(ApiCase):
    """L'API applique les règles des pages, sans les contourner."""

    def test_payment(self):
        path, data = M + 'tuition-payments/', {'student': self.student.pk, 'amount': 5000, 'jeton': 'a1'}
        first = self.send('post', path, {**data, 'receipt_number': 'FAUX', 'is_deleted': True}, 201).data
        self.assertTrue(first['receipt_number'].startswith('REC-'))
        self.assertEqual(self.send('post', path, data, 200).data['id'], first['id'])
        self.send('patch', f"{path}{first['id']}/", {'amount': 1}, 405)
        self.send('post', path, {**data, 'payment_date': str(timezone.localdate() + timedelta(days=2))}, 400)
        self.send('post', path, {**data, 'amount': -5}, 400)
        self.assertEqual(TuitionPayment.objects.get(pk=first['id']).recorded_by, self.user)

    def test_reduction_and_expense(self):
        data = {'student': self.student.pk, 'amount': 500, 'is_active': False}
        row = self.send('post', M + 'fee-reductions/', data, 201).data
        self.assertTrue(FeeReduction.objects.get(pk=row['id'], granted_by=self.user).is_active)
        self.send('patch', f"{M}fee-reductions/{row['id']}/", {'amount': 1}, 405)
        expense = SchoolExpense.objects.create(institute=self.institute, label='Craie', amount=10)
        self.send('delete', f'{M}expenses/{expense.pk}/', expected=405)
        self.send('post', M + 'in-kind-fees/', {'student': self.student.pk, 'item_name': 'Rame', 'quantity': 0}, 400)
        self.assertFalse(InKindFee.objects.exists())

    def test_conduct_respects_the_lock(self):
        month = f'{timezone.localdate():%Y-%m}'
        path, data = M + 'conduct-absences/', {'student': self.student.pk, 'trimestre': 1, 'month_label': month}
        self.send('post', path, {**data, 'conduct_score': 25}, 400)
        row = self.send('post', path, {**data, 'absence_hours': 3, 'conduct_score': 15}, 201).data
        self.send('patch', f"{path}{row['id']}/", {'absence_hours': 4}, 200)
        self.assertEqual(StudentConductAbsence.objects.get(student=self.student).absence_hours, 4)
        GradeDeadline.objects.create(institute=self.institute, trimestre=1, is_locked=True)
        self.send('patch', f"{path}{row['id']}/", {'absence_hours': 9}, 400)
        self.send('delete', f"{path}{row['id']}/", expected=400)
        self.assertEqual(StudentConductAbsence.objects.get(student=self.student).absence_hours, 4)

    def test_grade_scale_updates_the_bulletin(self):
        result = Result.objects.create(student=self.student, semester=self.semester, subject=self.subject,
                                       total_marks=5, theory_marks=5, practical_marks=0)
        row = self.send('post', M + 'grade-scales/', {'result': result.pk, 'raw_score': 8, 'scale': 10}, 201).data
        result.refresh_from_db()
        self.assertEqual(result.total_marks, 16)
        self.send('patch', f"{M}grade-scales/{row['id']}/", {'raw_score': 11}, 400)
        self.assertEqual(GradeScaleRecord.objects.get().raw_score, 8)
        self.send('delete', f"{M}grade-scales/{row['id']}/", expected=204)
        self.assertFalse(Result.objects.exists())
        self.assertEqual(DeletedGradeLog.objects.count(), 1)

    def test_school_calendar(self):
        shared, _ = GradeDeadline.objects.update_or_create(institute=None, trimestre=2, defaults={'is_locked': False})
        path = M + 'grade-deadlines/'
        self.send('patch', f'{path}{shared.pk}/', {'is_locked': True}, 403)
        self.send('post', path, {'trimestre': 2, 'start_date': '2025-03-01', 'end_date': '2025-02-01'}, 400)
        own = self.send('post', path, {'trimestre': 2, 'is_locked': True}, 201).data
        self.send('post', path, {'trimestre': 2}, 400)
        self.send('patch', f"{path}{own['id']}/", {'trimestre': 3}, 400)
        self.assertTrue(GradeDeadline.calendar(self.institute)[2].is_locked)
        self.assertFalse(GradeDeadline.calendar(self.other)[2].is_locked)

    def test_annual_results_and_profiles(self):
        annual = AnnualAcademicResult.objects.create(
            institute=self.institute, student=self.student, academic_session=self.session, mga=8)
        self.send('patch', f'{M}annual-results/{annual.pk}/', {'mga': 18}, 405)
        self.send('post', M + 'student-profiles/', {'student': self.student.pk}, 405)

    def test_derogation(self):
        path, data = M + 'reenrollment-derogations/', {'student': self.student.pk, 'requested_level': '5ème', 'reason': 'Motif',
                                                      'official_reference': 'D-1'}
        self.send('post', path, data, 400)
        rule = PromotionRuleConfig.for_institute(self.institute)
        rule.allow_derogations = True
        rule.save()
        self.send('post', path, data, 400)  # Aucune année précédente : rien à comparer.
        AcademicSession.objects.create(year=self.session.year - 1, created_by=self.user)
        row = self.send('post', path, {**data, 'status': 'approved', 'approved_by': self.user.pk}, 201).data
        derogation = ReenrollmentDerogation.objects.get(pk=row['id'])
        self.assertEqual((derogation.status, derogation.approved_by, derogation.institute),
                         ('pending', None, self.institute))
        self.send('post', path, {**data, 'requested_level': 'Doctorat'}, 400)

    def test_reminder_candidate_and_rule(self):
        self.send('post', M + 'reminders/', {'title': 'R', 'day_of_month': 31}, 400)
        self.send('post', M + 'reminders/', {'title': 'R', 'day_of_month': 1}, 201)
        self.assertEqual(AutoReminderSchedule.objects.get(title='R').last_run_on, timezone.localdate())
        data = {'exam_type': 'BEPC', 'matricule': 'C1', 'full_name': 'Candidat'}
        self.send('post', M + 'exam-candidates/', data, 201)
        self.send('post', M + 'exam-candidates/', data, 400)
        self.assertEqual(DecoExamCandidate.objects.count(), 1)
        self.send('post', M + 'promotion-rules/', {'institute': self.institute.pk, 'passing_threshold': 25}, 400)

    def test_timetable_is_filtered(self):
        foreign = Subject.objects.create(name='Discipline privée', subject_code=456, theory_marks=20, practical_marks=0,
                                         created_by=self.agent('voisin', school=self.other))
        for department, subject in ((self.department, self.subject), (self.foreign_department, foreign)):
            TimetableSlot.objects.create(department=department, subject=subject, day_of_week=1,
                                         start_time='08:00', end_time='09:00')
        rows = self.send('get', M + 'timetable/', expected=200).data
        self.assertEqual(rows['count'], 1)


class PlatformApiTests(ApiCase):
    url = '/api/v1/platform/'

    def setUp(self):
        super().setUp()
        call_command('seed_platform_catalog', verbosity=0)
        self.user.is_superuser = True
        self.user.save()

    def operator(self, role, name=None):
        user = self.agent(name or role)
        OperatorRoleAssignment.objects.create(user=user, role=PlatformRole.objects.get(code=role), is_active=True)
        self.login(user)
        return user

    def test_each_role_keeps_to_its_duties(self):
        self.operator('auditor')
        self.send('get', self.url + 'audit/', expected=200)
        self.send('get', self.url + 'saas-invoices/', expected=403)
        self.send('post', f'{self.url}tenants/{self.other.pk}/suspend/', {}, 403)
        self.other.refresh_from_db()
        self.assertTrue(self.other.active)
        self.operator('tenant_manager')
        self.send('get', self.url + 'tenants/', expected=200)
        self.send('post', self.url + 'roles/', {'code': 'x', 'name': 'X'}, 403)

    def test_nobody_approves_their_own_request(self):
        approver = self.operator('approver')
        path = self.url + 'approval-requests/'
        row = self.send('post', path, {'permission_key': 'tenant.suspend', 'target_type': 'institute',
                                       'target_id': str(self.other.pk), 'reason': 'Essai',
                                       'requested_by': self.user.pk, 'payload': {},
                                       'expires_at': (timezone.now() + timedelta(days=1)).isoformat()}, 201).data
        self.assertEqual(CriticalApprovalRequest.objects.get(pk=row['id']).requested_by, approver)
        self.assertIn(self.send('post', f"{path}{row['id']}/approve/", {}).status_code, (403, 409))
        self.assertIn(self.send('patch', f"{path}{row['id']}/", {'reason': 'Autre'}).status_code, (403, 405))
        self.assertEqual(CriticalApprovalRequest.objects.get(pk=row['id']).approved_by, None)

    def test_support_access_needs_someone_else(self):
        agent = self.operator('support_l2')
        path = self.url + 'support-grants/'
        row = self.send('post', path, {
            'institute': self.other.pk, 'operator': self.user.pk, 'status': 'approved', 'approved_by': agent.pk,
            'reason': 'Aide', 'expires_at': (timezone.now() + timedelta(hours=1)).isoformat()}, 201).data
        grant = SupportAccessGrant.objects.get(pk=row['id'])
        self.assertEqual((grant.status, grant.operator, grant.approved_by), ('requested', agent, None))
        self.send('post', f'{path}{grant.pk}/approve/', {}, 403)
        self.login(self.user)
        self.send('post', f'{path}{grant.pk}/approve/', {}, 200)

    def test_billing_and_backups(self):
        self.operator('billing_manager')
        path = self.url + 'saas-invoices/'
        row = self.send('post', path, {'institute': self.other.pk, 'amount_xof': 1000, 'status': 'paid',
                                       'due_date': str(timezone.localdate())}, 201).data
        invoice = SaaSInvoice.objects.get(pk=row['id'])
        self.assertEqual(invoice.status, 'draft')
        hook, data = self.url + 'saas-payments/webhook/', {
            'invoice_id': invoice.pk, 'amount_xof': 1000, 'idempotency_key': 'k1', 'provider_reference': 'P1'}
        self.send('post', hook, data, 409)
        self.send('post', f'{path}{invoice.pk}/issue/', {}, 200)
        self.send('patch', f'{path}{invoice.pk}/', {'amount_xof': 1}, 409)
        self.send('post', hook, {**data, 'amount_xof': 'abc'}, 400)
        self.assertIn(self.send('post', hook, {**data, 'signature_valid': 'false'}).status_code, (400, 403, 422))
        self.assertFalse(SaaSPayment.objects.filter(status='confirmed').exists())
        self.send('post', self.url + 'saas-payments/', {}, 405)
        self.login(self.user)
        self.send('delete', f'{path}{invoice.pk}/', expected=405)
        self.send('post', self.url + 'backups/', {'status': 'verified'}, 405)
        self.assertFalse(BackupRun.objects.exists())
        self.send('post', self.url + 'tenants/abc/suspend/', {}, 404)
