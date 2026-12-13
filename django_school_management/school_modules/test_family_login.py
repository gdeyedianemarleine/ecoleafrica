from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import FamilyLink, SchoolAccessCode
from .tests import SchoolModulesFixtureMixin


class FamilyLoginTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        cache.clear()
        self.addCleanup(cache.clear)
        self.parent = self.other_user
        self.parent.institute = self.institute
        self.parent.requested_role = 'parent'
        self.parent.set_password('parent-fixture')
        self.parent.save()
        self.link = FamilyLink.objects.create(institute=self.institute, student=self.student, parent=self.parent)
        self.url = reverse('school_modules:parent_login')
        self.data = dict(code='QA001', matricule='mat001', password='parent-fixture')

    def test_login(self):
        self.assertContains(self.client.get(self.url), 'Matricule')
        response = self.client.post(self.url, self.data, follow=True)
        self.assertContains(response, self.admission_student.name)
        self.assertEqual(self.client.session['_auth_user_id'], str(self.parent.pk))

    def test_fail_closed(self):
        for change in [dict(matricule='autre'), dict(code='0000000'), dict(password='invalide')]:
            self.assertContains(self.client.post(self.url, dict(self.data, **change)), 'Connexion impossible')
        self.link.active = False
        self.link.save()
        self.assertContains(self.client.post(self.url, self.data), 'Connexion impossible')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_school_suspended(self):
        SchoolAccessCode.objects.update_or_create(institute=self.institute,
                                                  defaults=dict(access_code='0081', status='suspended'))
        for code in ['QA001', '0081']:
            self.assertContains(self.client.post(self.url, dict(self.data, code=code)), 'Connexion impossible')
