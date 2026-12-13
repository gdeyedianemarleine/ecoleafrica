from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APITestCase

from django_school_management.accounts.views_school_auth import SESSION_SCHOOL_ID_KEY
from django_school_management.institute.models import InstituteProfile
from .models import DecoExamCandidate, DespsCrossCheckRun, ExamCenter, UserSchoolMembership
from .tests import SchoolModulesFixtureMixin


class ExamScopeTests(SchoolModulesFixtureMixin, APITestCase):
    api = '/api/v1/modules/'

    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.other = InstituteProfile.objects.create(
            name='Autre', school_code='0912', active=True, onboarding_completed=True
        )
        self.client.force_login(self.user)
        self.exam = reverse('school_modules:fiches_examens')
        self.check = reverse('school_modules:controle_desps')
        self.center = ExamCenter.objects.create(institute=self.other, name='CENTRE')
        self.candidate = DecoExamCandidate.objects.create(
            institute=self.other, matricule='AB12', full_name='EXTERNE', center=self.center
        )

    def test_selected_school_owns_report_even_when_author_has_another_home_school(self):
        hidden = DespsCrossCheckRun.objects.create(institute=self.institute, created_by=self.user)
        orphan = DespsCrossCheckRun.objects.create(created_by=self.user)
        UserSchoolMembership.objects.create(institute=self.other, user=self.user, role='admin')
        session = self.client.session
        session[SESSION_SCHOOL_ID_KEY] = self.other.pk
        session.save()
        upload = SimpleUploadedFile('liste.csv', b'matricule;nom\nABC;DEMO\n')
        self.assertEqual(self.client.post(self.check, {'external_file': upload}).status_code, 302)
        own = DespsCrossCheckRun.objects.get(institute=self.other)
        self.assertEqual(list(self.client.get(self.check).context['recent_runs']), [own])
        for report in (hidden, orphan):
            self.assertEqual(self.client.get(self.check, {'export_run': report.pk}).status_code, 404)
            self.assertEqual(self.client.get(self.api + f'desps-checks/{report.pk}/').status_code, 404)
        self.assertEqual(self.client.get(self.api + f'desps-checks/{own.pk}/').status_code, 200)

    def test_same_center_name_and_matricule_are_independent(self):
        self.client.post(self.exam, {'action': 'add_center', 'name': 'CENTRE'})
        local = ExamCenter.objects.get(institute=self.institute)
        self.client.post(self.exam, {
            'action': 'import_deco_file', 'center': local.pk,
            'deco_file': SimpleUploadedFile('test.csv', b'matricule;nom\nAB12;LOCAL\n'),
        })
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.full_name, 'EXTERNE')
        path = reverse('school_modules:print_examen_doc', args=['etiquettes', 'BEPC'])
        page = self.client.get(path)
        self.assertContains(page, 'LOCAL')
        self.assertNotContains(page, 'EXTERNE')
        self.assertEqual(self.client.get(path, {'center': self.center.pk}).status_code, 404)
        self.assertEqual(self.client.post(self.exam, {
            'action': 'delete_candidate', 'candidate_id': self.candidate.pk,
        }).status_code, 404)

    def test_api_scopes_relations_and_accepts_local_candidate_without_student(self):
        centers = self.api + 'exam-centers/'
        candidates = self.api + 'exam-candidates/'
        orphan = ExamCenter.objects.create(name='Sans école')
        for center in (self.center, orphan):
            self.assertEqual(self.client.get(centers + f'{center.pk}/').status_code, 404)
        result = self.client.post(centers, {'name': 'Local'}, format='json')
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.data['institute'], self.institute.pk)
        payload = {'matricule': 'AB12', 'full_name': 'LOCAL', 'center': result.data['id']}
        created = self.client.post(candidates, payload, format='json')
        self.assertEqual(created.status_code, 201)
        detail = candidates + str(created.data['id']) + '/'
        self.assertEqual(self.client.get(detail).status_code, 200)
        for update in ({'institute': self.other.pk}, {'center': self.center.pk}):
            self.assertEqual(self.client.patch(detail, update, format='json').status_code, 400)
        self.assertEqual(self.client.get(candidates + f'{self.candidate.pk}/').status_code, 404)
