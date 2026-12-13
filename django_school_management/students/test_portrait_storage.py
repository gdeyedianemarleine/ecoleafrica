from io import BytesIO

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from PIL import Image

from django_school_management.school_modules.tests import SchoolModulesFixtureMixin
from .models import PrivatePortrait
from .portrait_storage import SchoolStorage


@override_settings(DEFAULT_FILE_STORAGE='django_school_management.students.portrait_storage.SchoolStorage')
class PortraitTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        raw = BytesIO()
        Image.new('RGB', (30, 40)).save(raw, 'PNG')
        self.admission_student.photo.save('original.png', ContentFile(raw.getvalue()))
        self.photo = self.admission_student.photo

    def test_persists_as_private_jpeg_and_requires_assigned_school(self):
        self.assertTrue(self.photo.name.startswith(SchoolStorage.private))
        self.assertNotIn('original', self.photo.url)
        self.assertEqual(PrivatePortrait.objects.count(), 1)
        self.assertTrue(SchoolStorage().exists(self.photo.name))
        self.assertEqual(self.client.get(self.photo.url).status_code, 302)
        self.client.force_login(self.user)
        response = self.client.get(self.photo.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(response.content, self.photo.read())
        self.assertEqual(len(response.content), self.photo.size)
        self.assertEqual(Image.open(BytesIO(response.content)).format, 'JPEG')
        self.client.force_login(self.other_user)
        self.assertNotEqual(self.client.get(self.photo.url).status_code, 200)

    def test_deleting_portrait_revokes_access(self):
        self.client.force_login(self.user)
        url = self.photo.url
        self.photo.delete()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertFalse(PrivatePortrait.objects.exists())
