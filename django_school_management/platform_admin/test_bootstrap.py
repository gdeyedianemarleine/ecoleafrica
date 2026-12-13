import base64
import os
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings

from django_school_management.accounts.backends import SuperAdminBackend
from django_school_management.institute.models import InstituteProfile
from .models import PlatformAuditEvent


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.PBKDF2PasswordHasher'])
class BootstrapTests(TestCase):
    def initialize(self, password='local-test!A73-1x9Eg', **kwargs):
        encoded = make_password(password, hasher='pbkdf2_sha256')
        data = {'ECOLE_INITIAL_ADMIN_EMAIL': 'direction@example.test',
                'ECOLE_INITIAL_ADMIN_HASH': base64.b64encode(encoded.encode()).decode()}
        data.update(kwargs)
        stream = StringIO()
        with patch.dict(os.environ, data):
            call_command('initialiser_plateforme', stdout=stream)
        for value in (*data.values(), password):
            self.assertNotIn(value, stream.getvalue())

    def test_once(self):
        self.initialize()
        self.initialize(password='other-local-pass-19')
        admin = get_user_model().objects.get(is_superuser=True)
        self.assertIsNone(admin.institute_id)
        self.assertEqual(SuperAdminBackend().authenticate(
            None, email=admin.email, password='local-test!A73-1x9Eg'), admin)
        self.assertFalse(InstituteProfile.objects.exists())
        self.assertEqual(PlatformAuditEvent.objects.filter(action='platform.bootstrap').count(), 1)

    def test_existing_user_never_promoted(self):
        get_user_model().objects.create_user('teacher', email='direction@example.test')
        with self.assertRaises(CommandError):
            self.initialize()
        self.assertFalse(get_user_model().objects.filter(is_superuser=True).exists())

    def test_bad_hash(self):
        with self.assertRaises(CommandError):
            self.initialize(ECOLE_INITIAL_ADMIN_HASH='invalid')
        self.assertFalse(get_user_model().objects.exists())

    def test_rollback(self):
        with patch('django_school_management.platform_admin.management.commands.initialiser_plateforme.log_platform_audit',
                   side_effect=CommandError('failed')), self.assertRaises(CommandError):
            self.initialize()
        self.assertFalse(get_user_model().objects.exists())
        self.assertFalse(PlatformAuditEvent.objects.filter(action='platform.bootstrap').exists())

    def test_preview_and_other_branches_skip_setup(self):
        from vercel_build import initialize_production
        for env, branch in [('preview', 'main'), ('production', 'other')]:
            with patch.dict(os.environ, VERCEL_ENV=env, VERCEL_GIT_COMMIT_REF=branch,
                            ECOLE_INITIAL_ADMIN_EMAIL='test@example.test', ECOLE_INITIAL_ADMIN_HASH='invalid'):
                initialize_production()
        self.assertFalse(get_user_model().objects.exists())
