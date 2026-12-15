from types import SimpleNamespace
from unittest.mock import Mock
from django.test import SimpleTestCase
from django.core.exceptions import PermissionDenied,ValidationError
from .services import authorize,reason_check,seal,unseal

class SecurityTests(SimpleTestCase):
    def space(self):
        return SimpleNamespace(school=SimpleNamespace(pk=1,active=True),session=SimpleNamespace(pk=2),
            user=Mock(pk=3),can_plan=True,management=True,role='admin',can_edit=True,
            can_create_schedule=True,permissions=None)
    def test_denied(self):
        s=self.space();s.user.has_perm.return_value=False
        with self.assertRaises(PermissionDenied):authorize(s,'release')
    def test_teacher(self):
        s=self.space();s.management=False;s.role='teacher'
        with self.assertRaises(PermissionDenied):authorize(s)
    def test_reason(self):
        with self.assertRaises(ValidationError):reason_check('  ')
    def test_wrong_school(self):
        s=self.space();token=seal(s,'release',[])
        s.school.pk=8
        with self.assertRaises(PermissionDenied):unseal(s,'release',token)
    def test_wrong_action(self):
        s=self.space();token=seal(s,'release',[])
        with self.assertRaises(PermissionDenied):unseal(s,'assign',token)
    def test_tamper(self):
        s=self.space();token=seal(s,'release',[])+'x'
        with self.assertRaises(ValidationError):unseal(s,'release',token)
