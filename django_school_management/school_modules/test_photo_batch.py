from io import BytesIO
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from django_school_management.institute.models import InstituteProfile

from .models import UserMenuPermission
from .tests import SchoolModulesFixtureMixin


def photo(name='MAT001.png', color='blue'):
    stream = BytesIO()
    Image.new('RGB', (24, 40), color).save(stream, 'PNG' if name.endswith('.png') else 'JPEG')
    return SimpleUploadedFile(name, stream.getvalue())


def archive(name='classe/mat001.jpeg'):
    stream = BytesIO()
    with ZipFile(stream, 'w') as batch:
        batch.writestr(name, photo(name).read())
    return SimpleUploadedFile('lot.zip', stream.getvalue())


@override_settings(DEFAULT_FILE_STORAGE='django.core.files.storage.InMemoryStorage')
class PhotoBatchTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.path = reverse('school_modules:photo_batch')

    def preview(self, *files):
        return self.client.post(self.path, {'action': 'preview', 'photos': list(files)})

    def apply(self, preview, upload, field='selected'):
        return self.client.post(self.path, {
            'action': 'apply', 'photos': upload, 'token': preview.context['token'], field: self.student.pk,
        })

    def test_multiple_files_and_explicit_replacement(self):
        preview = self.preview(photo(), photo('UNKNOWN.jpg'), SimpleUploadedFile('BROKEN.png', b'wrong'))
        self.assertContains(preview, 'Aucun dossier unique')
        self.assertContains(preview, 'JPEG ou PNG')
        self.assertContains(preview, 'data:image/jpeg;base64,')
        self.admission_student.refresh_from_db()
        self.assertFalse(self.admission_student.photo)
        self.assertEqual(self.apply(preview, photo()).status_code, 302)
        self.admission_student.refresh_from_db()
        previous = self.admission_student.photo.name
        with self.admission_student.photo.open('rb') as result:
            self.assertEqual(Image.open(result).format, 'JPEG')
        preview = self.preview(archive())
        self.assertContains(preview, 'Remplacer la photo existante')
        self.assertNotContains(preview, 'name="selected"')
        self.assertContains(self.apply(preview, archive()), 'Aperçu expiré')
        self.admission_student.refresh_from_db()
        self.assertEqual(self.admission_student.photo.name, previous)
        self.assertEqual(self.apply(preview, archive(), 'replace').status_code, 302)
        self.admission_student.refresh_from_db()
        self.assertNotEqual(self.admission_student.photo.name, previous)
        self.assertContains(self.apply(preview, archive(), 'replace'), 'Aperçu expiré')

    def test_bad_archive_duplicate_and_changed_photo(self):
        self.assertContains(self.preview(archive('../MAT001.jpg')), 'non autorisée')
        self.assertContains(self.preview(SimpleUploadedFile('lot.zip', b'invalid')), 'illisible')
        preview = self.preview(photo(), photo('mat001.jpg'))
        self.assertEqual(preview.context['count'], 0)
        self.assertContains(preview, 'Plusieurs photos')
        self.assertContains(self.apply(self.preview(photo()), photo(color='red')), 'Aperçu expiré')
        self.admission_student.refresh_from_db()
        self.assertFalse(self.admission_student.photo)

    def test_cumulative_upload_limit(self):
        uploads = [SimpleUploadedFile(f'{i}.jpg', b'x' * 2200000) for i in range(2)]
        self.assertContains(self.preview(*uploads), 'dépasse 4 Mo')

    def test_scope_and_revocation(self):
        preview = self.preview(photo())
        other = InstituteProfile.objects.create(name='Other', active=True, school_code='TEST02')
        self.department.institute = other
        self.department.save()
        self.assertContains(self.preview(photo()), 'Aucun dossier unique')
        self.assertContains(self.apply(preview, photo()), 'Aperçu expiré')
        UserMenuPermission.objects.create(institute=self.institute, user=self.user, menu_item='photos', granted=False)
        self.assertEqual(self.apply(preview, photo()).status_code, 403)
        self.other_user.institute = self.institute
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(self.path).status_code, 403)
