"""École de test. Les taux validés ici servent uniquement aux tests."""
from datetime import date

from django.contrib.auth import get_user_model
from django.utils import timezone

from django_school_management.institute.models import InstituteProfile
from django_school_management.payroll.models import (
    PayrollSettings, RegulatoryScale, SalaryProfile, StaffContract, StaffFile,
)
from django_school_management.payroll.services import ledger, runs, setup

MONTH = date(2026, 9, 1)


def account(name, role, school, **extra):
    return get_user_model().objects.create_user(
        username=name, email=f'{name}@ecole.test', password='Password123!', first_name=name.title(), last_name='Test',
        requested_role=role, approval_status='a', institute=school, **extra)


class PayrollFixture:
    @classmethod
    def setUpTestData(cls):
        cls.school = InstituteProfile.objects.create(name='École Paie', school_code='PAY001', active=True, onboarding_completed=True)
        cls.accountant = account('comptable', 'comptable', cls.school)
        cls.boss = account('direction', 'directeur_general', cls.school)
        cls.cashier = account('caisse', 'caissiere', cls.school)
        setup.initialize(cls.school, cls.accountant)
        PayrollSettings.objects.filter(institute=cls.school).update(max_deduction_percent=50)

    @classmethod
    def validate_scales(cls, school=None):
        school = school or cls.school
        RegulatoryScale.objects.create(
            institute=school, code='CNPS_AT', label='CNPS accidents du travail', kind='contribution', valid_from=date(2023, 1, 1),
            parameters={'employer_rate': '0.02', 'ceiling': 70000}, source='https://exemple.test/', legal_reference='Test')
        for scale in RegulatoryScale.objects.filter(institute=school, status='proposed'):
            scale.legal_reference = 'Référence de test'
            if scale.code == 'ITS':
                scale.parameters = {**scale.parameters, 'family_reduction': {'2': 5500}}
            scale.save()
            setup.validate_scale(scale, cls.accountant, 'Expert de test', 'Avis de test')
        ledger.validate_accounts(school, cls.accountant)

    @classmethod
    def person(cls, number=1, salary=200000, school=None, start=date(2024, 1, 1), **extra):
        school = school or cls.school
        profile = extra.pop('profile', {})
        staff = StaffFile.objects.create(**{
            'institute': school, 'matricule': f'M{number:04d}', 'last_name': f'AGENT {number:04d}', 'first_names': 'Awa',
            'cnps_number': f'C{number}', 'category': 'B1', 'marital_status': 'single', 'hire_date': start, **extra})
        StaffContract.objects.create(institute=school, staff=staff, kind='cdi', start=start)
        cls.salary(staff, salary, start, **profile)
        return staff

    @classmethod
    def salary(cls, staff, amount, start, **extra):
        return SalaryProfile.objects.create(**{
            'institute': staff.institute, 'staff': staff, 'effective_from': start, 'base_salary': amount, 'reason': 'Test',
            'status': 'approved', 'approved_at': timezone.now(), 'approved_by': cls.boss, 'payment_method': 'especes', **extra})

    def drain(self, run, issue=False, limit=25):
        step = runs.issue_batch if issue else runs.compute_batch
        while not (state := step(run, self.boss, limit))['finished']:
            pass
        run.refresh_from_db()
        return state

    def computed(self, period=MONTH):
        run = runs.start(self.school, period, self.accountant)
        self.drain(run)
        return run

    def approved(self, period=MONTH):
        run = runs.control(self.computed(period), self.accountant)
        return runs.approve(run, self.boss)

    def issued(self, period=MONTH):
        run = runs.begin_issue(self.approved(period), self.boss)
        self.drain(run, True)
        return run
