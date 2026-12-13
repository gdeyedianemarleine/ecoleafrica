from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Subject
from .models import TeacherAssignment, TimetableSlot, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class PlanningFilterTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.other = Subject.objects.create(name='Espagnol', subject_code=702, theory_marks=20, practical_marks=0)
        self.course, self.alt = [
            TeacherAssignment.objects.create(teacher=self.teacher, department=self.department, subject=subject)
            for subject in (self.subject, self.other)
        ]
        self.url = reverse('school_modules:timetable_hub')
        self.filtered = (f'{self.url}?subject={self.subject.pk}&department={self.department.pk}'
                         f'&teacher={self.teacher.pk}')

    def test_week_precedes_forms_and_links_keep_the_other_filters(self):
        page = self.client.get(self.filtered)
        html = page.content.decode()
        for panel in ('planning', 'indisponibilites'):
            self.assertContains(page, f'href="#{panel}"')
            self.assertLess(html.index('id="tt-week-grid"'), html.index(f'id="{panel}"'))
        self.assertContains(page, f'href="?continuite=1&amp;absent={self.teacher.pk}"')
        self.assertContains(page, f'href="{self.url}?department={self.department.pk}&amp;teacher={self.teacher.pk}"')
        self.assertContains(page, f'href="{self.url}?subject={self.subject.pk}&amp;teacher={self.teacher.pk}"')
        self.assertContains(page, f'href="{self.url}?subject={self.subject.pk}&amp;department={self.department.pk}"')
        self.assertContains(page, 'Réinitialiser')
        self.assertNotContains(self.client.get(self.url), 'aria-label="Filtres actifs"')

    def test_filter_limits_preview_and_publication_and_return_link(self):
        page = self.client.post(self.filtered, {'action': 'preview'})
        self.assertEqual(page.context['courses'], [self.course])
        self.assertEqual(len(page.context['proposals']), 1)
        self.assertContains(page, f'?subject={self.subject.pk}&amp;department={self.department.pk}'
                                  f'&amp;teacher={self.teacher.pk}#affectations')
        response = self.client.post(self.filtered, {'action': 'publish', 'digest': page.context['digest']})
        self.assertRedirects(response, self.filtered)
        self.assertEqual(TimetableSlot.objects.get().subject, self.subject)
        self.assertEqual(self.client.get(self.url, {'subject': self.other.pk}).context['slots_count'], 0)
        self.assertEqual(self.client.get(self.filtered).context['slots_count'], 1)

    def test_wrong_subject_refused_for_manual_lesson(self):
        data = dict(action='add_slot', assignment=self.alt.pk, day_of_week=1, start_time='08:00', end_time='09:00')
        self.assertEqual(self.client.post(self.filtered, data).status_code, 403)
        self.assertFalse(TimetableSlot.objects.exists())
        self.assertRedirects(self.client.post(self.filtered, dict(data, assignment=self.course.pk)), self.filtered)

    def test_readonly_and_create_only(self):
        rights = UserModulePermission.objects.create(user=self.user, allowed_modules=['emploi_du_temps'],
            can_create=False, can_edit=False, can_print=False, can_delete=False)
        page = self.client.get(self.filtered)
        self.assertEqual(self.client.get(reverse('school_modules:notes_hub')).status_code, 403)
        self.assertNotContains(page, 'id="planning"')
        self.assertNotContains(page, 'href="#planning"')
        self.assertNotContains(page, 'Bloquer cet horaire')
        self.assertNotContains(page, 'Imprimer la semaine')
        rights.can_create = True
        rights.save()
        self.assertContains(self.client.post(self.filtered, {'action': 'preview'}), 'Publier ces séances')

    def test_teacher_filter_excludes_others_and_unplanned_subjects(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.filtered).status_code, 404)
