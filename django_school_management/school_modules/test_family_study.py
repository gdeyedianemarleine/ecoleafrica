from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.template.loader import render_to_string
from django.test import TestCase
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result

from .family_study import study_context
from .models import (
    AnnualAcademicResult, DailyAttendance, DevoirMaison, FamilyLink, GradeScaleRecord,
    StudentConductAbsence, SubjectCoefficient, TimetableSlot,
)
from .tests import SchoolModulesFixtureMixin


class FamilyStudyTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.current_session = self.session
        self.institute.save()
        self.other_user.institute = self.institute
        self.other_user.requested_role = 'parent'
        self.other_user.save()
        self.space = SimpleNamespace(role='parent', school=self.institute, user=self.other_user, denied=set())
        self.link = FamilyLink.objects.create(parent=self.other_user, institute=self.institute, student=self.student)
        self.other_school = InstituteProfile.objects.create(name='Autre école', active=True, school_code='7463')

    def section(self, tab, **params):
        context = study_context(self.space, self.student, {'onglet': tab, **params})
        html = render_to_string('school_modules/family/' + tab + '.html', {'student': self.student, **context})
        return context, html

    def test_invalid_link_school_role_or_account(self):
        for field, value in [('role', 'teacher'), ('user', self.user), ('school', self.other_school)]:
            with self.subTest(field=field), patch.object(self.space, field, value), self.assertRaises(PermissionDenied):
                study_context(self.space, self.student, {})
        FamilyLink.objects.filter(pk=self.link.pk).update(active=False)
        with self.assertRaises(PermissionDenied):
            study_context(self.space, self.student, {})
        FamilyLink.objects.filter(pk=self.link.pk).update(active=True, institute=self.other_school)
        self.space.school = self.other_school
        self.other_user.institute = self.other_school
        self.other_user.save()
        with self.assertRaises(PermissionDenied):
            self.section('notes')

    def test_denied_sections_removed_from_summary(self):
        self.space.denied = {'notes', 'emploi_du_temps'}
        self.assertEqual(set(study_context(self.space, self.student, {})), {'study_today'})
        for tab in ['notes', 'absences', 'devoirs', 'planning']:
            with self.subTest(tab=tab), self.assertRaises(PermissionDenied):
                self.section(tab)

    def test_grade_scales_zero_coefficients_and_published_results(self):
        result = Result.objects.create(student=self.student, subject=self.subject, semester=self.semester, theory_marks=18)
        GradeScaleRecord.objects.create(result=result, raw_score=9, scale=10)
        SubjectCoefficient.objects.create(subject=self.subject, department=self.department, coefficient=2)
        subject = Subject.objects.create(name='Français', subject_code=102, instructor=self.teacher,
                                         theory_marks=20, practical_marks=0, created_by=self.user)
        Result.objects.create(student=self.student, subject=subject, semester=self.semester, theory_marks=0)
        report = AnnualAcademicResult.objects.create(
            student=self.student, institute=self.institute, academic_session=self.session,
            department=self.department, level_code='6eme', classe_label='Classe officielle', mga=17,
        )
        context, html = self.section('notes')
        self.assertEqual(context['study_average'], 12)
        self.assertEqual(context['study_grade_count'], 2)
        self.assertIn('9/10', html)
        self.assertNotIn('Classe officielle', html)
        report.validation_status = AnnualAcademicResult.STATUS_VALIDATED
        report.save()
        self.assertIn('Classe officielle', self.section('notes')[1])

    def test_homework_class_deadlines_and_escaping(self):
        other = Department.objects.create(name='5ème B', short_name='5B', code=502, institute=self.institute)
        today = timezone.localdate()
        for department, days, title in [(other, 0, 'Autre classe'), (self.department, -1, 'Passé'),
                                        (self.department, 0, 'À rendre')]:
            DevoirMaison.objects.create(department=department, subject=self.subject, title=title,
                                        due_date=today + timedelta(days=days), instructions='<script>test</script>')
        DevoirMaison.objects.create(department=self.department, subject=self.subject, title='Privé',
                                    due_date=today, notify_parents=False)
        context, html = self.section('devoirs')
        self.assertEqual(context['study_homework_count'], 1)
        self.assertEqual(context['study_next_homework'].title, 'À rendre')
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('Autre classe', html)
        self.assertNotIn('Passé', html)
        _, past = self.section('devoirs', periode='passes', page='invalide')
        self.assertIn('Passé', past)
        self.assertNotIn('À rendre', past)

    def test_previous_session_hides_current_class_and_other_year_reports(self):
        current = AcademicSession.objects.create(year=2026, created_by=self.user)
        self.institute.current_session = current
        self.institute.save()
        AnnualAcademicResult.objects.create(
            student=self.student, institute=self.institute, academic_session=current,
            department=self.department, level_code='6eme', classe_label='Nouvelle classe', mga=17,
            validation_status=AnnualAcademicResult.STATUS_VALIDATED,
        )
        DevoirMaison.objects.create(department=self.department, subject=self.subject, title='Révision',
                                    due_date=timezone.localdate())
        TimetableSlot.objects.create(department=self.department, teacher=self.teacher, subject=self.subject,
                                     day_of_week=1, start_time=time(8), end_time=time(9))
        self.assertNotIn('Nouvelle classe', self.section('notes')[1])
        context = study_context(self.space, self.student, {})
        self.assertIsNone(context['study_next_homework'])
        self.assertIsNone(context['study_next_lesson'])

    def test_attendance_excludes_other_school_and_internal_comments(self):
        for days, status in enumerate(['absent', 'late', 'excused', 'present', 'absent']):
            DailyAttendance.objects.create(
                student=self.student, institute=self.other_school if days == 4 else self.institute,
                day=timezone.localdate() - timedelta(days=days), status=status, note='Confidentiel',
            )
        StudentConductAbsence.objects.create(student=self.student, month_label='2026-09', absence_hours=4)
        context, html = self.section('absences')
        self.assertEqual(context['study_absent_days'], 1)
        self.assertEqual(context['study_late_days'], 1)
        self.assertEqual(context['study_excused_days'], 1)
        self.assertEqual(context['study_absence_hours'], 4)
        self.assertEqual(len(context['study_calls']), 3)
        self.assertNotIn('Confidentiel', html)

    def test_current_lesson_and_next_week(self):
        lesson = TimetableSlot.objects.create(
            department=self.department, teacher=self.teacher, subject=self.subject, day_of_week=1,
            start_time=time(8), end_time=time(9), room='B1',
        )
        now = datetime(2026, 12, 14, 8, 30)
        with patch('django_school_management.school_modules.family_study.timezone.localtime', return_value=now):
            context, html = self.section('planning', jour='2')
        self.assertEqual(context['study_current_lesson'], lesson)
        self.assertEqual(context['study_next_date'], now.date() + timedelta(days=7))
        self.assertEqual(context['study_day'], 2)
        self.assertIn('Aucun cours prévu', html)

    def test_recheck_active_student_before_displaying_class(self):
        TimetableSlot.objects.create(department=self.department, teacher=self.teacher, subject=self.subject,
                                     day_of_week=1, start_time=time(8), end_time=time(9))
        DevoirMaison.objects.create(department=self.department, subject=self.subject, title='Révision',
                                    due_date=timezone.localdate())
        self.assertIsNotNone(study_context(self.space, self.student, {})['study_next_lesson'])
        # La fiche déjà chargée en mémoire ne doit pas donner accès aux cours après un changement.
        students = type(self.student).objects.filter(pk=self.student.pk)
        students.update(ac_session=AcademicSession.objects.create(year=2024))
        context = study_context(self.space, self.student, {})
        self.assertIsNone(context['study_next_lesson'])
        self.assertIsNone(context['study_next_homework'])
        students.update(ac_session=self.session, is_alumni=True)
        for tab in ('accueil', 'planning', 'devoirs'):
            with self.subTest(tab=tab), self.assertRaises(PermissionDenied):
                study_context(self.space, self.student, {'onglet': tab})
