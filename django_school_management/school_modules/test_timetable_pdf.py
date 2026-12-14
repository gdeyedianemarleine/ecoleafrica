from datetime import time
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from pypdf import PdfReader

from django_school_management.academics.models import Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.teachers.models import Teacher
from .models import TeacherAssignment, TimetableSlot, UserModulePermission
from .tests import SchoolModulesFixtureMixin
from .test_planning import enroll_for_planning


class TimetablePDFTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:timetable_pdf')
        self.hub = reverse('school_modules:timetable_hub')
        self.second = Department.objects.create(institute=self.institute, name='6ème B', short_name='6B', code=602)
        self.pupil = enroll_for_planning(self, self.second)
        self.second_teacher = Teacher.objects.create(
            employee_id='EMP-002', name='Traoré Annie', designation=self.designation,
            institute=self.institute, created_by=self.user, email='annie@example.test', mobile='0102030405')
        english = Subject.objects.create(name='Anglais', subject_code=779, theory_marks=20, practical_marks=0)
        for teacher, department, subject, day, room in [
            (self.teacher, self.department, self.subject, 1, 'A101'),
            (self.teacher, self.second, self.subject, 2, 'B201'),
            (self.second_teacher, self.department, english, 6, 'C301'),
        ]:
            assignment = TeacherAssignment.objects.create(teacher=teacher, department=department, subject=subject)
            response = self.client.post(reverse('school_modules:teacher_schedule') + f'?teacher={teacher.pk}', {
                'teacher': teacher.pk, 'ecole': self.institute.pk, 'action': 'add_lesson', 'assignment': assignment.pk,
                'day_of_week': day, 'start_time': '08:15', 'duration': 90, 'room': room,
            })
            self.assertEqual(response.status_code, 302)

    def document(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('inline;', response['Content-Disposition'])
        return PdfReader(BytesIO(response.content))

    def test_full_class_reflects_each_teacher_and_deletions(self):
        page = self.client.get(self.hub, {'department': self.department.pk})
        self.assertEqual(page.context['slots_count'], 2)
        self.assertContains(page, self.url)
        doc = self.document(department=self.department.pk)
        self.assertEqual(len(doc.pages), 1)
        text = doc.pages[0].extract_text()
        for value in ('6ème A', 'Kouassi Jean', 'Traoré Annie', 'Mathématiques', 'Anglais',
                      'Samedi', '08:15', '09:45', 'A101', 'C301', '3 h 00', self.institute.name):
            self.assertIn(value, text)
        self.assertNotIn('B201', text)
        TimetableSlot.objects.filter(room='C301').delete()
        self.assertNotIn('Anglais', self.document(department=self.department.pk).pages[0].extract_text())

    def test_teacher_week_and_personal_scope(self):
        self.other_user.institute = self.institute
        self.other_user.requested_role = 'teacher'
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        text = self.document(teacher=self.teacher.pk).pages[0].extract_text()
        self.assertIn('6ème A', text)
        self.assertIn('6ème B', text)
        self.assertNotIn('C301', text)
        self.assertEqual(self.client.get(self.url, {'teacher': self.second_teacher.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.url, {'department': self.department.pk}).status_code, 404)
        self.other_user.requested_role = 'student'
        self.other_user.employee_or_student_id = self.student.registration_number
        self.other_user.save()
        self.assertIn('C301', self.document(department=self.department.pk).pages[0].extract_text())
        self.assertEqual(self.client.get(self.url, {'department': self.second.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.url, {'teacher': self.teacher.pk}).status_code, 404)

    def test_scope_permissions_and_invalid_selections(self):
        school = InstituteProfile.objects.create(name='Autre école', active=True)
        foreign = Department.objects.create(institute=school, name='Autre classe', short_name='ABC', code=890)
        for data in ({}, {'department': foreign.pk}, {'teacher': 'x'}, {'teacher': [1, 2]},
                     {'teacher': self.teacher.pk, 'department': self.department.pk}):
            self.assertEqual(self.client.get(self.url, data).status_code, 404)
        rights = UserModulePermission.objects.create(user=self.user, allowed_modules=['emploi_du_temps'], can_print=False)
        self.assertEqual(self.client.get(self.url, {'teacher': self.teacher.pk}).status_code, 403)
        self.assertNotContains(self.client.get(self.hub), self.url)
        rights.allowed_modules = []
        rights.can_print = True
        rights.save()
        self.assertEqual(self.client.get(self.url, {'teacher': self.teacher.pk}).status_code, 403)

    def test_overflow_and_empty_week(self):
        TimetableSlot.objects.all().delete()
        self.assertIn('Aucun cours', self.document(department=self.department.pk).pages[0].extract_text())
        for hour in range(16):
            TimetableSlot.objects.create(teacher=self.teacher, department=self.department, subject=self.subject,
                                         day_of_week=1, start_time=time(hour), end_time=time(hour, 45),
                                         room=f'Studio-{hour:02}')
        doc = self.document(teacher=self.teacher.pk)
        self.assertGreater(len(doc.pages), 1)
        text = ''.join(p.extract_text() for p in doc.pages)
        for hour in range(16):
            self.assertEqual(text.count(f'Studio-{hour:02}'), 1)

    def test_last_pupil_leaves_after_publication(self):
        self.client.get(self.hub)  # Afficher les confirmations de création avant le départ.
        type(self.pupil).objects.filter(pk=self.pupil.pk).update(is_dropped=True)
        self.assertEqual(self.client.get(self.url, {'department': self.second.pk}).status_code, 404)
        text = self.document(teacher=self.teacher.pk).pages[0].extract_text()
        self.assertIn('A101', text)
        self.assertNotIn('B201', text)
        self.assertNotContains(self.client.get(self.hub), self.second.name)
        self.assertEqual(self.client.get(self.hub, {'continuite': 1}).context['week_count'], 2)
        api = '/api/v1/modules/timetable/'
        self.assertEqual(self.client.get(api).json()['count'], 2)
        hidden = TimetableSlot.objects.get(department=self.second)
        self.assertEqual(self.client.get(f'{api}{hidden.pk}/').status_code, 404)
        self.assertEqual(TimetableSlot.objects.count(), 3)
