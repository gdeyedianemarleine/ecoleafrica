"""Chaque page ouverte sans paramètre : aucune erreur et aucune donnée d'une autre école."""
from django.urls import NoReverseMatch, get_resolver, reverse
from django.utils import timezone

from django_school_management.result.models import Result
from .models import (
    AutoReminderSchedule, ClassCapacity, FeeConfig, FeeReduction, InKindFee, SMSMessage, TuitionPayment,
)
from .test_modules_ecole import SchoolCase

MARK = 'ZZFUITE'
SKIP = {'receive_sms', 'retry_sms'}  # points d'entrée signés, testés à part


class IsolationSweepTests(SchoolCase):
    def setUp(self):
        super().setUp()
        person = self.foreign.admission_student
        person.name = f'{MARK} Élève'
        person.save()
        self.foreign_department.name = f'{MARK} classe'
        self.foreign_department.save()
        self.agent(f'{MARK}agent', 'teacher', self.other)
        TuitionPayment.objects.create(student=self.foreign, amount=1, receipt_number=f'{MARK}1', ac_session=self.session)
        TuitionPayment.objects.create(student=self.foreign, amount=1, receipt_number=f'{MARK}2', is_deleted=True)
        FeeReduction.objects.create(student=self.foreign, amount=1, reduction_type='scolarite', reason=MARK)
        FeeConfig.objects.create(department=self.foreign_department, statut='Affecté', scolarite_annuelle=5)
        InKindFee.objects.create(student=self.foreign, item_name=MARK)
        ClassCapacity.objects.create(department=self.foreign_department, ac_session=self.session, max_students=5)
        Result.objects.create(student=self.foreign, semester=self.semester, subject=self.subject, theory_marks=5)
        AutoReminderSchedule.objects.create(title=MARK, institute=self.other)
        SMSMessage.objects.create(institute=self.other, recipient_name=MARK, recipient_phone='1', body=MARK,
                                  queued_at=timezone.now())

    def test_every_page(self):
        names = {k for k in get_resolver().namespace_dict['school_modules'][1].reverse_dict if isinstance(k, str)}
        seen, problems = 0, []
        self.client.raise_request_exception = False
        for name in sorted(names - SKIP):
            try:
                address = reverse('school_modules:' + name)
            except NoReverseMatch:
                continue
            for query in ('', '?export=1', '?q=' + MARK[:4]):
                page = self.client.get(address + query)
                seen += page.status_code == 200
                if page.status_code >= 500:
                    problems.append((name, query, page.status_code))
                elif not page.streaming and MARK in page.content.decode('utf-8', 'ignore'):
                    problems.append((name, query, 'fuite'))
        self.assertGreater(seen, 100)
        self.assertEqual(problems, [])
