from rest_framework.test import APITestCase

from django_school_management.institute.models import InstituteProfile
from .models import SchoolExpense, SchoolPolicy, StaffAttendance, TuitionPayment
from .tests import SchoolModulesFixtureMixin


class LegacyScopeTests(SchoolModulesFixtureMixin, APITestCase):
    prefix = '/api/v1/modules/'

    def setUp(self):
        self.create_base_fixtures()
        self.client.force_authenticate(self.user)
        self.other = InstituteProfile.objects.create(name='Autre école', active=True, school_code='0094')
        self.other_user.institute = self.other
        self.other_user.save()
        self.expense = SchoolExpense.objects.create(label='Papier', amount=200, institute=self.institute)

    def test_expense_school_and_author_are_enforced(self):
        path = self.prefix + 'expenses/'
        foreign = SchoolExpense.objects.create(label='Secret', amount=100, institute=self.other)
        self.assertEqual(self.client.get(path + f'{foreign.pk}/').status_code, 404)
        self.assertNotContains(self.client.get(path), 'Secret')
        own = path + f'{self.expense.pk}/'
        self.assertEqual(self.client.patch(own, {'institute': self.other.pk}).status_code, 400)
        response = self.client.post(path, {'label': 'Transport', 'amount': 400, 'recorded_by': self.other_user.pk})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['institute'], self.institute.pk)
        self.assertEqual(response.data['recorded_by'], self.user.pk)

    def test_staff_time_scope(self):
        path = self.prefix + 'staff-attendance/'
        foreign = StaffAttendance.objects.create(user=self.other_user)
        self.assertEqual(self.client.get(path + f'{foreign.pk}/').status_code, 404)
        self.assertEqual(self.client.post(path, {'user': self.other_user.pk}).status_code, 400)
        self.assertEqual(self.client.post(path, {'user': self.user.pk}).status_code, 201)

    def test_payment_scope_and_audit_fields(self):
        path = self.prefix + 'tuition-payments/'
        payload = {'payment_type': 'autres', 'amount': 600, 'student': self.student.pk,
                   'receipt_number': 'REC-002', 'recorded_by': self.other_user.pk, 'is_deleted': True}
        response = self.client.post(path, payload, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['recorded_by'], self.user.pk)
        self.assertFalse(response.data['is_deleted'])
        self.department.institute = self.other
        self.department.save()
        self.assertEqual(self.client.get(path + f'{self.payment.pk}/').status_code, 404)
        self.assertEqual(self.client.post(path, dict(payload, receipt_number='REC-003'), format='json').status_code, 400)

    def test_closed_finance_keeps_read_access(self):
        SchoolPolicy.objects.update_or_create(
            institute=self.institute, defaults={'sector': 'prive', 'finance_mode': 'closed'}
        )
        for resource, obj in [('expenses', self.expense), ('tuition-payments', self.payment)]:
            path = self.prefix + resource + '/'
            detail = path + f'{obj.pk}/'
            self.assertEqual(self.client.get(detail).status_code, 200)
            self.assertEqual(self.client.post(path, {}).status_code, 403)
            self.assertEqual(self.client.patch(detail, {'amount': 12}).status_code, 403)
            self.assertEqual(self.client.delete(detail).status_code, 403)
        self.assertEqual(self.client.post(detail + 'soft_delete/').status_code, 403)
        self.assertFalse(TuitionPayment.objects.get(pk=self.payment.pk).is_deleted)

    def test_teacher_cannot_read_school_ledgers(self):
        self.client.force_authenticate(self.other_user)
        for path in ('expenses/', 'tuition-payments/', 'staff-attendance/'):
            self.assertEqual(self.client.get(self.prefix + path).status_code, 403)
