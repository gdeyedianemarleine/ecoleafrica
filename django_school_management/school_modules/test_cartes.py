"""Cartes d'accès : une carte par personne, droits, isolation, vie de la carte, impression et contrôle."""
import io
from datetime import timedelta
from unittest.mock import patch

from django.contrib.staticfiles import finders
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader

from django_school_management.payroll.models import StaffFile
from . import cartes, cartes_pdf
from .assistant import Assistant
from .models import AccessCard, CardPhoto, ClockBadge, Passage, PresenceSettings, UserSchoolMembership
from .test_modules_ecole import SchoolCase, url
from .workspace import Workspace


class CardCase(SchoolCase):
    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        self.session.year = today.year - (today.month < 8)
        self.session.save()
        for school in (self.institute, self.other):
            school.current_session = self.session
            school.save()
        self.group = f'{self.department.pk}:'

    def create(self, **data):
        return self.client.post(url('cartes'), {'action': 'create_cards', **data})

    def pupil_card(self):
        self.create(categorie='eleve', classe=self.group)
        return AccessCard.objects.get(student=self.student, status='active')

    def act(self, action, card=None, kind='student', pk=None, **data):
        return self.client.post(url('carte_personne', kind, pk or self.student.pk), {
            'action': action, **({'carte': card.pk} if card else {}), **data}, follow=True)

    def scan(self, code, **data):
        return self.client.post(url('controle_entree'), {'action': 'create_passage', 'code': code, **data}).json()

    def link_teacher(self):
        """Une même personne : compte, fiche enseignant et fiche de paie."""
        self.other_user.institute, self.other_user.employee_or_student_id = self.institute, 'EMP-001'
        self.other_user.save()
        return StaffFile.objects.create(institute=self.institute, matricule='S1', last_name='Kouassi',
                                        first_names='Jean', teacher=self.teacher, function='enseignant')


class CreationTests(CardCase):
    def test_class_once(self):
        self.add_pupil(self.department)
        self.create(categorie='eleve', classe=self.group)
        self.create(categorie='eleve', classe=self.group)
        cards = AccessCard.objects.all()
        self.assertEqual(cards.count(), 2)
        self.assertEqual(len({c.pin for c in cards}), 2)
        self.assertEqual(len({c.number for c in cards}), 2)
        card = cards.first()
        self.assertEqual((card.valid_from.month, card.valid_until.month), (8, 7))
        self.assertNotIn('MAT001', card.token + card.number)

    def test_foreign_class_and_pupil(self):
        self.assertEqual(self.create(categorie='eleve', classe=f'{self.foreign_department.pk}:').status_code, 404)
        self.assertEqual(self.client.get(url('carte_personne', 'student', self.foreign.pk)).status_code, 404)
        self.assertEqual(self.client.get(url('print_cartes'), {'classe': f'{self.foreign_department.pk}:'}).status_code, 404)
        self.create(categorie='eleve')
        self.assertFalse(AccessCard.objects.filter(student=self.foreign).exists())

    def test_one_card_for_three_records(self):
        self.link_teacher()
        self.create(categorie='enseignant')
        card = AccessCard.objects.get()
        self.assertEqual(card.user, self.other_user)
        self.create(categorie='personnel')
        self.assertFalse(AccessCard.objects.exclude(pk=card.pk).exclude(user=self.user).exists())

    def test_account_created_after_the_card(self):
        self.create(categorie='enseignant')
        card = AccessCard.objects.get()
        self.assertEqual(card.teacher, self.teacher)
        self.link_teacher()
        self.create(categorie='enseignant')
        self.assertEqual(AccessCard.objects.get(), card)

    def test_clock_badge_reused_and_never_shared(self):
        self.link_teacher()
        ClockBadge.objects.create(institute=self.institute, user=self.other_user, badge='1001')
        ClockBadge.objects.create(institute=self.institute, user=self.user, badge='001')
        Passage.objects.create(institute=self.institute, pin='1002', at=timezone.now())
        self.assertEqual(self.pupil_card().pin, '1003')
        self.create(categorie='enseignant')
        self.assertEqual(AccessCard.objects.get(user=self.other_user).pin, '1001')
        self.create(categorie='personnel')
        self.assertEqual(AccessCard.objects.get(user=self.user).pin, '1004')

    def test_finished_year(self):
        self.session.year -= 2
        self.session.save()
        page = self.client.post(url('cartes'), {'action': 'create_cards', 'categorie': 'eleve'}, follow=True)
        self.assertContains(page, 'est terminée')
        self.assertFalse(AccessCard.objects.exists())

    def test_renewed_next_year(self):
        card = self.pupil_card()
        card.valid_until = timezone.localdate() - timedelta(1)
        card.save()
        new = self.pupil_card()
        card.refresh_from_db()
        self.assertNotEqual(new.pk, card.pk)
        self.assertEqual((card.status, new.pin), ('revoked', card.pin))

    def test_missing_are_listed(self):
        page = self.client.get(url('cartes'), {'classe': self.group})
        self.assertContains(page, 'Koné Awa')
        self.assertContains(page, 'Sans carte')
        self.assertContains(page, 'Sans photo')


class RightsTests(CardCase):
    def test_roles(self):
        for role, listing, gate in (('educateur', 403, 200), ('secretaire', 200, 403), ('teacher', 403, 403),
                                    ('student', 403, 403), ('parent', 403, 403), ('comptable', 403, 403),
                                    ('director', 200, 200)):
            self.client.force_login(self.agent('r' + role, role))
            self.assertEqual(self.client.get(url('cartes')).status_code, listing, role)
            self.assertEqual(self.client.get(url('controle_entree')).status_code, gate, role)
        self.client.force_login(self.agent('sec2', 'secretaire'))
        self.assertEqual(self.client.get(url('cartes'), {'categorie': 'personnel'}).status_code, 403)

    def test_pay_only_people_stay_private(self):
        item = StaffFile.objects.create(institute=self.institute, matricule='S9', last_name='ZZSORO', function='securite')
        self.assertContains(self.client.get(url('cartes'), {'categorie': 'personnel'}), 'ZZSORO')
        self.create(categorie='personnel')
        card = AccessCard.objects.get(staff_file=item)
        founder = self.agent('fonda', 'fondateur')
        self.client.force_login(founder)
        self.assertNotContains(self.client.get(url('cartes'), {'categorie': 'personnel'}), 'ZZSORO')
        self.assertEqual(self.client.get(url('carte_personne', 'staff_file', item.pk)).status_code, 404)
        self.assertNotContains(self.client.get('/api/v1/modules/access-cards/'), card.number)

    def test_api(self):
        card = self.pupil_card()
        foreign = AccessCard.objects.create(institute=self.other, student=self.foreign, number='X1', pin='5')
        page = self.client.get('/api/v1/modules/access-cards/')
        row = page.json()['results'][0]
        self.assertEqual((page.json()['count'], row['holder']['name'], row['accepted']), (1, 'Koné Awa', True))
        self.assertNotIn(card.token, page.content.decode())
        self.assertNotIn('pin', row)
        self.assertEqual(self.client.get(f'/api/v1/modules/access-cards/{foreign.pk}/').status_code, 404)
        self.assertEqual(self.client.post('/api/v1/modules/access-cards/', {}).status_code, 405)
        self.client.force_login(self.agent('edu', 'educateur'))
        self.assertEqual(self.client.get('/api/v1/modules/access-cards/').status_code, 403)

    def test_assistant(self):
        def count():
            request = RequestFactory().get('/')
            request.user, request.session = self.user, {}
            return {a.key: a.count for a in Assistant(Workspace(request)).alerts()}.get('cartes')
        self.assertIsNone(count())
        self.act('edit_lost', self.pupil_card())
        self.assertEqual(count(), 1)
        self.assertContains(self.client.get(url('a_traiter'), {'regle': 'cartes'}), 'Koné Awa')


class LifeTests(CardCase):
    def test_lost_then_new(self):
        card = self.pupil_card()
        self.act('edit_lost', card)
        self.assertEqual(self.scan(card.token)['reason'], 'Carte déclarée perdue')
        self.assertFalse(Passage.objects.exists())
        new = self.pupil_card()
        self.assertTrue(self.scan(new.token)['accepted'])
        self.assertFalse(self.scan(card.token)['accepted'])

    def test_replace_keeps_history_and_pin(self):
        old = self.pupil_card()
        self.act('edit_replace')
        new = AccessCard.objects.get(status='active')
        self.assertEqual((new.pin, AccessCard.objects.count()), (old.pin, 2))
        self.assertIn(new.number, self.scan(old.token)['reason'])
        self.assertContains(self.client.get(url('carte_personne', 'student', self.student.pk)), old.number)

    def test_cancel_needs_a_reason(self):
        card = self.pupil_card()
        self.assertContains(self.act('edit_cancel', card), 'Indiquez le motif')
        self.act('edit_cancel', card, reason='Erreur de photo')
        self.assertEqual(self.scan(card.number)['reason'], 'Annulée : Erreur de photo')

    def test_chip(self):
        mate = self.add_pupil(self.department)
        card = self.pupil_card()
        self.act('edit_chip', card, rfid='04:a2:b3:c4')
        self.assertEqual(self.scan('04A2B3C4')['name'], 'Koné Awa')
        self.assertEqual(Passage.objects.get().method, 'card')
        other = AccessCard.objects.get(student=mate)
        self.assertContains(self.act('edit_chip', other, pk=mate.pk, rfid='04A2B3C4'), 'déjà sur une autre carte')
        # La carte d'une autre personne ne se modifie pas depuis cette fiche.
        self.act('edit_lost', other)
        other.refresh_from_db()
        self.assertEqual(other.status, 'active')

    def test_pupil_leaves(self):
        card = self.pupil_card()
        self.student.is_dropped = True
        self.student.save()
        self.assertEqual(self.scan(card.token)['reason'], 'Élève sorti de l’école')
        self.assertEqual(self.client.get(url('carte_personne', 'student', self.student.pk)).status_code, 200)

    def test_staff_leaves(self):
        item = self.link_teacher()
        self.create(categorie='enseignant')
        card = AccessCard.objects.get()
        self.assertTrue(self.scan(card.token)['accepted'])
        item.status, item.exit_date = 'left', timezone.localdate()
        item.save()
        card.refresh_from_db()
        self.assertEqual(card.status, 'revoked')
        self.create(categorie='enseignant')
        self.assertEqual(AccessCard.objects.count(), 1)

    def test_membership_ended(self):
        self.link_teacher().delete()
        self.create(categorie='enseignant')
        card = AccessCard.objects.get()
        UserSchoolMembership.objects.create(user=self.other_user, institute=self.institute, is_active=False)
        self.assertEqual(self.scan(card.token)['reason'], cartes.GONE)

    def test_staff_photo(self):
        self.link_teacher()
        data = io.BytesIO()
        Image.new('RGB', (900, 700), 'red').save(data, 'PNG')
        photo = SimpleUploadedFile('p.png', data.getvalue(), 'image/png')
        self.act('edit_photo', kind='teacher', pk=self.teacher.pk, photo=photo)
        self.assertEqual(CardPhoto.objects.get().user, self.other_user)
        page = self.act('edit_photo', kind='teacher', pk=self.teacher.pk, photo=SimpleUploadedFile('p.png', b'x', 'image/png'))
        self.assertContains(page, 'photo JPEG ou PNG')
        self.assertEqual(CardPhoto.objects.count(), 1)


class GateTests(CardCase):
    def test_educator_records_once(self):
        card = self.pupil_card()
        educator = self.agent('edu', 'educateur')
        self.client.force_login(educator)
        result = self.scan(card.token, sens='in')
        self.assertEqual((result['accepted'], result['label']), (True, '6ème A'))
        passage = Passage.objects.get()
        self.assertEqual((passage.method, passage.direction, passage.student, passage.recorded_by),
                         ('qr', 'in', self.student, educator))
        self.assertTrue(self.scan(card.number.lower(), sens='in')['repeated'])
        self.assertEqual(Passage.objects.count(), 1)
        self.scan(card.number, sens='out')
        self.assertEqual(Passage.objects.count(), 2)
        PresenceSettings.objects.create(institute=self.institute, repeat_minutes=0)
        self.scan(card.number, sens='out')
        self.assertEqual(Passage.objects.count(), 3)

    def test_other_school_unknown(self):
        card = AccessCard.objects.create(institute=self.other, student=self.foreign, number='X1', pin='5')
        for code in (card.token, 'X1', '', ':', 'a' * 90):
            result = self.scan(code)
            self.assertEqual(result, {'accepted': False, 'reason': 'Carte inconnue dans cette école'})
        self.assertFalse(Passage.objects.exists())

    def test_dates(self):
        card = self.pupil_card()
        end = card.valid_until
        with patch('django.utils.timezone.localdate', return_value=end + timedelta(1)):
            self.assertIn('expirée', self.scan(card.token)['reason'])
        card.valid_from = timezone.localdate() + timedelta(1)
        card.save()
        self.assertIn('à partir du', self.scan(card.token)['reason'])

    def test_usb_reader_in_the_wrong_layout(self):
        card = self.pupil_card()
        card.token = 'aQw-Zm_M0129xyzAAAAAAAAA'
        card.save()
        self.assertEqual(self.scan('qAz)W,°?à&éçxywQQQQQQQQQ')['name'], 'Koné Awa')

    def test_camera_policy(self):
        page = self.client.get(url('controle_entree'))
        self.assertIn('camera=(self)', page['Permissions-Policy'])
        self.assertContains(page, 'playsinline')
        self.assertContains(page, 'vendor/jsQR.js')
        for name in ('vendor/jsQR.js', 'vendor/jsQR-LICENSE.txt'):
            self.assertTrue(finders.find(name), name)


class PrintTests(CardCase):
    def pdf(self, **params):
        page = self.client.get(url('print_cartes'), params)
        self.assertEqual(page['Content-Type'], 'application/pdf')
        return PdfReader(io.BytesIO(page.content))

    def test_formats(self):
        for _ in range(11):
            self.add_pupil(self.department)
        card = self.pupil_card()
        pdf = self.pdf(categorie='eleve', classe=self.group)
        self.assertEqual(len(pdf.pages), 24)
        box = pdf.pages[0].mediabox
        self.assertAlmostEqual(float(box.width) / 72 * 25.4, 85.6, 1)
        self.assertAlmostEqual(float(box.height) / 72 * 25.4, 53.98, 1)
        text = ''.join(page.extract_text() for page in pdf.pages)
        self.assertIn(card.number, text)
        self.assertNotIn('MAT001', text)
        self.assertEqual(len(self.pdf(categorie='eleve', classe=self.group, format='a4').pages), 4)
        fresh = self.client.get(url('print_cartes'), {'classe': self.group, 'etat': 'nouvelles'})
        self.assertRedirects(fresh, url('cartes'))

    def test_back_faces_front(self):
        """Feuille retournée sur le bord long : le verso tombe derrière son recto."""
        for index in range(10):
            x, y = cartes_pdf.spot(index)
            back, same = cartes_pdf.spot(index, mirrored=True)
            self.assertAlmostEqual(210 - x - cartes_pdf.W, back)
            self.assertEqual(y, same)

    def test_long_names_fit(self):
        for name in ('N’GUESSAN AYA MARIE-EMMANUELLE BÉNÉDICTE ADJOUA', 'OUATTARA' * 12, 'KOUASSI ' * 25, 'Kɔnan Akíssi'):
            size, lines = cartes_pdf.fit(name, 51.6, 3, 12, 8)
            self.assertLessEqual(len(lines), 3)
            for line in lines:
                self.assertLessEqual(cartes_pdf.stringWidth(line, cartes_pdf.BOLD, size), 51.6 * cartes_pdf.mm + .01)

    def test_print_right(self):
        self.pupil_card()
        self.client.force_login(self.agent('sans', 'director', allowed_modules=['impressions', 'notes', 'inscription'],
                                           can_print=False))
        self.assertEqual(self.client.get(url('print_cartes'), {'classe': self.group}).status_code, 403)
