from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Batch, Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import UserMenuPermission
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin


class SchoolCatalogueRedirectTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)

    def test_catalogue_links_open_scoped_views(self):
        for route, target in [
            ('departments', 'classes'), ('create_department', 'classes'),
            ('subject_list', 'matieres'), ('create_subject', 'matieres'), ('import_subject_csv', 'matieres'),
            ('setup_hub', 'configuration'), ('academic_sessions', 'configuration'), ('all_semester', 'configuration'),
        ]:
            with self.subTest(route=route):
                self.assertRedirects(self.client.get(reverse('academics:' + route)), reverse('school_modules:' + target),
                                     fetch_redirect_response=False)

    def test_old_links_do_not_change_shared_data(self):
        other = InstituteProfile.objects.create(name='École voisine')
        dept = Department.objects.create(name='6ème Z', short_name='6Z', institute=other, code=777)
        for route, pk in [
            ('delete_dept', dept.pk), ('update_department', dept.pk), ('delete_subject', self.subject.pk),
            ('delete_academic_session', self.session.pk), ('set_academic_session_current', self.session.pk),
            ('delete_semester', self.semester.pk), ('delete_batch', self.batch.pk),
        ]:
            with self.subTest(route=route):
                path = reverse('academics:' + route, args=[pk])
                self.assertEqual(self.client.get(path).status_code, 302)
                self.assertEqual(self.client.post(path, {'name':'autre'}).status_code, 405)
        dept.refresh_from_db()
        self.assertEqual(dept.name, '6ème Z')
        for item in [self.subject, self.semester, self.session, self.batch]:
            item.refresh_from_db()
        self.institute.refresh_from_db()
        self.assertIsNone(self.institute.current_session_id)

    def test_legacy_form_cannot_create_a_subject_or_a_class(self):
        before = (Subject.objects.count(), Department.objects.count())
        for route in ('departments', 'create_department', 'create_subject', 'import_subject_csv'):
            response = self.client.post(reverse('academics:' + route), {'name':'Autre'})
            self.assertEqual(response.status_code, 405)
        self.assertEqual((Subject.objects.count(), Department.objects.count()), before)

    def test_denied_menu_and_teacher_scope(self):
        path = reverse('academics:subject_list')
        UserMenuPermission.objects.create(institute=self.institute, user=self.user, menu_item='profs', granted=False)
        self.assertEqual(self.client.get(path).status_code, 403)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertRedirects(self.client.get(path), reverse('school_modules:teacher_dashboard_ecolemedia'))
        self.assertEqual(self.client.get(reverse('academics:create_subject')).status_code, 403)

    def test_promotions_are_local_and_cannot_move_students(self):
        other = InstituteProfile.objects.create(name='Autre école')
        dept = Department.objects.create(name='6ème Z', short_name='6Z', institute=other, code=777)
        foreign = Batch.objects.create(department=dept, year=self.session, number=3)
        self.assertNotContains(self.client.get(reverse('academics:batch_list')), dept.name)
        self.assertEqual(self.client.get(reverse('academics:update_batch', args=[foreign.pk])).status_code, 404)
        create = reverse('academics:create_batch')
        data = dict(department=dept.pk, number=4, year=self.session.pk, ecole=self.institute.pk)
        # Une promotion s'ouvre à l'inscription : l'ancien formulaire n'en crée plus.
        before = Batch.objects.count()
        for pk in (dept.pk, self.department.pk):
            self.assertRedirects(self.client.post(create, dict(data, department=pk)),
                                 reverse('school_modules:inscription_complete'))
        self.assertEqual(Batch.objects.count(), before)
        path = reverse('academics:update_batch', args=[self.batch.pk])
        self.assertRedirects(self.client.post(path, dict(data, number=5)), reverse('academics:batch_list'))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.number, 5)
        self.assertEqual(self.batch.department, self.department)
