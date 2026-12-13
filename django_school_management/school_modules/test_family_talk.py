from .family_test_utils import force_parent
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.institute.models import InstituteProfile
from .models import FamilyLink, FamilyMeeting, FamilyMessage, UserMenuPermission, UserModulePermission, UserSchoolMembership
from .tests import SchoolModulesFixtureMixin
from .vie_models import AnnouncementReceipt, SchoolAnnouncement


class FamilyTalkTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.parent = self.other_user
        self.parent.requested_role = 'parent'
        self.parent.institute = self.institute
        self.parent.save()
        self.link = FamilyLink.objects.create(parent=self.parent, student=self.student, institute=self.institute)
        self.staff = reverse('school_modules:family_talk') + f'?link={self.link.pk}'
        self.portal = reverse('parents:home') + f'?enfant={self.student.pk}&onglet='
        self.client.force_login(self.user)
        self.future = timezone.localtime() + timedelta(days=3)

    def test_exchange_and_read_receipts(self):
        self.assertContains(self.client.get(self.staff), self.admission_student.name)
        sent = self.client.post(self.staff, {'action': 'create_message', 'body': '  Bonjour  '})
        self.assertEqual(sent.status_code, 302)
        item = FamilyMessage.objects.get()
        self.assertEqual(item.body, 'Bonjour')
        force_parent(self.client, self.parent)
        self.assertEqual(self.client.get(self.staff).status_code, 302)
        self.assertEqual(self.client.get(self.portal + 'notes').context['unread_count'], 1)
        path = self.portal + 'messages'
        page = self.client.get(path)
        self.assertContains(page, 'Bonjour')
        self.assertEqual(page.context['unread_count'], 1)
        self.client.post(path, {'action': 'mark_read', 'message_id': item.pk})
        item.refresh_from_db()
        self.assertIsNotNone(item.read_at)
        self.assertEqual(self.client.get(path).context['unread_count'], 0)
        self.client.post(path, {'action': 'send_message', 'body': '  '})
        self.client.post(path, {'action': 'send_message', 'body': 'Bien reçu'})
        self.assertEqual(FamilyMessage.objects.count(), 2)
        reply = FamilyMessage.objects.get(author=self.parent)
        self.assertEqual(self.client.post(path, {'action': 'mark_read', 'message_id': reply.pk}).status_code, 404)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(self.staff), 'Bien reçu')
        self.client.post(self.staff, {'action': 'mark_read', 'message_id': reply.pk})
        reply.refresh_from_db()
        self.assertIsNotNone(reply.read_at)

    def test_proposal_reply_change_and_cancellation(self):
        data = dict(action='create_meeting', title='Point de rentrée', location='Bureau 4',
                    starts_at=self.future.strftime('%Y-%m-%dT%H:%M'), details='Apporter le carnet')
        self.client.post(self.staff, dict(data, starts_at='2000-01-01T10:00'))
        self.assertFalse(FamilyMeeting.objects.exists())
        self.assertEqual(self.client.post(self.staff, data).status_code, 302)
        self.client.post(self.staff, data)
        meeting = FamilyMeeting.objects.get()
        force_parent(self.client, self.parent)
        path = self.portal + 'reunions'
        page = self.client.get(path)
        self.assertContains(page, meeting.title)
        self.assertEqual(page.context['next_meeting'], meeting)
        answer = dict(action='reply_meeting', meeting_id=meeting.pk, answer='yes')
        self.client.post(path, answer)
        meeting.refresh_from_db()
        self.assertEqual(meeting.status, 'yes')
        self.client.post(path, dict(answer, answer='no'))
        self.assertIsNone(self.client.get(path).context['next_meeting'])
        self.client.force_login(self.user)
        self.client.post(self.staff, dict(action='cancel_meeting', meeting_id=meeting.pk))
        force_parent(self.client, self.parent)
        self.client.post(path, answer)
        meeting.refresh_from_db()
        self.assertEqual(meeting.status, 'cancelled')

    def test_second_parent_isolation_and_inactive_link(self):
        other = get_user_model().objects.create_user(
            username='otherparent', requested_role='parent', approval_status='a', institute=self.institute,
            email='otherparent@example.org',
        )
        link = FamilyLink.objects.create(parent=other, student=self.student, institute=self.institute)
        item = FamilyMessage.objects.create(link=link, author=self.user, body='Confidentiel')
        meeting = FamilyMeeting.objects.create(
            link=link, organizer=self.user, title='Confidentiel', location='A', starts_at=self.future,
        )
        force_parent(self.client, self.parent)
        self.assertNotContains(self.client.get(self.portal + 'messages'), 'Confidentiel')
        self.assertEqual(self.client.post(self.portal + 'messages', {
            'action': 'mark_read', 'message_id': item.pk,
        }).status_code, 404)
        self.assertEqual(self.client.post(self.portal + 'reunions', {
            'action': 'reply_meeting', 'meeting_id': meeting.pk, 'answer': 'yes',
        }).status_code, 404)
        self.link.active = False
        self.link.save()
        self.assertEqual(self.client.get(self.portal + 'messages').status_code, 404)

    def test_revoked_parent_or_staff_access(self):
        self.parent.approval_status = 'p'
        self.parent.save()
        self.assertEqual(self.client.post(self.staff, dict(action='create_message', body='Bonjour')).status_code, 404)
        self.parent.approval_status = 'a'
        self.parent.save()
        UserSchoolMembership.objects.create(user=self.parent, institute=self.institute, role='teacher')
        self.assertEqual(self.client.post(self.staff, dict(action='create_message', body='Bonjour')).status_code, 404)
        self.assertFalse(FamilyMessage.objects.exists())
        UserMenuPermission.objects.create(
            user=self.user, institute=self.institute, menu_item='communication', granted=False
        )
        self.assertEqual(self.client.get(self.staff).status_code, 403)

    def test_information_does_not_confirm_student_receipt(self):
        other = InstituteProfile.objects.create(name='Autre', school_code='TEST2', active=True)
        for school, title in [(self.institute, 'Rentrée'), (other, 'Hors école')]:
            item = SchoolAnnouncement.objects.create(institute=school, title=title, body='Détails')
            AnnouncementReceipt.objects.create(announcement=item, student=self.student)
        force_parent(self.client, self.parent)
        page = self.client.get(self.portal + 'informations')
        self.assertContains(page, 'Rentrée')
        self.assertNotContains(page, 'Hors école')
        self.assertFalse(AnnouncementReceipt.objects.filter(read_at__isnull=False).exists())

    def test_read_only_management(self):
        UserModulePermission.objects.create(
            user=self.user, allowed_modules=['communication'], can_create=False, can_edit=False,
        )
        page = self.client.get(self.staff)
        self.assertNotContains(page, 'Envoyer le message')
        self.assertNotContains(page, 'Proposer un rendez-vous')
        self.assertEqual(self.client.post(self.staff, dict(action='create_message', body='Bonjour')).status_code, 403)
