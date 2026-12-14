from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import Subject
from .models import CahierDeTexteEntry, DevoirMaison, TeacherAssignment, SMSMessage, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class PedagogyTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.lesson = reverse('school_modules:cahier_de_texte')
        self.tasks = reverse('school_modules:devoirs_notifications')
        self.dashboard = reverse('school_modules:teacher_dashboard_ecolemedia')
        self.assignment = TeacherAssignment.objects.create(teacher=self.teacher, batch=self.batch, subject=self.subject)
        self.data = dict(action='create', assignment=f'{self.department.pk}-{self.subject.pk}-{self.teacher.pk}', title='Géométrie')
        self.today = timezone.localdate()

    def test_teacher_rules(self):
        other = Subject.objects.create(name='Physique', subject_code=201, theory_marks=20, practical_marks=0, created_by=self.user)
        self.assertNotContains(self.client.get(self.lesson), other.name)
        data = dict(self.data, lesson_content='Triangles', duration_hours='1.5', session_date=self.today)
        for change in [dict(session_date=self.today + timedelta(days=1)), dict(duration_hours='-2'), dict(session_date='invalid'),
                       dict(assignment=f'{self.department.pk}-{other.pk}-{self.teacher.pk}')]:
            self.assertEqual(self.client.post(self.lesson, dict(data, **change)).status_code, 200)
        self.assertFalse(CahierDeTexteEntry.objects.exists())
        self.assertRedirects(self.client.post(self.lesson, data), self.lesson)
        self.assertEqual(CahierDeTexteEntry.objects.get().teacher, self.teacher)
        self.assertContains(self.client.get(self.dashboard), 'Géométrie')
        self.assignment.delete()
        self.assertNotContains(self.client.get(self.dashboard), 'Géométrie')
        self.assertNotContains(self.client.get(self.lesson), 'Triangles')

    def test_notifications(self):
        data = dict(self.data, instructions='Page 10', devoir_type='devoir_maison', due_date=self.today)
        self.client.post(self.tasks, dict(data, due_date=self.today - timedelta(days=1)))
        self.assertFalse(DevoirMaison.objects.exists())
        self.assertRedirects(self.client.post(self.tasks, data), self.tasks)
        item = DevoirMaison.objects.get()
        notify = dict(action='notify', devoir_id=item.pk)
        self.assertEqual(self.client.post(self.tasks, notify).status_code, 403)
        item.notify_parents = True
        item.save()
        self.student.guardian_mobile = '0700000001'
        self.student.save()
        for _ in range(2):
            self.assertRedirects(self.client.post(self.tasks, notify), self.tasks)
        self.assertEqual(SMSMessage.objects.get(category='devoir').student, self.student)

    def test_readonly(self):
        UserModulePermission.objects.create(user=self.other_user, allowed_modules=['notes'], can_create=False, can_edit=False)
        self.assertNotContains(self.client.get(self.lesson), 'Nouvelle séance')
        self.assertEqual(self.client.post(self.lesson, self.data).status_code, 403)

    def test_empty_class_hidden_without_deleting_courses_or_assignments(self):
        lesson = dict(self.data, lesson_content='Triangles', duration_hours=1, session_date=self.today)
        task = dict(self.data, instructions='Exercices', devoir_type='devoir_maison', due_date=self.today)
        self.assertRedirects(self.client.post(self.lesson, lesson), self.lesson)
        self.assertRedirects(self.client.post(self.tasks, task), self.tasks)
        self.assertEqual(self.client.get(self.dashboard).context['classes'], [self.department])

        self.student.is_dropped = True
        self.student.save()
        for user in (self.other_user, self.user):
            self.client.force_login(user)
            dashboard = self.client.get(self.dashboard).context
            self.assertEqual(dashboard['classes'], [])
            self.assertEqual(dashboard['my_entries_count'], 0)
            self.assertEqual(dashboard['my_devoirs_count'], 0)
            for url, data in ((self.lesson, lesson), (self.tasks, task)):
                response = self.client.get(url, {'department': self.department.pk})
                self.assertEqual(response.context['departments'], [])
                self.assertFalse(response.context['has_assignment'])
                self.assertFalse(response.context['page_obj'].object_list)
                self.assertTrue(self.client.post(url, data).context['form'].has_error('assignment'))

        self.assertEqual(CahierDeTexteEntry.objects.count(), 1)
        self.assertEqual(DevoirMaison.objects.count(), 1)
        self.assertTrue(TeacherAssignment.objects.filter(pk=self.assignment.pk).exists())
        self.student.is_dropped = False
        self.student.save()
        self.assertEqual(self.client.get(self.dashboard).context['classes'], [self.department])
