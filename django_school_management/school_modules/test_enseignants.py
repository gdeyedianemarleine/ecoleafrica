from datetime import date, time
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from django_school_management.institute.models import InstituteProfile
from django_school_management.teachers.models import Teacher
from .models import TeacherAssignment, TimetableSlot, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class AnnuaireTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:enseignants')
        self.create = reverse('school_modules:create_teacher_account')
        self.school = self.institute
        self.other = InstituteProfile.objects.create(name='Autre école')
        self.data = dict(action='create_teacher', ecole=self.school.pk, employee_id='ens-1', name='Awa Test',
                         designation_title='Professeur', mobile='+225 07 00 00 00 00')
        self.login = dict(ecole=self.school.pk, nom='Ndiaye', prenoms='Jean', login='prof.test',
                          matricule='P-405', mp='P@ssSimulation314', mp2='P@ssSimulation314',
                          email='prof@example.org', date_naiss='1991-01-21', telephone='0102030405',
                          department=self.department.pk, idmatiere=self.subject.pk)

    def test_create_edit_and_duplicate(self):
        self.assertEqual(self.client.post(self.url, self.data).status_code, 302)
        teacher = self.school.teachers.get(employee_id='ENS-1')
        self.assertEqual(teacher.mobile, '0700000000')
        self.assertContains(self.client.post(self.url, self.data), 'Ce matricule existe déjà')
        update = dict(self.data, teacher=teacher.pk, employee_id='CHANGED', action='edit_teacher', name='Awa Soro')
        self.assertEqual(self.client.post(self.url, update).status_code, 302)
        teacher.refresh_from_db()
        self.assertEqual((teacher.employee_id, teacher.name), ('ENS-1', 'Awa Soro'))
        self.assertNotContains(self.client.get(self.url, {'q':'ENS-1'}), self.teacher.name)

    def test_scope_and_permissions(self):
        outside = Teacher.objects.create(institute=self.other, designation=self.designation, employee_id='X', name='Externe')
        self.assertEqual(self.client.get(self.url, {'modifier':outside.pk}).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(self.data, action='edit_teacher', teacher=outside.pk)).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(self.data, ecole=self.other.pk)).status_code, 403)
        UserModulePermission.objects.create(user=self.user, allowed_modules=['profs'], can_edit=False, can_create=False)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.assertEqual(self.client.post(self.create, self.login).status_code, 403)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_account_link(self):
        self.other_user.institute = self.other
        self.other_user.save()
        data = dict(action='link_teacher', account=self.other_user.pk, teacher=self.teacher.pk, ecole=self.school.pk)
        self.assertEqual(self.client.post(self.url, data).status_code, 404)
        self.other_user.institute = self.school
        self.other_user.save()
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.other_user.refresh_from_db()
        self.assertEqual(self.other_user.employee_or_student_id, self.teacher.employee_id)
        self.assertContains(self.client.get(self.url), 'Compte actif rattaché')

    def test_create_account_and_assignment(self):
        self.assertContains(self.client.get(self.create), 'Créer un compte professeur')
        response = self.client.post(self.create, self.login)
        self.assertEqual(response.status_code, 302, response.context['form'].errors if response.status_code == 200 else '')
        teacher = self.school.teachers.get(employee_id='P-405')
        self.assertEqual(teacher.date_of_birth, date(1991,1,21))
        self.assertEqual(get_user_model().objects.get(username='prof.test').employee_or_student_id, 'P-405')
        self.assertTrue(TeacherAssignment.objects.filter(teacher=teacher, department=self.department, subject=self.subject).exists())
        TimetableSlot.objects.create(day_of_week=1, teacher=teacher, department=self.department, subject=self.subject,
                                     start_time=time(8,0), end_time=time(9,30))
        self.assertContains(self.client.get(self.url), '1 h 30')

    def test_account_with_specialty_without_class(self):
        self.assertEqual(self.client.post(self.create, dict(self.login, department='')).status_code, 302)
        teacher = self.school.teachers.get(employee_id='P-405')
        self.assertTrue(teacher.class_assignments.filter(subject=self.subject, department=None).exists())

    def test_account_rollback_and_validation(self):
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        for data in [self.login, dict(self.login, date_naiss='2100-02-10'), dict(self.login, mp2='invalide')]:
            result = self.client.post(self.create, data)
            self.assertEqual(result.status_code, 200)
            self.assertNotContains(result, self.login['mp'])
            self.assertFalse(get_user_model().objects.filter(username=self.login['login']).exists())
            self.assertFalse(self.school.teachers.filter(employee_id='P-405').exists())

    def console_account(self):
        from django_school_management.platform_admin.models import PlatformAuditEvent
        from .models import UserSchoolMembership
        user = get_user_model().objects.create_user(
            username='profconsole', email='console@example.org', institute=self.school,
            requested_role='teacher', is_active=True, approval_status='a',
        )
        UserSchoolMembership.objects.create(user=user, institute=self.school, role='teacher', is_active=True)
        PlatformAuditEvent.objects.create(institute=self.school, action='school_admin.create',
                                          metadata={'role': 'teacher', 'username': user.username})
        return user

    def test_console_account_shown_completed_and_searchable(self):
        user = self.console_account()
        page = self.client.get(self.url)
        self.assertContains(page, 'Compte créé par le Super Admin')
        self.assertContains(page, user.username)
        self.assertEqual(page.context['total'], 2)
        filtered = self.client.get(self.url, {'origine': 'plateforme'})
        self.assertEqual(filtered.context['total'], 1)
        self.assertNotContains(filtered, self.teacher.name)
        self.assertEqual(self.school.teachers.count(), 1)
        self.assertContains(self.client.get(self.url, {'compte':user.pk}), user.email)
        post = dict(self.data, action='create_profile', account=user.pk, email=user.email)
        self.assertRedirects(self.client.post(self.url, post), self.url)
        user.refresh_from_db()
        self.assertEqual(user.employee_or_student_id, 'ENS-1')
        self.assertEqual(self.client.post(self.url, post).status_code, 404)
        page = self.client.get(self.url, {'q': user.username, 'origine': 'plateforme'})
        self.assertEqual(page.context['total'], 1)
        self.assertNotContains(page, 'Comptes sans fiche')
        self.assertContains(page, 'Compte créé par le Super Admin')
        self.assertContains(page, self.data['name'])

    def test_console_account_isolation_and_permissions(self):
        user = self.console_account()
        post = dict(self.data, action='create_profile', account=user.pk)
        membership = user.school_memberships.get()
        membership.is_active = False
        membership.save()
        self.assertNotContains(self.client.get(self.url), user.username)
        self.assertEqual(self.client.post(self.url, post).status_code, 404)
        membership.is_active = True
        membership.save()
        UserModulePermission.objects.create(user=self.user, allowed_modules=['profs'], can_edit=True, can_create=True)
        response = self.client.get(self.url)
        self.assertContains(response, user.username)
        self.assertNotContains(response, 'Créer sa fiche')
        self.assertEqual(self.client.post(self.url, post).status_code, 403)
        self.assertEqual(self.school.teachers.count(), 1)

    def test_existing_account_matricule_is_preserved(self):
        user = self.console_account()
        user.employee_or_student_id = 'Emp-55'
        user.save()
        post = dict(self.data, action='create_profile', account=user.pk, employee_id='ATTEMPT')
        self.assertRedirects(self.client.post(self.url, post), self.url)
        self.assertTrue(self.school.teachers.filter(employee_id='Emp-55').exists())
        self.assertFalse(self.school.teachers.filter(employee_id='ATTEMPT').exists())

    def test_combined_filters_select_one_service(self):
        from django_school_management.academics.models import Department, Subject
        second = Department.objects.create(name='5ème C', code=503, short_name='5C', institute=self.school)
        other = Department.objects.create(name='5ème D', code=504, short_name='5D', institute=self.other)
        alt = Subject.objects.create(name='Dessin', subject_code=983, theory_marks=20, practical_marks=0)
        TeacherAssignment.objects.create(department=self.department, teacher=self.teacher, subject=self.subject)
        TeacherAssignment.objects.create(department=second, teacher=self.teacher, subject=alt)
        filters = {'classe': self.department.pk, 'matiere': self.subject.pk}
        page = self.client.get(self.url, filters)
        self.assertEqual(page.context['total'], 1)
        self.assertContains(page, f'&amp;subject={self.subject.pk}#registre')
        self.assertEqual(self.client.get(self.url, dict(filters, matiere=alt.pk)).context['total'], 0)
        self.assertEqual(self.client.get(self.url, dict(filters, classe=other.pk)).status_code, 404)
