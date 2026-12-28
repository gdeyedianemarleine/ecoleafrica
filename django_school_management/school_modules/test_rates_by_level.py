from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from .fee_rules import issue_student_fees, level_code, preview, student_quote
from .forms import FeeScheduleForm
from .models import FeeInvoice, FeeSchedule, StudentExtendedProfile
from .test_workspace import url
from .tests import SchoolModulesFixtureMixin
from .workspace import Workspace


class SchoolRateTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.current_session = self.session
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.space = Workspace(SimpleNamespace(user=self.user, session={}))
        self.today = timezone.localdate()
        self.data = dict(academic_session=self.session, level='6eme', assignment_status='unassigned',
                         valid_from=self.today, institute=self.institute, registration_fee=5000,
                         annex_fee=3000, tuition_fee=100000, uniform_fee=6000, other_fees=500)

    def rate(self, **kwargs):
        return FeeSchedule.objects.create(**dict(self.data, **kwargs))

    def test_matrix_links_all_secondary_levels(self):
        page = self.client.get(url('fee_schedule_list'))
        self.assertEqual(len(page.context['matrix']), 12)
        for key, label, cells in page.context['matrix']:
            self.assertEqual(level_code(label + ' 2'), key)
            self.assertContains(page, f'level={key}&amp;assignment_status=unassigned')
            self.assertContains(page, f'level={key}&amp;assignment_status=assigned')
        editor = self.client.get(url('fee_schedule_create'), dict(annee=self.session.pk,
                                 assignment_status='unassigned', level='TleA'))
        self.assertEqual(editor.context['form']['level'].value(), 'TleA')
        self.assertEqual(editor.context['form']['assignment_status'].value(), 'unassigned')

    def test_quote_deductions_options_and_idempotence(self):
        self.assertEqual(student_quote(self.space, self.student), (None, {}, {}))
        self.rate(canteen_fee=4000, transport_fee=7000)
        StudentExtendedProfile.objects.create(student=self.student, cantine=True, transport=False)
        rate, required, options = student_quote(self.space, self.student)
        # 50 000 FCFA de scolarité déjà versés en direct (jeu d'essai) sont déduits du tarif.
        self.assertEqual(required, dict(registration=5000, annex=3000, tuition=50000, canteen=4000))
        self.assertEqual(options, dict(uniform=6000, other=500))
        with self.assertRaises(ValidationError):
            issue_student_fees(self.space, self.student, rate, dict(required, tuition=1), self.today)
        self.assertFalse(FeeInvoice.objects.exists())
        lines = dict(required, other=500)
        bills = issue_student_fees(self.space, self.student, rate, lines, self.today)
        self.assertEqual(len(bills), 5)
        self.assertEqual(student_quote(self.space, self.student), (rate, {}, dict(uniform=6000)))
        with self.assertRaises(ValidationError):
            issue_student_fees(self.space, self.student, rate, lines, self.today)
        self.assertEqual(FeeInvoice.objects.count(), 5)

    def test_assigned_exam_balance(self):
        StudentExtendedProfile.objects.create(student=self.student, niveau_label='Tle D',
            statut_affecte='Affecté', droit_examen_paye=3000)
        rate = self.rate(level='TleD', assignment_status='assigned', tuition_fee=0, bac_fee=5000)
        self.rate(level='TleD')
        chosen, required, _ = student_quote(self.space, self.student)
        self.assertEqual(chosen, rate)
        self.assertEqual(required, dict(registration=5000, annex=3000, bac=2000))

    def test_specific_rate_precedes_level_in_cashier_and_bulk(self):
        common = self.rate()
        specific = self.rate(batch=self.batch, tuition_fee=125000)
        selected, required, _ = student_quote(self.space, self.student)
        self.assertEqual(selected, specific)
        self.assertEqual(required['tuition'], 75000)
        self.assertEqual(preview(self.space, common)[0], [])
        self.assertEqual(preview(self.space, specific)[0][0][-1], 83000)

    def test_ambiguous_rates_and_class_mismatch(self):
        rate = self.rate()
        self.rate()
        with self.assertRaises(ValidationError):
            student_quote(self.space, self.student)
        with self.assertRaises(ValidationError):
            preview(self.space, rate)
        form = FeeScheduleForm(dict(level='4eme', batch=self.batch.pk, assignment_status='assigned',
            academic_session=self.session.pk, valid_from=self.today, status='active'), institute=self.institute)
        self.assertIn('batch', form.errors)

    def test_rates_by_assignment_link_to_matching_invoices(self):
        rate = self.rate()
        self.rate(assignment_status='assigned', tuition_fee=0)
        page = self.client.get(url('fee_schedule_list'), {'affectation': 'unassigned'})
        self.assertEqual(list(page.context['fee_schedules']), [rate])
        self.assertContains(page, f"{url('fee_invoice_list')}?tarif={rate.pk}")
        chosen, charges, _ = student_quote(self.space, self.student)
        bills = issue_student_fees(self.space, self.student, chosen, charges, self.today)
        invoices = self.client.get(url('fee_invoice_list'), {'tarif': rate.pk})
        self.assertEqual(invoices.context['page_obj'].paginator.count, len(bills))
