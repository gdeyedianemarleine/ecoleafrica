from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.institute.models import InstituteProfile
from django_school_management.financial_documents.models import PayrollEntry
from .models import SchoolExpense, UserSchoolMembership
from .personnel_models import ClockBadge, Payslip, StaffDay
from .tests import SchoolModulesFixtureMixin


def url(name, *args):
    return reverse('school_modules:' + name, args=args)


class PersonnelTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.user)
        self.today = timezone.localdate().isoformat()

    def test_payroll_preview_has_current_rules(self):
        response = self.client.get(url('payroll'))
        self.assertContains(response, 'id="payroll-rules"', count=1)
        self.assertEqual(response.context['payroll_rules']['cmu'], 500)

    def test_payroll(self):
        data = dict(month='2025-08', user=self.other_user.pk, base=100000, bonus=5000, deductions=10000)
        self.client.post(url('payroll'), dict(data, deductions=120000))
        self.assertFalse(Payslip.objects.exists())
        self.client.post(url('payroll'), data)
        self.client.post(url('payroll'), data)
        slip = Payslip.objects.get()
        self.assertEqual(slip.net, 83085)
        detail = url('payslip', slip.pk)
        payment = dict(action='pay', reference='VIR-01')
        self.client.post(detail, payment)
        self.assertFalse(SchoolExpense.objects.exists())
        # Double contrôle : la personne qui prépare ne valide pas.
        self.client.post(detail, {'action': 'approve'})
        self.assertIsNone(Payslip.objects.get().approved_at)
        director = get_user_model().objects.create_user(
            username='directrice', password='Zk8!pomme-verte', requested_role='director', approval_status='a',
            institute=self.institute)
        self.client.force_login(director)
        self.client.post(detail, {'action': 'approve'})
        self.client.force_login(self.user)
        self.client.post(detail, {'action': 'discard'})
        self.client.post(detail, payment)
        self.client.post(detail, payment)
        self.assertContains(self.client.get(detail), 'VIR-01')
        expense = SchoolExpense.objects.get()
        entry = PayrollEntry.objects.get()
        self.assertEqual(entry.linked_expense, expense)
        self.assertEqual(entry.net_to_pay, slip.net)
        self.assertTrue(entry.is_locked)
        self.assertEqual((expense.institute_id, expense.category, expense.amount), (self.institute.pk, 'salaire', 83085))

    def test_school_scope(self):
        other = InstituteProfile.objects.create(name='Autre école', school_code='QA889', active=True)
        self.other_user.institute = other
        self.other_user.save()
        self.client.post(url('payroll'), dict(month='2025-08', user=self.other_user.pk,
                                              base=100000, bonus=0, deductions=0))
        self.assertFalse(Payslip.objects.exists())
        self.client.post(url('staff_attendance'), {'user': self.other_user.pk, 'date': self.today, 'status': 'absent'})
        self.assertFalse(StaffDay.objects.exists())
        UserSchoolMembership.objects.create(institute=self.institute, user=self.other_user, role='teacher')
        self.client.post(url('staff_attendance'), {'user': self.other_user.pk, 'date': self.today, 'status': 'absent'})
        self.assertEqual(StaffDay.objects.get().institute_id, self.institute.pk)

    def test_self_service(self):
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(url('payroll')).status_code, 403)
        self.assertEqual(self.client.get(reverse('financial_documents:payroll_list')).status_code, 403)
        self.assertEqual(self.client.get(url('zktime')).status_code, 403)
        self.client.post(url('staff_attendance'), {'user': self.user.pk, 'date': '2000-01-01', 'status': 'absent'})
        day = StaffDay.objects.get()
        self.assertEqual((day.user, day.date.isoformat(), day.status), (self.other_user, self.today, 'present'))
        self.assertNotContains(self.client.get(url('staff_attendance')), self.user.get_full_name())

    def test_zktime(self):
        clock = url('zktime')
        self.client.post(clock, dict(action='setup', name='Accueil', delimiter='semi', enabled='on',
                                     date_format='%Y-%m-%d', badge_column='PIN', time_column='DateTime'))
        self.client.post(clock, dict(action='badge', user=self.other_user.pk, badge='001'))
        self.assertEqual(ClockBadge.objects.get().badge, '001')

        def upload(rows):
            content = ('PIN;DateTime\n' + rows).encode()
            return self.client.post(clock, {'action': 'upload', 'file': SimpleUploadedFile('logs.csv', content)})

        rows = '001;2025-01-10 17:00\n001;2025-01-10 08:30:00\n'
        self.assertContains(upload(rows + '999;2025-01-10 09:15'), 'matricule inconnu')
        self.assertFalse(StaffDay.objects.exists())
        upload(rows)
        upload(rows)
        self.assertEqual(StaffDay.objects.get().duration, '8 h 30')
        self.client.post(url('staff_attendance'), dict(user=self.other_user.pk, date='2025-01-10',
                                                        status='present', arrival_time='08:00', departure_time='17:00'))
        upload(rows)
        self.assertEqual(StaffDay.objects.get().duration, '9 h 00')
