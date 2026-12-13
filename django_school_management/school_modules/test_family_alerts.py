from .family_test_utils import force_parent
import os
from unittest.mock import patch

from django.db import transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .family_alerts import deliver, mobile
from .models import FamilyLink, PaymentAllocation, StudentSanction, TuitionPayment
from .tests import SchoolModulesFixtureMixin
from .vie_models import DailyAttendance


@patch.dict(os.environ, TWILIO_ACCOUNT_SID='AC' + 'a'*32, TWILIO_AUTH_TOKEN='dummy',
            TWILIO_FROM_NUMBER='+12345678901', TWILIO_MESSAGING_SERVICE_SID='')
class AlertTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        parent = self.other_user
        parent.institute = self.institute
        parent.requested_role = 'parent'
        parent.save()
        self.link = FamilyLink.objects.create(student=self.student, parent=parent, institute=self.institute)
        self.client.force_login(self.user)
        self.url = reverse('school_modules:family_links')
        self.contact = dict(action='sms', id=self.link.pk, phone='07 01 02 03 04', consent='on')
        self.client.post(self.url, self.contact)
        mock = patch('django_school_management.school_modules.family_alerts.requests.post')
        self.post = mock.start()
        self.addCleanup(mock.stop)
        self.post.return_value.status_code = 201
        self.post.return_value.json.return_value = {'sid': 'SMtest'}

    def new_payment(self):
        return TuitionPayment.objects.create(student=self.student, amount=2500, receipt_number='ABC')

    def test_payment(self):
        self.assertContains(self.client.get(self.url), '+2250701020304')
        with self.captureOnCommitCallbacks(execute=True):
            payment = self.new_payment()
            payment.save()
            self.post.assert_not_called()
        alert = self.link.alerts.get(payment=payment)
        self.assertEqual(alert.status, 'accepted')
        deliver(alert.pk)
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.kwargs['data']['To'], '+2250701020304')
        force_parent(self.client, self.other_user)
        self.assertContains(self.client.get(reverse('parents:home')), 'Paiement enregistré')

    def test_allocation_confirmed_only(self):
        with self.captureOnCommitCallbacks(execute=True):
            payment = PaymentAllocation.objects.create(student=self.student, payment_date=timezone.now(),
                receipt_number='A', idempotency_key='a', payment_method='especes', amount=2500)
        self.post.assert_not_called()
        with self.captureOnCommitCallbacks(execute=True):
            payment.transaction_status = 'completed'
            payment.save()
            payment.save()
        self.post.assert_called_once()

    def test_attendance(self):
        with self.captureOnCommitCallbacks(execute=True):
            call = DailyAttendance.objects.create(student=self.student, institute=self.institute,
                day=timezone.localdate(), status='late')
        self.post.assert_not_called()
        with self.captureOnCommitCallbacks(execute=True):
            for status in ('absent', 'excused'):
                call.status = status
                call.save()
        self.post.assert_called_once()
        self.assertIn('Absence', self.post.call_args.kwargs['data']['Body'])

    def test_sanction(self):
        url = reverse('school_modules:student_dossier', args=[self.student.pk])
        data = dict(action='sanction', kind='warning', reason='Détail privé', day=timezone.localdate())
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(url, data).status_code, 302)
        self.post.assert_called_once()
        self.assertNotIn(data['reason'], self.post.call_args.kwargs['data']['Body'])
        force_parent(self.client, self.other_user)
        self.assertContains(self.client.get(reverse('parents:home'), {'onglet':'sanctions'}), data['reason'])
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(StudentSanction.objects.count(), 1)

    def test_rollback_and_revocation(self):
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.new_payment()
                transaction.set_rollback(True)
            self.new_payment()
            self.client.post(self.url, dict(action='revoke', id=self.link.pk))
        self.post.assert_not_called()

    def test_no_consent(self):
        self.assertEqual(mobile('0203040506'), '')
        self.client.post(self.url, dict(self.contact, stop='1'))
        self.client.post(self.url, dict(self.contact, consent=''))
        with self.captureOnCommitCallbacks(execute=True):
            self.new_payment()
        self.post.assert_not_called()
        self.assertEqual(self.link.alerts.get().status, 'portal')

    def test_retry(self):
        self.post.return_value.status_code = 429
        with self.captureOnCommitCallbacks(execute=True):
            payment = self.new_payment()
        self.assertEqual(self.link.alerts.get(payment=payment).status, 'pending')
        self.post.return_value.status_code = 201
        self.client.logout()
        url = reverse('school_modules:retry_sms')
        with patch.dict(os.environ, CRON_SECRET='fixture'):
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.get(url, HTTP_AUTHORIZATION='Bearer fixture').status_code, 200)
        self.assertEqual(self.link.alerts.get(payment=payment).status, 'accepted')

    def test_second_parent_and_no_resend_after_timeout(self):
        import requests
        from django.contrib.auth import get_user_model
        other = get_user_model().objects.create_user(username='secondparent', approval_status='a',
                                                       requested_role='parent', institute=self.institute)
        link = FamilyLink.objects.create(parent=other, student=self.student, institute=self.institute)
        self.client.post(self.url, dict(self.contact, id=link.pk, phone='0500000000'))
        self.post.side_effect = requests.Timeout()
        with self.captureOnCommitCallbacks(execute=True):
            payment = self.new_payment()
        self.assertEqual(self.post.call_count, 2)
        for parent in [self.link, link]:
            alert = parent.alerts.get(payment=payment)
            self.assertEqual(alert.status, 'unknown')
            deliver(alert.pk)
        self.assertEqual(self.post.call_count, 2)
