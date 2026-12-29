from io import BytesIO
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import UserModulePermission, UserSchoolMembership
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin
from .models import Enrollment


def url(name, *args):
    return reverse('students:enrollment_' + name, args=args)


class EnrollmentScopeTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.school = InstituteProfile.objects.create(name='Autre école', active=True)
        outside = Department.objects.create(name='Autre classe', code=999, short_name='6H', institute=self.school)
        self.local = Enrollment.objects.create(institute=self.institute, department=self.department,
            academic_session=self.session, full_name='Dossier école', matricule='LOCAL', level='6eme',
            created_by=self.other_user)
        self.remote = Enrollment.objects.create(institute=self.school, department=outside,
            academic_session=self.session, full_name='Autre dossier', matricule='HORS', level='6eme',
            created_by=self.user)

    def test_switch_and_scope(self):
        page = self.client.get(url('list'))
        self.assertEqual(page.context['stats']['total'], 1)
        self.assertEqual(list(page.context['enrollments']), [self.local])
        for route in ['detail', 'export', 'pdf', 'qr', 'admin_review']:
            self.assertEqual(self.client.get(url(route, self.remote.pk)).status_code, 404)
        for route in ['delete', 'calculate_fees', 'generate_matricule', 'add_guardian', 'upload_document']:
            self.assertEqual(self.client.post(url(route, self.remote.pk)).status_code, 404)
        self.assertEqual(self.client.post(url('step', self.remote.pk, 'review')).status_code, 404)
        UserSchoolMembership.objects.create(user=self.user, institute=self.school, role='admin')
        session = self.client.session
        session['selected_school_id'] = self.school.pk
        session.save()
        self.assertEqual(list(self.client.get(url('list')).context['enrollments']), [self.remote])
        self.assertEqual(self.client.get(url('detail', self.local.pk)).status_code, 404)
        data = self.client.get(url('export_list'))
        rows = list(load_workbook(BytesIO(data.content)).active.values)
        self.assertEqual([row[0] for row in rows[1:]], ['HORS'])

    def test_wizard(self):
        self.assertEqual(self.client.post(url('create'), follow=True).status_code, 200)
        self.assertEqual(Enrollment.objects.filter(institute=self.institute).count(), 2)
        for step, payload in [
            ('identity', dict(full_name='Dossier école', matricule='LOCAL', assigned_status='Y',
                              is_scholarship='none', orphan_status='none')),
            ('guardians', {}), ('documents', {}),
            ('academic', dict(niveau_label='6ème', classe_indice='A')),
            ('financial', {}), ('review', {'status': 'approved'}),
        ]:
            path = url('step', self.local.pk, step)
            self.assertEqual(self.client.get(path).status_code, 200)
            self.assertEqual(self.client.post(path, payload).status_code, 302, step)
        self.local.refresh_from_db()
        self.assertEqual(self.local.status, 'submitted')
        self.assertEqual(self.client.post(url('step', self.local.pk, 'identity')).status_code, 404)
        with patch('django_school_management.students.enrollment_views._create_student_from_enrollment',
                   side_effect=ValidationError('Invalide')):
            self.client.post(url('admin_review', self.local.pk), {'action': 'approve'})
        self.local.refresh_from_db()
        self.assertEqual(self.local.status, 'submitted')
        for name in ['detail', 'export', 'pdf', 'qr', 'admin_review']:
            self.assertEqual(self.client.get(url(name, self.local.pk)).status_code, 200)

        self.client.post(url('admin_review', self.local.pk), {'action': 'approve'})
        self.local.refresh_from_db()
        self.assertEqual(self.local.status, 'approved')
        self.assertEqual(self.local.student.registration_number, 'LOCAL')
        self.assertEqual(self.client.post(url('admin_review', self.local.pk), {'action': 'approve'}).status_code, 404)

    def test_restricted_access(self):
        UserModulePermission.objects.create(user=self.user, allowed_modules=['inscription'],
            can_edit=False, can_export=False, can_create=False, can_delete=False, can_print=False)
        for route in ['export', 'pdf', 'qr', 'admin_review']:
            self.assertEqual(self.client.get(url(route, self.local.pk)).status_code, 403)
        self.assertEqual(self.client.get(url('create')).status_code, 403)
        self.assertEqual(self.client.post(url('delete', self.local.pk)).status_code, 403)
        self.assertEqual(self.client.post(url('step', self.local.pk, 'review')).status_code, 403)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(url('list')).status_code, 403)

    def test_level_and_primary_contact(self):
        path = url('step', self.local.pk, 'academic')
        invalid = self.client.post(path, {'niveau_label': '2nde C', 'classe_indice': '??'})
        self.assertContains(invalid, 'Choisissez un niveau et un indice')
        self.local.refresh_from_db()
        self.assertEqual(self.local.level, '6eme')
        for person in ('Parent A', 'Parent B'):
            response = self.client.post(url('add_guardian', self.local.pk), {
                'full_name': person, 'phone': '+225 07 12 34 56 78', 'relation': 'guardian', 'is_primary': 'on',
            })
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.local.guardians.get(is_primary=True).full_name, 'Parent B')
        self.assertContains(self.client.get(url('step', self.local.pk, 'review')), 'Parent B')

    def test_class_opens_at_academic_step(self):
        path = url('step', self.local.pk, 'academic')
        self.assertEqual(self.client.post(path, {'niveau_label': '4ème', 'classe_indice': 'C'}).status_code, 302)
        self.local.refresh_from_db()
        self.assertEqual((self.local.department.nom_classe, self.local.level, self.local.department.institute),
                         ('4ème C', '4eme', self.institute))
