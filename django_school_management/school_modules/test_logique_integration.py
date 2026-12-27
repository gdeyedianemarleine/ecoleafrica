"""Règles communes à l'écran, à l'API et aux reçus."""
from rest_framework.test import APIClient

from django_school_management.academics.models import AcademicSession
from django_school_management.financial_documents.models import FinancialDocumentTemplate
from django_school_management.financial_documents.services import build_receipt_snapshot

from .finance_lists import carry_balance
from .models import FeeReduction, FeeSchedule, TuitionPayment
from .sms_delivery import arrears, school_scope
from .test_logique_finance import FinanceCase, MODULES


class SharedRuleTests(FinanceCase):
    def receipt(self, payment):
        payment.refresh_from_db()
        template = FinancialDocumentTemplate.objects.filter(institute=self.institute).first() or (
            FinancialDocumentTemplate(institute=self.institute))
        return build_receipt_snapshot(payment, self.institute, template, 'N1')

    def test_receipt_covers_one_year(self):
        self.tariff()
        old = self.direct(amount=5000)
        year = AcademicSession.objects.create(year=2026, created_by=self.user)
        carry_balance(self.institute, self.student, year)
        self.student.ac_session = year
        self.student.save()
        new = self.receipt(self.direct(amount=3000))
        self.assertEqual((new['total_due'], new['remaining_balance']), (20000, 17000))
        last = self.receipt(self.direct(amount=4000, ac_session=self.session))
        self.assertEqual((last['total_due'], last['remaining_balance']), (20000, 11000))
        self.assertEqual(last['academic_year'], str(self.session))
        old.refresh_from_db()
        self.assertEqual(old.ac_session, self.session)

    def test_api_never_erases_money(self):
        client = APIClient()
        client.force_authenticate(self.user)
        payment, reduction = self.direct(), FeeReduction.objects.create(student=self.student, amount=10)
        base = '/api/v1/modules/'
        self.assertEqual(client.delete(f'{base}tuition-payments/{payment.pk}/').status_code, 204)
        payment.refresh_from_db()
        self.assertEqual((payment.is_deleted, payment.deleted_by), (True, self.user))
        self.assertEqual(client.delete(f'{base}fee-reductions/{reduction.pk}/').status_code, 204)
        reduction.refresh_from_db()
        self.assertEqual((reduction.is_active, reduction.cancelled_by), (False, self.user))

    def test_cashier_with_create_right_can_collect(self):
        self.client.force_login(self.agent('caisse', 'caissiere', allowed_modules=MODULES, can_create=True,
                                           can_edit=False, can_delete=False))
        self.client.post(self.hub, dict(action='record_payment', student=self.student.pk,
                                        payment_type='inscription', amount=10))
        self.assertEqual(TuitionPayment.objects.get().amount, 10)

    def test_old_invoice_does_not_hide_this_year_debt(self):
        self.tariff()
        year = AcademicSession.objects.create(year=2026, created_by=self.user)
        schedule = FeeSchedule.objects.create(institute=self.institute, academic_session=self.session, level='6eme',
                                              valid_from=self.today)
        self.invoice(status='paid', fee_schedule=schedule)
        self.student.ac_session = year
        self.student.save()
        self.assertEqual(len(arrears(school_scope(self.institute))), 1)

    def test_marks_of_last_year_survive_reenrollment(self):
        from django.urls import reverse

        from django_school_management.result.models import Result
        from .services_reinscription import compute_student_trimester_averages

        grade = dict(action='save_single', student=self.student.pk, semester=self.semester.pk, subject=self.subject.pk,
                     raw_score='15', scale='20')
        notes = reverse('school_modules:notes_hub')
        self.client.post(notes, grade)
        year = AcademicSession.objects.create(year=2026, created_by=self.user)
        carry_balance(self.institute, self.student, year)
        self.student.ac_session = year
        self.student.save()
        self.institute.current_session = year
        self.institute.save()
        self.assertFalse(Result.objects.exists())
        self.assertEqual(self.student.results.count(), 0)
        self.client.post(notes, dict(grade, raw_score='8'))
        self.assertEqual(Result.objects.get().total_marks, 8)
        marks = dict(Result.every_year.values_list('ac_session__year', 'total_marks'))
        self.assertEqual(marks, {2025: 15, 2026: 8})
        self.assertEqual(compute_student_trimester_averages(self.student, self.session)[0], 15)
        self.assertEqual(compute_student_trimester_averages(self.student, year)[0], 8)

    def test_scale_api_respects_locked_term(self):
        from django_school_management.result.models import Result
        from .models import GradeDeadline, GradeScaleRecord

        mark = Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, theory_marks=10)
        record = GradeScaleRecord.objects.create(result=mark, raw_score=10, scale=20, normalized_20=10)
        client = APIClient()
        client.force_authenticate(self.user)
        path = f'/api/v1/modules/grade-scales/{record.pk}/'
        self.assertEqual(client.patch(path, {'raw_score': '12'}).status_code, 200)
        GradeDeadline.objects.update_or_create(
            institute=self.institute, trimestre=self.semester.number, defaults=dict(is_locked=True))
        self.assertEqual(client.patch(path, {'raw_score': '3'}).status_code, 400)
        self.assertEqual(client.delete(path).status_code, 400)

    def test_parents_see_the_report_card_average(self):
        from django_school_management.result.models import Result
        from .family_study import _grades
        from .models import SchoolModuleSettings, StudentConductAbsence

        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, theory_marks=10)
        StudentConductAbsence.objects.create(
            student=self.student, trimestre=self.semester.number, month_label='2025-10', conduct_score=20)
        seen = lambda: _grades(self.institute, self.student, self.department.pk, False)['study_average']
        self.assertEqual(seen(), 10)
        SchoolModuleSettings.objects.update_or_create(
            institute=self.institute, defaults=dict(include_conduite_in_average=True))
        self.assertEqual(seen(), 15)

    def test_errors_are_shown_as_errors(self):
        self.client.post(self.hub, dict(action='add_expense', amount='abc', label='Craie'))
        self.assertRegex(self.client.get(self.hub).content.decode(), 'class="alert alert-danger"')

    def test_reenrollment_api_refuses_unreadable_input(self):
        client = APIClient()
        client.force_authenticate(self.user)
        one, many = '/api/v1/modules/reinscription/execute/', '/api/v1/modules/reinscription/collective-execute/'
        self.assertEqual(client.post(one, dict(student_id='x'), format='json').status_code, 404)
        self.assertEqual(client.post(many, dict(items='x'), format='json').status_code, 400)
        self.assertEqual(client.post(many, dict(items=['x']), format='json').status_code, 400)
        reply = client.post(many, dict(items=[dict(student_id=[1])]), format='json')
        self.assertLess(reply.status_code, 400)
