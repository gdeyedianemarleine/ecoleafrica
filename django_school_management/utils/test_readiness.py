from unittest.mock import patch

from django.test import SimpleTestCase

from .readiness import MissingTables, PrivateSchemaUnavailable


class ReadinessTests(SimpleTestCase):
    def test_public_response_does_not_reveal_connection_details(self):
        cases = [
            (PrivateSchemaUnavailable('private'), 'schema_unavailable'),
            (MissingTables('private'), 'migration_required'),
            (RuntimeError('password authentication failed for user private'), 'configuration_error'),
            (RuntimeError('connection refused private'), 'unreachable'),
            (RuntimeError('private'), 'unavailable'),
        ]
        for error, state in cases:
            with self.subTest(state=state), patch('django_school_management.utils.views.verify_database', side_effect=error):
                response = self.client.get('/health/')
                self.assertNotContains(response, 'private', status_code=503)
                self.assertEqual(response.json()['checks']['database'], state)
