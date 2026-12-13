from django.test import TestCase
from django.urls import reverse

from django_school_management.accounts.views_school_auth import SESSION_SCHOOL_ID_KEY
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import (
    TeacherAssignment, UserModulePermission, UserSchoolMembership,
)
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin
from .models import Teacher


class TeacherRoutesTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.directory = reverse('school_modules:enseignants')
        self.other = InstituteProfile.objects.create(name='École B')
        self.outside = Teacher.objects.create(
            institute=self.other, designation=self.designation, employee_id='EMP-002', name='Externe',
        )

    def test_detail_and_redirects(self):
        TeacherAssignment.objects.create(teacher=self.teacher, department=self.department, subject=self.subject)
        detail = self.client.get(reverse('teachers:teacher_details', args=[self.teacher.pk]))
        for value in [self.teacher.name, self.department.name, self.subject.name]:
            self.assertContains(detail, value)
        self.assertNotContains(detail, 'Supprimer le profil')
        for name in ['all_teacher', 'add_teacher', 'designations', 'create_designation']:
            self.assertRedirects(self.client.get(reverse('teachers:' + name)), self.directory)
        edit = self.client.get(reverse('teachers:update_teacher', args=[self.teacher.pk]), follow=True)
        self.assertEqual(edit.context['form'].instance.pk, self.teacher.pk)

    def test_active_school(self):
        UserSchoolMembership.objects.create(user=self.user, institute=self.other, role='director', is_active=True)
        session = self.client.session
        session[SESSION_SCHOOL_ID_KEY] = self.other.pk
        session.save()
        for name in ['teacher_details', 'update_teacher']:
            response = self.client.get(reverse('teachers:' + name, args=[self.teacher.pk]))
            self.assertEqual(response.status_code, 404)
        self.assertContains(self.client.get(reverse('teachers:teacher_details', args=[self.outside.pk])), 'Externe')

    def test_read_only(self):
        perm = UserModulePermission.objects.create(user=self.user, allowed_modules=['profs'],
                                                    can_edit=False, can_create=False)
        url = reverse('teachers:teacher_details', args=[self.teacher.pk])
        self.assertNotContains(self.client.get(url), 'Modifier la fiche')
        self.assertEqual(self.client.get(reverse('teachers:update_teacher', args=[self.teacher.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('teachers:add_teacher')).status_code, 403)
        perm.allowed_modules = ['notes']
        perm.save()
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_no_writes(self):
        delete = reverse('teachers:delete_teacher', args=[self.teacher.pk])
        self.assertEqual(self.client.get(delete).status_code, 410)
        for url in [delete, reverse('teachers:update_teacher', args=[self.teacher.pk]),
                    reverse('teachers:add_teacher'), reverse('teachers:create_designation')]:
            self.assertEqual(self.client.post(url).status_code, 405)
        self.teacher.refresh_from_db()

    def test_teacher_portal(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        portal = reverse('teachers:teacher_my_portal', args=[self.teacher.employee_id])
        self.assertRedirects(self.client.get(portal), reverse('school_modules:teacher_dashboard_ecolemedia'))
        foreign = reverse('teachers:teacher_my_portal', args=[self.outside.employee_id])
        self.assertEqual(self.client.get(foreign).status_code, 404)
        self.assertEqual(self.client.get(reverse('teachers:all_teacher')).status_code, 403)
