"""Préinscription par les familles : page publique, abus, confidentialité, décisions et inscription."""
import io
import re
from datetime import timedelta
from unittest.mock import patch

from django.core import signing
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from django_school_management.academics.models import Department
from django_school_management.students.models import Student
from . import preinscription_famille_public as public
from .assistant import Assistant
from .preinscription_famille_models import FamilyRequest, FamilyRequestFile, FamilyRequestSettings
from .test_modules_ecole import SchoolCase, url
from .workspace import Workspace

TODAY = timezone.localdate()


def png():
    data = io.BytesIO()
    Image.new('RGB', (20, 20)).save(data, 'PNG')
    return data.getvalue()


class FamilyCase(SchoolCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.institute.current_session = self.session
        self.institute.save()
        self.page = self.open(self.institute)
        self.family = Client()

    def open(self, school, **data):
        return FamilyRequestSettings.objects.create(institute=school, **{
            'enabled': True, 'opens_on': TODAY, 'closes_on': TODAY + timedelta(days=5), 'year': 2025,
            'levels': ['6ème', '5ème'], 'allow_files': True, **data})

    def key(self, age=60):
        with patch('django.core.signing.time.time', return_value=timezone.now().timestamp() - age):
            return public.new_key()

    def data(self, **extra):
        return dict({
            'last_name': 'Yao', 'first_names': 'Aya  Grâce', 'birth_date': '2014-03-02', 'gender': 'F', 'level': '6ème',
            'guardian_name': 'Yao Paul', 'relation': 'PERE', 'phone': '+225 07 01 02 03 04', 'consent': 'on',
            'cle': self.key()}, **extra)

    def address(self, page=None):
        return reverse('preinscription:formulaire', args=[(page or self.page).token])

    def send(self, page=None, client=None, **extra):
        return (client or self.family).post(self.address(page), self.data(**extra))

    def track(self, number, phone='0701020304', client=None):
        return (client or self.family).post(reverse('preinscription:suivi'), {'number': number, 'phone': phone})


class PublicPageTests(FamilyCase):
    def test_request_creates_neither_pupil_nor_class(self):
        before = Student._base_manager.count(), Department.objects.count()
        self.assertContains(self.family.get(self.address()), 'ne remplace pas l’inscription officielle')
        reply = self.send()
        self.assertRedirects(reply, reverse('preinscription:recue'))
        item = FamilyRequest.objects.get()
        self.assertEqual((item.institute, item.name, item.phone, item.status),
                         (self.institute, 'YAO AYA GRÂCE', '0701020304', 'received'))
        self.assertIn('responsable légal', item.consent)
        self.assertContains(self.family.get(reverse('preinscription:recue')), item.number)
        self.assertNotContains(Client().get(reverse('preinscription:recue'), follow=True), item.number)
        self.assertEqual((Student._base_manager.count(), Department.objects.count()), before)

    def test_closed_disabled_or_unknown(self):
        self.page.closes_on = self.page.opens_on = TODAY - timedelta(days=1)
        self.page.save()
        self.assertContains(self.family.get(self.address()), 'Préinscriptions fermées')
        self.assertEqual(self.send().status_code, 403)
        self.page.enabled = False
        self.page.save()
        self.assertEqual(self.family.get(self.address()).status_code, 404)
        self.assertEqual(self.family.get(reverse('preinscription:formulaire', args=['inconnu'])).status_code, 404)
        self.page.enabled = True
        self.page.save()
        self.institute.active = False
        self.institute.save()
        self.assertEqual(self.family.get(self.address()).status_code, 404)
        self.assertFalse(FamilyRequest.objects.exists())

    def test_invalid_answers(self):
        for extra in ({'consent': ''}, {'level': 'Tle D'}, {'phone': '123'}, {'birth_date': '2099-01-01'},
                      {'last_name': '<script>'}, {'last_name': '123'}, {'guardian_name': 'http://x.test'}, {'cle': 'faux'},
                      {'site': 'http://spam.test'}, {'cle': self.key(0)}, {'cle': self.key(public.MAX_AGE + 60)},
                      {'first_names': 'a' * 60}):
            self.assertEqual(self.send(**extra).status_code, 400, extra)
        self.assertFalse(FamilyRequest.objects.exists())

    def test_expired_key_is_renewed(self):
        page = self.send(cle=self.key(public.MAX_AGE + 60))
        fresh = re.search(r'name="cle" value="([^"]+)"', page.content.decode())[1]
        signing.loads(fresh, salt=public.SALT, max_age=60)

    def test_double_click_and_duplicate(self):
        key = self.key()
        self.send(cle=key)
        self.assertEqual(self.send(cle=key).status_code, 302)
        self.assertContains(self.send(), 'existe déjà', status_code=400)
        self.assertContains(self.send(cle=key, last_name='Autre'), 'déjà servi', status_code=400)
        self.assertEqual(FamilyRequest.objects.count(), 1)
        self.assertEqual(self.send(page=self.open(self.other)).status_code, 302)  # une autre école reste possible

    def test_flood_is_stopped(self):
        with patch.object(public, 'SENT_BY_PHONE', 2):
            replies = [self.send(first_names=f'Enfant {n}').status_code for n in 'ABC']
        self.assertEqual(replies, [302, 302, 400])
        with patch.object(public, 'SENT_BY_IP', 3):
            self.assertContains(self.send(phone='0500000000'), 'Trop de demandes', status_code=400)
        with patch.object(public, 'SENT_BY_SCHOOL', 2):
            self.assertContains(self.send(phone='0500000000'), 'trop de demandes', status_code=400)
        self.assertEqual(FamilyRequest.objects.count(), 2)

    def test_csrf_required(self):
        self.assertEqual(self.send(client=Client(enforce_csrf_checks=True)).status_code, 403)


class FileTests(FamilyCase):
    def test_encrypted_and_private(self):
        content = png()
        self.assertEqual(self.send(acte=SimpleUploadedFile('acte.html', content, 'text/html')).status_code, 302)
        piece = FamilyRequestFile.objects.get()
        self.assertEqual(piece.content_type, 'image/png')
        self.assertNotIn(content[:8], bytes(piece.content))
        reply = self.client.get(url('demande_piece', piece.pk))
        self.assertEqual(reply.content, content)
        self.assertTrue(reply['Content-Disposition'].startswith('attachment'))
        self.assertEqual(self.family.get(url('demande_piece', piece.pk)).status_code, 302)
        for user in (self.agent('voisin', 'admin', self.other), self.agent('prof', 'teacher')):
            self.client.force_login(user)
            self.assertIn(self.client.get(url('demande_piece', piece.pk)).status_code, (403, 404))

    def test_dangerous_files_refused_without_saving(self):
        for name, body in (('a.png', b'\x89PNG\r\n\x1a\n<script>'), ('a.pdf', b'MZ...'), ('a.pdf', b'%PDF-1.4 sans fin'),
                           ('a.jpg', b'<svg onload=alert(1)>'), ('a.png', png() + b'0' * public.FILE_LIMIT)):
            self.assertEqual(self.send(acte=SimpleUploadedFile(name, body)).status_code, 400, name)
        self.assertFalse(FamilyRequest.objects.exists())

    def test_ignored_when_school_refuses_files(self):
        FamilyRequestSettings.objects.update(allow_files=False)
        self.send(acte=SimpleUploadedFile('a.png', png()))
        self.assertFalse(FamilyRequestFile.objects.exists())


class TrackingTests(FamilyCase):
    def setUp(self):
        super().setUp()
        self.send()
        self.item = FamilyRequest.objects.get()

    def test_state_without_personal_data(self):
        page = self.track(self.item.number.lower().replace('-', ' '))
        self.assertContains(page, 'en attente d’examen')
        for secret in ('YAO', 'AYA', '0701020304', '02/03/2014', 'PAUL'):
            self.assertNotContains(page, secret)
        self.assertIn('noindex', page['X-Robots-Tag'])

    def test_wrong_number_and_wrong_phone_look_the_same(self):
        wrong = [self.track(self.item.number, '0799999999'), self.track('PF-AAAAA-AAAAA'), self.track(self.item.number, 'x')]
        for page in wrong:
            self.assertContains(page, 'Aucune demande ne correspond')
        with patch.object(public, 'TRACK_ATTEMPTS', 3):
            self.assertContains(self.track(self.item.number), 'Trop de tentatives')

    def test_complement(self):
        self.client.post(url('demande_famille', self.item.pk), {'action': 'complement', 'message': ''})
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, 'received')
        self.client.post(url('demande_famille', self.item.pk), {'action': 'complement', 'message': 'Bulletin manquant'})
        page = self.track(self.item.number)
        self.assertContains(page, 'Bulletin manquant')
        access = page.context['acces']
        send = lambda **data: self.family.post(reverse('preinscription:suivi'), data)  # noqa: E731
        self.assertContains(send(acces='faux', reply='x'), 'trop longtemps')
        page = send(acces=access, reply='Le voici', bulletin=SimpleUploadedFile('b.png', png()))
        self.assertContains(page, 'transmise')
        self.item.refresh_from_db()
        self.assertEqual((self.item.status, self.item.family_reply, self.item.files.count()), ('received', 'Le voici', 1))
        send(acces=access, reply='Encore')  # la demande n'attend plus de réponse
        self.item.refresh_from_db()
        self.assertEqual(self.item.family_reply, 'Le voici')


class SchoolSideTests(FamilyCase):
    def setUp(self):
        super().setUp()
        self.send(level='5ème')
        self.item = FamilyRequest.objects.get()
        self.link = url('demande_famille', self.item.pk)

    def decide(self, action, **data):
        reply = self.client.post(self.link, dict(data, action=action), follow=True)
        self.item.refresh_from_db()
        return reply

    def test_isolation_and_rights(self):
        self.assertContains(self.client.get(url('demandes_familles')), 'YAO')
        self.assertContains(self.client.get(self.link), 'Yao'.upper())
        self.assertContains(self.client.get(reverse('students:all_applicants')), 'Demandes des familles (1)')
        self.client.force_login(self.agent('voisin', 'admin', self.other))
        self.assertNotContains(self.client.get(url('demandes_familles')), 'YAO')
        self.assertEqual(self.client.get(self.link).status_code, 404)
        self.assertEqual(self.client.post(self.link, {'action': 'accepter'}).status_code, 404)
        self.client.force_login(self.agent('compta', 'accountant'))
        self.assertEqual(self.client.get(url('demandes_familles')).status_code, 403)
        secretary = self.agent('sec', 'secretaire')
        self.client.force_login(secretary)
        self.assertEqual(self.client.get(self.link).status_code, 200)
        self.assertEqual(self.client.get(url('preinscription_reglages')).status_code, 403)

    def test_settings(self):
        data = dict(enabled='on', opens_on=TODAY, closes_on=TODAY - timedelta(days=1), year=2025, levels=['6ème'])
        token = self.page.token
        self.assertContains(self.client.post(url('preinscription_reglages'), data), 'doit suivre')
        self.assertContains(self.client.post(url('preinscription_reglages'), dict(data, closes_on=TODAY, levels=[])), 'au moins un niveau')
        self.client.post(url('preinscription_reglages'), dict(data, closes_on=TODAY))
        self.page.refresh_from_db()
        self.assertEqual((self.page.closes_on, self.page.token), (TODAY, token))
        page = self.client.get(url('preinscription_reglages'))
        self.assertContains(page, 'http://testserver' + self.address())
        self.assertContains(page, 'data:image/png;base64')

    def form(self, **extra):
        return dict({'nom': 'YAO', 'prenoms': 'AYA GRÂCE', 'date_naissance': '2014-03-02', 'idsexe': 'F', 'telephonewh': '0701020304',
                     'niveau_label': '5ème', 'classe_indice': 'A', 'preinscription': self.item.pk}, **extra)

    def test_only_enrolment_creates_the_class(self):
        self.client.post(url('inscription_complete'), self.form())  # pas encore acceptée
        self.assertFalse(Student.objects.filter(admission_student__name__startswith='YAO').exists())
        self.decide('accepter')
        self.assertFalse(Department.objects.filter(name__startswith='5ème').exists())
        page = self.client.get(url('inscription_complete'), {'preinscription': self.item.pk})
        self.assertContains(page, 'demande-famille')
        reply = self.client.post(url('inscription_complete'), self.form(telephonewh=''))
        self.assertIn(f'preinscription={self.item.pk}', reply.url)
        self.client.post(url('inscription_complete'), self.form())
        self.item.refresh_from_db()
        self.assertEqual((self.item.status, self.item.student.batch.department.nom_classe), ('enrolled', '5ème A'))
        self.assertContains(self.track(self.item.number), 'Élève inscrit')
        self.client.post(url('inscription_complete'), self.form(prenoms='AUTRE'))
        self.assertEqual(Student.objects.filter(admission_student__name__startswith='YAO').count(), 1)

    def test_other_school_cannot_use_the_request(self):
        self.decide('accepter')
        self.client.force_login(self.agent('voisin', 'admin', self.other))
        page = self.client.get(url('inscription_complete'), {'preinscription': self.item.pk})
        self.assertNotContains(page, 'demande-famille')

    def test_wrong_year_is_refused(self):
        FamilyRequest.objects.update(year=2026)
        self.decide('accepter')
        self.assertNotContains(self.client.get(self.link), '?preinscription=')
        self.client.post(url('inscription_complete'), self.form())
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, 'accepted')
        self.assertFalse(Department.objects.filter(name__startswith='5ème').exists())

    def test_refused_then_erased(self):
        self.assertNotContains(self.decide('effacer'), 'effacées')
        self.decide('refuser', message='Plus de place')
        self.assertContains(self.track(self.item.number), 'Plus de place')
        self.assertEqual(self.send().status_code, 302)  # la famille peut refaire une demande
        self.assertContains(self.decide('rouvrir'), 'nouvelle demande')
        self.assertEqual(self.item.status, 'refused')
        self.decide('effacer')
        self.assertEqual((self.item.status, self.item.phone, self.item.last_name, self.item.birth_date), ('erased', '', '', None))
        self.assertContains(self.track(self.item.number), 'Aucune demande')
        self.assertEqual(self.client.get(self.link).status_code, 200)

    def test_points(self):
        class Request:
            session, user = {}, self.user
        keys = lambda: {a.key: a.count for a in Assistant(Workspace(Request)).alerts()}  # noqa: E731
        self.assertEqual(keys()['demandes-familles'], 1)
        self.decide('accepter')
        self.assertEqual(keys()['demandes-acceptees'], 1)
        self.assertNotIn('demandes-familles', keys())
