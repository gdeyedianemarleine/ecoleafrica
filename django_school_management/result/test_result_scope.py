from django.test import TestCase
from django.urls import reverse

from django_school_management.institute.models import InstituteProfile
from django_school_management.academics.models import Department, Subject
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin
from django_school_management.school_modules.models import GradeDeadline, TeacherAssignment, UserSchoolMembership
from .models import Result, SubjectGroup


class ResultScopeTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.other = InstituteProfile.objects.create(name='Collège autre')
        self.other_dept = Department.objects.create(name='Autre classe externe', short_name='ALT',
                                                    code=980, created_by=self.user, institute=self.other)
        self.lookup = reverse('result:find_student', args=[self.student.temporary_id])
        self.detail = reverse('result:result_detail_view', args=[self.student.pk])
        self.home = reverse('result:result_home')
        self.entry = reverse('result:result_entry')
        self.group = SubjectGroup.objects.create(department=self.department, semester=self.semester)
        self.group.subjects.add(self.subject)
        self.data = {'student_id':self.student.temporary_id, 'semester':self.semester.pk,
                     f'theory_marks.{self.subject.pk}': '14'}

    def test_result_pages(self):
        for url in (self.home, self.detail, self.lookup, self.entry,
                    reverse('students:student_sis', args=[self.student.pk]),
                    reverse('result:subject_groups'), reverse('result:create_subject_group')):
            with self.subTest(url=url):
                response = self.client.get(url, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, self.other_dept.name)

    def test_educator_membership_blocks_grade_routes_even_for_global_admin(self):
        membership = UserSchoolMembership.objects.create(user=self.user, institute=self.institute, role='educator')
        urls = [
            self.home, self.detail, self.lookup, self.entry,
            reverse('students:student_sis', args=[self.student.pk]),
            reverse('school_modules:export_grades'),
            reverse('school_modules:excel_students') + '?type=moyennes_annuelles',
            *(reverse('school_modules:print_document', args=[doc])
              for doc in ('bulletin', 'resultats_trimestriels', 'tableau_honneur')),
        ]
        for role in ('educateur', 'educator'):
            membership.role = role
            membership.save(update_fields=['role'])
            for url in urls:
                with self.subTest(role=role, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(self.entry, self.data).status_code, 403)
            self.assertEqual(self.client.post(reverse('school_modules:exports_excel_hub'), {
                'export_type': 'rapport_trimestriel',
            }).status_code, 403)
        self.assertFalse(Result.objects.exists())

    def test_lookup_is_private(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.lookup).status_code, 302)
        self.other_user.institute = self.other
        self.other_user.requested_role = 'admin'
        self.other_user.save()
        self.client.force_login(self.other_user)
        for url in [self.lookup, self.detail]:
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(self.entry,self.data).status_code, 404)

    def test_assignment_and_term(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        TeacherAssignment.objects.create(teacher=self.teacher, department=self.department, subject=self.subject)
        other = Subject.objects.create(name='Musique privée', subject_code=222, theory_marks=20, practical_marks=0, created_by=self.user)
        self.group.subjects.add(other)
        Result.objects.create(student=self.student, semester=self.semester, subject=other, theory_marks=17, practical_marks=0)
        self.client.force_login(self.other_user)
        self.assertNotContains(self.client.get(self.home, {'semester':self.semester.pk}, follow=True), other.name)
        self.assertEqual(self.client.post(self.entry, dict(self.data, **{f'theory_marks.{other.pk}': '10'})).status_code, 404)
        self.assertFalse(Result.objects.filter(subject=self.subject).exists())
        self.assertEqual(self.client.post(self.entry, self.data).status_code, 302)
        self.assertEqual(Result.objects.get(subject=self.subject).total_marks, 14)
        GradeDeadline.objects.update_or_create(trimestre=1, defaults={'is_locked': True})
        self.assertEqual(self.client.post(self.entry, self.data).status_code, 403)

    def test_invalid_marks_rejected_and_group_cannot_cross_schools(self):
        payload = {**self.data, f'theory_marks.{self.subject.pk}': '21'}
        self.assertEqual(self.client.post(self.entry, payload).status_code, 302)
        self.assertFalse(Result.objects.exists())
        create = reverse('result:create_subject_group')
        self.assertEqual(self.client.post(create, {
            'department': self.other_dept.pk,
            'semester': self.semester.pk,
            'subject': self.subject.pk,
        }).status_code, 404)
        self.assertFalse(SubjectGroup.objects.filter(department=self.other_dept).exists())

    def test_teacher_without_staff_identifier_has_no_lookup(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = ''
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.lookup).status_code, 403)

    def test_student_detail_handles_optional_photo(self):
        self.assertNotContains(self.client.get(self.detail, follow=True), 'alt="Photo de')
        admission = self.student.admission_student
        admission.photo = 'portraits/test-exemple.jpg'
        admission.save(update_fields=['photo'])
        self.assertContains(self.client.get(self.detail, follow=True), admission.photo.url)
