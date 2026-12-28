from django.test import TestCase
from django.utils import timezone

from .models import FeeInvoice, FeeSchedule, PaymentAllocation, StudentExtendedProfile
from .tests import SchoolModulesFixtureMixin
from .test_workspace import url


class StudentCashierTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.path = url('record_payment')
        self.page = f'{self.path}?student={self.student.pk}'
        self.today = timezone.localdate()
        self.profile = StudentExtendedProfile.objects.create(
            student=self.student, niveau_label='3ème', statut_affecte='Affecté', droit_examen_paye=500,
        )
        self.rate = FeeSchedule.objects.create(
            institute=self.institute, academic_session=self.session, level='3eme',
            assignment_status='assigned', valid_from=self.today, registration_fee=5000,
            annex_fee=4000, bepc_fee=2000, other_fees=1200,
        )

    def quote(self):
        return dict(pupil=self.student.pk, action='issue_fees', due_date=self.today.isoformat(),
                    quote=self.client.get(self.page).context['quote'])

    def test_search_issue_and_partial_payment(self):
        response = self.client.get(self.path, {'q': 'awa kone'})
        self.assertContains(response, f'?student={self.student.pk}')
        response = self.client.get(self.page)
        self.assertContains(response, 'readonly')
        self.assertEqual(response.context['fees'], 11000)
        data = self.quote()
        self.assertRedirects(self.client.post(self.page, data), self.page)
        self.client.post(self.page, data)
        self.assertCountEqual(FeeInvoice.objects.values_list('invoice_type', flat=True),
                              ['registration', 'annex', 'bepc'])
        bill = FeeInvoice.objects.get(invoice_type='registration')
        payment = {'pupil': self.student.pk, 'form-0-invoice': bill.pk, 'form-0-amount': 2100,
                   'form-TOTAL_FORMS': 1, 'form-INITIAL_FORMS': 0, 'method': 'especes', 'reference': 'REF1'}
        response = self.client.post(self.page, payment, follow=True)
        self.assertEqual(response.context['paid'], 2600)
        self.assertEqual(response.context['to_pay'], 8400)
        self.assertContains(response, url('payment_receipt_pdf', PaymentAllocation.objects.get().pk))
        self.assertEqual(self.client.post(self.page, dict(payment, pupil=999999)).status_code, 403)

    def test_unassigned_annual_tuition_and_optional_fees(self):
        self.profile.statut_affecte = 'Non Affecté'
        self.profile.save()
        self.rate.assignment_status = 'unassigned'
        self.rate.tuition_fee = 120000
        self.rate.save()
        response = self.client.post(self.page, dict(self.quote(), option='other'), follow=True)
        # Les 50 000 FCFA déjà versés en direct sur la scolarité ne sont pas réclamés deux fois.
        self.assertEqual(response.context['fees'], 82200)
        self.assertEqual(response.context['pending'], 0)
        self.assertEqual(FeeInvoice.objects.get(invoice_type='tuition').total_amount, 70000)

    def test_recalculate_before_issuing(self):
        quote = self.quote()
        self.rate.annex_fee = 6000
        self.rate.save()
        self.client.post(self.page, quote)
        self.client.post(self.page, dict(self.quote(), option='tuition'))
        self.assertFalse(FeeInvoice.objects.exists())
        self.assertEqual(self.client.get(self.path, {'student': 'abc'}).status_code, 404)
