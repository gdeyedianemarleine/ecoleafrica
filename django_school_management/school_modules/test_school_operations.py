import io
import tempfile
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import load_workbook
from PIL import Image

from django_school_management.institute.models import InstituteProfile
from .models import StudentTransferRequest, SMSMessage
from .services import csv_value, export_tabular_response
from .tests import SchoolModulesFixtureMixin


class SchoolOperationsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.other = InstituteProfile.objects.create(name='École Test B', school_code='B991', active=True)
        self.other_user.institute = self.other
        self.other_user.requested_role = 'admin'
        self.other_user.save()

    def test_only_recipient_may_decide_once(self):
        path = reverse('school_modules:transferts_eleves')
        body = {'action': 'create_transfer', 'student_id': self.student.pk,
                'from_institute': self.institute.pk, 'to_institute': self.other.pk}
        for _ in range(2):
            self.assertEqual(self.client.post(path, body).status_code, 302)
        transfer = StudentTransferRequest.objects.get()
        accept = {'action': 'approve', 'transfer_id': transfer.pk, 'niveau_label': '6ème', 'classe_indice': 'A',
                  'statut_affecte': 'Non Affecté'}
        self.assertEqual(self.client.post(path, accept).status_code, 404)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.post(path, accept).status_code, 302)
        self.assertEqual(self.client.post(path, dict(accept, action='reject')).status_code, 404)
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, 'approved')
        self.assertEqual(transfer.processed_by, self.other_user)

    def test_other_school_does_not_receive_student_data(self):
        self.client.force_login(self.other_user)
        for name in ('sms_hub', 'photos_hub', 'actualisation_eleves', 'transferts_eleves'):
            response = self.client.get(reverse('school_modules:' + name))
            self.assertNotContains(response, self.admission_student.name)
            self.assertIn('no-store', response['Cache-Control'])
        post = self.client.post(reverse('school_modules:sms_hub'), {
            'action': 'send_sms', 'student': self.student.pk, 'body': 'Test', 'recipient_phone': '0100000000',
        })
        self.assertEqual(post.status_code, 404)
        self.assertFalse(SMSMessage.objects.exists())
        self.assertEqual(self.client.post(reverse('school_modules:photos_hub'), {
            'action': 'delete_photo', 'student_id': self.student.pk,
        }).status_code, 404)

    def test_photo_normalization(self):
        path = reverse('school_modules:photos_hub')
        body = {'action': 'upload_photo', 'student_id': self.student.pk}
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            self.client.post(path, dict(body, photo=SimpleUploadedFile('portrait.jpg', b'invalid')))
            self.admission_student.refresh_from_db()
            self.assertFalse(self.admission_student.photo)
            data = io.BytesIO()
            Image.new('RGB', (1400, 900)).save(data, 'PNG')
            self.client.post(path, dict(body, photo=SimpleUploadedFile('portrait.png', data.getvalue())))
            self.admission_student.refresh_from_db()
            with Image.open(self.admission_student.photo) as image:
                self.assertEqual(image.format, 'JPEG')
                self.assertEqual(image.width, 1200)

    def test_export_text(self):
        response = export_tabular_response('test.xlsx', ['Nom'], [['=1+1']])
        sheet = load_workbook(io.BytesIO(response.content)).active
        self.assertEqual(sheet['A2'].data_type, 's')
        self.assertEqual(csv_value(' =1+1'), "' =1+1")
        self.assertEqual(csv_value(-10), -10)

    def test_health_does_not_publish_internal_errors(self):
        with patch('django_school_management.utils.views.cache.get', side_effect=RuntimeError('private detail')):
            response = self.client.get('/health/')
        self.assertNotContains(response, 'private detail', status_code=503)
        self.assertEqual(response.json()['checks']['cache'], 'unavailable')

    def test_matrix_permissions_are_logged_and_protected(self):
        from .models import PermissionAuditLog, UserMenuPermission
        self.other_user.institute = self.institute
        self.other_user.requested_role = 'teacher'
        self.other_user.save()
        path = reverse('school_modules:permission_matrix')
        self.assertContains(self.client.get(path, {'q': 'prof_qa'}), 'prof_qa')
        change = {'action': 'toggle_permission', 'user_id': self.user.pk, 'menu_item': 'notes', 'granted': 'false'}
        self.assertEqual(self.client.post(path, change).status_code, 403)
        self.assertFalse(UserMenuPermission.objects.exists())
        self.assertEqual(self.client.post(path, dict(change, user_id=self.other_user.pk)).status_code, 302)
        self.assertEqual(PermissionAuditLog.objects.get(institute=self.institute).target_user, self.other_user)
        self.assertContains(self.client.get(path), 'refusé le menu')
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(reverse('school_modules:notes_hub')).status_code, 403)
