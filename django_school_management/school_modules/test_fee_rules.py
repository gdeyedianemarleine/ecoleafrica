from django.test import TestCase
from django.utils import timezone

from .forms import FeeScheduleForm
from .models import FeeInvoice, FeeSchedule, StudentExtendedProfile, TuitionPayment
from .test_workspace import url
from .tests import SchoolModulesFixtureMixin


class FeeRulesTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.today = timezone.localdate()
        self.profile = StudentExtendedProfile.objects.create(
            student=self.student, niveau_label='3ème', statut_affecte='Affecté',
            droit_examen_paye=500,
        )
        self.data = dict(
            level='3eme', assignment_status='assigned', valid_from=self.today, status='active',
            registration_fee=5000, annex_fee=4000, bepc_fee=2000, academic_session=self.session.pk,
        )

    def test_tariff_rules(self):
        for field in ['tuition_fee', 'bac_fee']:
            form = FeeScheduleForm(dict(self.data, **{field: 1000}), institute=self.institute)
            self.assertIn(field, form.errors)
        form = FeeScheduleForm(dict(self.data, level='TleC'), institute=self.institute)
        self.assertIn('bepc_fee', form.errors)
        form = FeeScheduleForm(dict(self.data, level='TleC', bepc_fee=0, bac_fee=1000,
                                    assignment_status='unassigned', tuition_fee=150000), institute=self.institute)
        self.assertTrue(form.is_valid(), form.errors)

    def test_issuance_is_idempotent(self):
        self.client.post(url('fee_schedule_create'), self.data)
        schedule = FeeSchedule.objects.get()
        self.assertEqual(schedule.total_fees, 11000)
        path = url('fee_schedule_issue', schedule.pk)
        page = self.client.get(path)
        self.assertEqual(page.context['total'], 10500)
        payload = dict(preview=page.context['preview'], due_date=self.today)
        self.assertEqual(self.client.post(path, payload).status_code, 302)
        self.client.post(path, payload)
        self.assertEqual(FeeInvoice.objects.count(), 3)
        self.assertEqual(FeeInvoice.objects.get(invoice_type='bepc').total_amount, 1500)
        self.assertEqual(self.client.get(path).context['total'], 0)

    def test_manual_invoice_and_legacy_payment(self):
        for kind in ['bac', 'tuition']:
            response = self.client.post(url('fee_invoice_create'), dict(
                student=self.student.pk, invoice_type=kind, total_amount=1200,
                issue_date=self.today, due_date=self.today, status='issued',
            ))
            self.assertIn('invoice_type', response.context['form'].errors)
        self.assertFalse(FeeInvoice.objects.exists())
        self.client.post(url('comptabilite_hub'), {
            'action': 'record_payment', 'student': self.student.pk, 'payment_type': 'scolarite', 'amount': 1250,
        })
        self.assertFalse(TuitionPayment.objects.filter(amount=1250).exists())
