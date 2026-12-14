from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from django_school_management.academics.models import Semester
from django_school_management.result.models import Result
from .models import GradeDeadline, TeacherAssignment, EvaluationMark
from .tests import SchoolModulesFixtureMixin


class EvaluationTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:notes_hub')
        self.data = dict(tab='evaluations', department=self.department.pk, semester=self.semester.pk,
                         subject=self.subject.pk, scale=10, date='2025-10-05')
        self.key = f'mark_{self.student.pk}'

    def sheet(self, **kwargs):
        page = self.client.get(self.url, dict(self.data, **kwargs))
        self.assertContains(page, f'name="{self.key}"')
        return dict(page.context['sheet']['params'], revision=page.context['sheet']['revision'],
                    action='save_evaluation')

    def save(self, score, **kwargs):
        return self.client.post(self.url, {**self.sheet(**kwargs), self.key: score})

    def test_terms_and_idempotent_correction(self):
        self.assertEqual(self.save('7,5').status_code, 302)
        self.assertEqual(self.save('32', scale=40, date='2025-11-10').status_code, 302)
        self.assertEqual(Result.objects.get().scale_record.normalized_20, Decimal('15.50'))
        self.save('8')
        self.assertEqual(EvaluationMark.objects.count(), 2)
        self.assertEqual(Result.objects.get().scale_record.normalized_20, 16)
        self.save('0', scale=20)
        self.assertEqual(Result.objects.get().scale_record.normalized_20, Decimal('10.67'))

    def test_overview_and_correction_preview(self):
        self.save('0')
        self.save('31.25', scale=40)
        selection = {k: self.data[k] for k in ('department', 'semester', 'subject')}
        page = self.client.get(self.url, selection)
        self.assertContains(page, 'Notes par évaluation')
        self.assertNotContains(page, 'id="ev-grid"')
        sheet = page.context['sheet']
        self.assertEqual(sheet['rows'][0]['cells'], [0, Decimal('31.25')])
        self.assertEqual(sheet['rows'][0]['average'], Decimal('7.81'))
        correction = self.client.get(self.url + '?' + sheet['columns'][0]['query'])
        self.assertContains(correction, 'data-sum="3125" data-count="1"')
        self.assertEqual(correction.context['sheet']['rows'][0]['value'], '0.00')
        GradeDeadline.objects.update_or_create(trimestre=1, defaults=dict(is_locked=True))
        self.assertNotContains(self.client.get(self.url, selection), 'id="ev-date"')

    def test_register_filters_and_reopens_saved_grid(self):
        self.save('8')
        self.save('30', scale=40)
        filters = dict(ev_department=self.department.pk, ev_semester=self.semester.pk, ev_subject=self.subject.pk)
        page = self.client.get(self.url, filters)
        self.assertContains(page, 'Ouvrir la grille', count=2)
        item = page.context['register']['page'][0]
        self.assertEqual(item['total'], 1)
        reopened = self.client.get(self.url + '?' + item['query'])
        self.assertContains(reopened, 'id="ev-search"')
        self.assertEqual(reopened.context['sheet']['rows'][0]['value'], '8.00')
        for key in filters:
            self.assertNotContains(self.client.get(self.url, {**filters, key: 98765}), 'Ouvrir la grille')

    def test_register_respects_teacher_term(self):
        self.save('8')
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        term = Semester.objects.create(number=2)
        TeacherAssignment.objects.create(department=self.department, semester=term,
                                         teacher=self.teacher, subject=self.subject)
        self.assertNotContains(self.client.get(self.url), 'Ouvrir la grille')
        self.save('7', semester=term.pk, date='2026-01-10')
        page = self.client.get(self.url)
        self.assertContains(page, 'Ouvrir la grille', count=1)
        self.assertEqual(page.context['register']['page'][0]['semester'], term.pk)

    def test_invalid_or_stale(self):
        data = self.sheet()
        self.assertContains(self.save('11'), 'Corrigez les notes')
        self.assertFalse(Result.objects.exists())
        self.assertEqual(self.client.post(self.url, dict(data, mark_987654=10)).status_code, 403)
        self.save('8')
        self.assertContains(self.client.post(self.url, {**data, self.key: '4'}), 'La grille a changé')
        self.assertEqual(EvaluationMark.objects.get().score, 8)

    def test_legacy_average_and_guards(self):
        legacy = dict(action='save_single', semester=self.semester.pk, subject=self.subject.pk,
                      student=self.student.pk, raw_score='14')
        self.client.post(self.url, legacy)
        self.save('8')
        self.client.post(self.url, legacy)
        self.client.post(self.url, dict(action='delete_grade', result_id=Result.objects.get().pk))
        self.assertEqual(Result.objects.get().scale_record.normalized_20, 15)
        self.assertEqual(EvaluationMark.objects.filter(evaluated_on=None).count(), 1)

    def test_teacher_only_assigned_term_and_lock(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        term = Semester.objects.create(number=2)
        TeacherAssignment.objects.create(department=self.department, semester=term,
                                         teacher=self.teacher, subject=self.subject)
        self.assertEqual(self.client.get(self.url, self.data).status_code, 403)
        self.data.update(semester=term.pk, date='2026-01-10')
        self.save('8')
        GradeDeadline.objects.update_or_create(trimestre=2, defaults=dict(is_locked=True))
        self.assertContains(self.save('9'), 'verrouillée')
        self.assertEqual(EvaluationMark.objects.get().score, 8)

    @patch('django_school_management.school_modules.evaluations.available', return_value=False)
    def test_fallback(self, _):
        self.assertNotContains(self.client.get(self.url), 'id="ev-choice"')
        self.assertEqual(self.client.post(self.url, dict(action='save_evaluation')).status_code, 302)

    def test_grade_scale_api_preserves_calculated_results(self):
        from rest_framework.test import APIClient
        self.save('8')
        record = Result.objects.get().scale_record
        client = APIClient()
        client.force_authenticate(self.user)
        detail = f'/api/v1/modules/grade-scales/{record.pk}/'
        self.assertEqual(client.patch(detail, {'raw_score': '3'}).status_code, 400)
        self.assertEqual(client.delete(detail).status_code, 400)
        record.refresh_from_db()
        self.assertEqual(record.normalized_20, 16)
