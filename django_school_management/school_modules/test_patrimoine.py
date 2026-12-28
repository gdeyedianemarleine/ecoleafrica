"""Patrimoine, plages horaires et grille : une seule saisie pour la classe, le professeur et la salle."""
from datetime import date, time
from io import BytesIO

from django.contrib.messages import get_messages
from openpyxl import load_workbook
from pypdf import PdfReader

from django_school_management.academics.models import Department, Subject
from .models import Asset, Building, Room, TeacherAssignment, TeacherUnavailability, TimetablePeriod, TimetableSlot
from .planning import suggest
from .test_modules_ecole import SchoolCase, url
from .test_planning import enroll_for_planning


class PatrimoineTests(SchoolCase):
    def setUp(self):
        super().setUp()
        self.rooms, self.assets = url('patrimoine_salles'), url('patrimoine_equipements')

    def room(self, name='B12', school=None, **data):
        return Room.objects.create(institute=school or self.institute, name=name, **data)

    def test_building_then_room_and_duplicates(self):
        self.client.post(url('patrimoine_batiments'), dict(action='add_item', name='Bloc  A', condition='bon'))
        block = Building.objects.get()
        self.assertEqual((block.name, block.institute), ('Bloc A', self.institute))
        data = dict(action='add_item', name='A1', building=block.pk, kind='classe', capacity=40, condition='bon')
        self.assertRedirects(self.client.post(self.rooms, data), self.rooms)
        self.assertContains(self.client.post(self.rooms, dict(data, name=' a1 ')), 'existe déjà')
        self.assertContains(self.client.post(self.rooms, dict(data, name='A2', capacity=0)), 'errorlist')
        self.assertEqual(Room.objects.count(), 1)
        self.assertContains(self.client.get(self.rooms), '40 places')

    def test_rooms_typed_in_lessons_are_kept_and_follow_a_new_name(self):
        slot = TimetableSlot.objects.create(department=self.department, teacher=self.teacher, subject=self.subject,
                                            room='labo  1', start_time=time(8), end_time=time(9))
        self.assertContains(self.client.get(self.rooms), 'labo 1')
        self.client.post(self.rooms, dict(action='add_known'))
        self.client.post(self.rooms, dict(action='add_known'))
        room = Room.objects.get()
        data = dict(action='edit_item', item=room.pk, kind='laboratoire', condition='hors_service')
        page = self.client.post(self.rooms, dict(data, name='Laboratoire 1'), follow=True)
        self.assertContains(page, '1 cours utilisent encore cette salle')
        slot.refresh_from_db()
        self.assertEqual(slot.room, 'Laboratoire 1')
        TimetableSlot.objects.create(department=self.department, subject=self.subject, room='Gymnase',
                                     start_time=time(10), end_time=time(11))
        self.assertContains(self.client.post(self.rooms, dict(data, name='gymnase')), 'figure déjà')

    def test_partial_retirement_is_traced_and_exported(self):
        self.client.post(self.assets, dict(
            action='add_item', name='=Table-banc', quantity=10, condition='bon', room=self.room().pk,
            acquired_on='2024-09-10', unit_value=25000))
        asset = Asset.objects.get()
        data = dict(action='retire', item=asset.pk, quantity=11, retired_on='2025-01-10', reason='Cassées')
        self.assertContains(self.client.post(self.assets, data), 'Il reste 10')
        self.assertContains(self.client.post(self.assets, dict(data, quantity=3, retired_on='2024-01-01')), 'précéder')
        self.assertRedirects(self.client.post(self.assets, dict(data, quantity=3)), self.assets)
        gone = Asset.objects.exclude(retired_on=None).get()
        asset.refresh_from_db()
        self.assertEqual((asset.quantity, asset.retired_on), (7, None))
        self.assertEqual((gone.quantity, gone.retired_on, gone.retired_reason, gone.retired_by),
                         (3, date(2025, 1, 10), 'Cassées', self.user))
        for action in ('retire', 'edit_item'):
            self.assertEqual(self.client.post(self.assets, dict(data, action=action, item=gone.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.assets).context['totals'], {'units': 7, 'value': 175000})
        book = self.client.get(self.assets, {'export': 1, 'etat': 'tous'})
        rows = list(load_workbook(BytesIO(book.content)).active.iter_rows(values_only=True))
        self.assertEqual(rows[0][:3], ('Désignation', 'Quantité', 'État'))
        self.assertEqual(sorted(row[1] for row in rows[1:]), [3, 7])
        self.assertIn('10/01/2025', [cell for row in rows for cell in row])
        self.assertIn('=Table-banc', [row[0] for row in rows])

    def test_other_school_and_roles(self):
        room, block = self.room('Externe', self.other), Building.objects.create(institute=self.other, name='Ailleurs')
        asset = Asset.objects.create(institute=self.other, name='Projecteur externe')
        for page, name in ((self.rooms, 'Externe'), (self.assets, 'Projecteur externe'),
                           (url('patrimoine_batiments'), 'Ailleurs')):
            self.assertNotContains(self.client.get(page), name)
        self.assertEqual(self.client.get(self.rooms, {'modifier': room.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.assets, {'reformer': asset.pk}).status_code, 404)
        self.assertEqual(self.client.get(url('schedule_grid'), {'salle': room.pk}).status_code, 404)
        self.assertEqual(self.client.get(url('timetable_pdf'), {'salle': room.pk}).status_code, 404)
        self.client.post(self.rooms, dict(action='add_item', name='X', building=block.pk, kind='classe', condition='bon'))
        self.client.post(self.assets, dict(action='add_item', name='X', room=room.pk, quantity=1, condition='bon'))
        self.assertFalse(Room.objects.filter(institute=self.institute).exists())
        self.assertFalse(Asset.objects.filter(institute=self.institute).exists())
        self.client.force_login(self.agent('econome', 'econome'))
        self.assertEqual(self.client.get(self.assets).status_code, 200)
        self.client.force_login(self.agent('prof', 'teacher'))
        self.assertEqual(self.client.get(self.assets).status_code, 403)
        self.client.force_login(self.agent('lecture', 'director', allowed_modules=['parametrage'],
                                           can_create=False, can_edit=False, can_export=False))
        self.assertEqual(self.client.get(self.rooms).status_code, 200)
        self.assertEqual(self.client.post(self.rooms, dict(action='add_item', name='N')).status_code, 403)
        self.assertEqual(self.client.get(self.rooms, {'export': 1}).status_code, 403)


class GridTests(SchoolCase):
    def setUp(self):
        super().setUp()
        self.second = Department.objects.create(name='6ème B', short_name='6B', code=602, institute=self.institute)
        self.pupil = enroll_for_planning(self, self.second)
        self.course, self.other_course = [TeacherAssignment.objects.create(
            teacher=self.teacher, subject=self.subject, department=d) for d in (self.department, self.second)]
        self.colleague = type(self.teacher).objects.create(
            name='Traoré Annie', employee_id='EMP-2', institute=self.institute, designation=self.designation)
        self.english = Subject.objects.create(name='Anglais', subject_code=779, theory_marks=20, practical_marks=0)
        self.third = TeacherAssignment.objects.create(
            teacher=self.colleague, subject=self.english, department=self.second)
        self.a1, self.a2 = [Room.objects.create(institute=self.institute, name=n, capacity=c)
                            for n, c in (('A1', 40), ('A2', 30))]
        self.page, self.periods = url('schedule_grid'), url('schedule_periods')
        self.grid = f'{self.page}?classe={self.department.pk}'
        self.next = f'{self.page}?classe={self.second.pk}'
        self.data = dict(action='add_lesson', assignment=self.course.pk, day_of_week=1,
                         start_time='08:00', end_time='09:00', room='A1')

    def add(self, address=None, **changes):
        return self.client.post(address or self.grid, dict(self.data, **changes))

    def open(self, department, **params):
        return self.client.get(self.page, dict(params, classe=department.pk))

    def test_one_entry_feeds_class_teacher_and_room(self):
        self.assertRedirects(self.add(), self.grid)
        for key, target in (('classe', self.department), ('enseignant', self.teacher), ('salle', self.a1)):
            page = self.client.get(self.page, {key: target.pk})
            self.assertEqual([s.room for s in page.context['week']], ['A1'], key)
            self.assertContains(page, 'Mathématiques')
        for key, target in (('department', self.department), ('teacher', self.teacher), ('salle', self.a1)):
            pdf = self.client.get(url('timetable_pdf'), {key: target.pk})
            self.assertIn('Mathématiques', PdfReader(BytesIO(pdf.content)).pages[0].extract_text())
        text = PdfReader(BytesIO(self.client.get(url('timetable_pdf'), {'salle': self.a1.pk}).content)).pages[0].extract_text()
        self.assertIn('Salle · A1', text)
        self.assertIn('6ème A', text)
        self.assertEqual(self.client.get(self.page, {'salle': self.a2.pk}).context['week'], [])

    def test_slot_form_prefills_teacher_and_offers_free_rooms(self):
        self.add()
        page = self.open(self.second, jour=1, debut='08:00', fin='09:00')
        form = page.context['form']
        self.assertEqual([r['value'] for r in form['rooms']], ['A2'])
        self.assertEqual(form['busy'], [self.other_course.pk])
        self.assertContains(page, 'data-prof="Traoré Annie"')
        # Une seule matière affectée : elle est présélectionnée, avec la salle habituelle de la classe.
        form = self.open(self.department, jour=2, debut='08:00', fin='09:00').context['form']
        self.assertEqual((form['course'], form['room']), (str(self.course.pk), 'A1'))
        answer = self.open(self.second, salles=1, jour=2, debut='08:00', fin='09:00').json()
        self.assertEqual([r['value'] for r in answer['rooms']], ['A2', 'A1'])
        self.assertFalse(self.open(self.second, salles=1, jour=9, debut='x', fin='09:00').json()['valid'])

    def test_each_conflict_is_refused_with_its_reason(self):
        self.add()
        cases = [
            (self.grid, dict(start_time='08:30', end_time='09:30', room=''), 'La classe est déjà occupée : 6ème A, Mathématiques avec Kouassi Jean, lundi de 08:00 à 09:00.'),
            (self.next, dict(assignment=self.other_course.pk, room=''), 'Le professeur a déjà un cours : 6ème A'),
            (self.next, dict(assignment=self.third.pk, room=' a1'), 'La salle A1 est déjà réservée : 6ème A'),
            (self.next, dict(room=''), 'Choisissez une matière'),
        ]
        for address, changes, reason in cases:
            self.assertContains(self.add(address, **changes), reason)
        Room.objects.filter(pk=self.a2.pk).update(condition='hors_service')
        self.assertContains(self.add(self.next, assignment=self.third.pk, room='A2'), 'hors service')
        TeacherUnavailability.objects.create(
            teacher=self.colleague, day_of_week=2, start_time=time(8), end_time=time(9))
        self.assertContains(self.add(self.next, assignment=self.third.pk, day_of_week=2), 'indisponible')
        self.assertEqual(TimetableSlot.objects.count(), 1)

    def test_small_room_is_reported_without_blocking(self):
        self.a1.capacity = 1
        self.a1.save()
        self.pupil.admission_student.choosen_department = self.department
        self.pupil.admission_student.save()
        response = self.add()
        self.assertEqual(TimetableSlot.objects.count(), 1)
        self.assertIn('A1 : capacité 1, effectif 2 pour 6ème A.', [str(m) for m in get_messages(response.wsgi_request)])
        self.assertEqual(len(self.client.get(self.grid).context['warnings']), 1)

    def test_edit_and_delete_stay_in_the_class(self):
        self.add()
        slot = TimetableSlot.objects.get()
        self.assertEqual(self.open(self.department, cours=slot.pk).context['form']['room'], 'A1')
        self.assertEqual(self.open(self.second, cours=slot.pk).status_code, 404)
        self.assertRedirects(self.add(action='edit_lesson', slot_id=slot.pk, day_of_week=3, room='A2'), self.grid)
        slot.refresh_from_db()
        self.assertEqual((slot.day_of_week, slot.room), (3, 'A2'))
        delete = dict(action='delete_lesson', slot_id=slot.pk)
        self.assertEqual(self.client.post(self.next, delete).status_code, 404)
        self.client.post(self.grid, delete)
        self.assertFalse(TimetableSlot.objects.exists())

    def test_school_and_role_boundaries(self):
        self.assertEqual(self.client.get(self.page, {'classe': self.foreign_department.pk}).status_code, 404)
        self.assertEqual(self.add(f'{self.page}?classe={self.foreign_department.pk}').status_code, 404)
        self.assertEqual(self.add(f'{self.page}?enseignant={self.teacher.pk}').status_code, 403)
        self.add()
        prof = self.agent('prof', 'teacher')
        prof.employee_or_student_id = self.teacher.employee_id
        prof.save()
        self.client.force_login(prof)
        page = self.client.get(self.page)
        self.assertEqual((page.context['target'], len(page.context['week'])), (self.teacher, 1))
        self.assertNotContains(page, 'Ajouter')
        self.assertEqual(self.add().status_code, 404)
        self.assertEqual(self.client.get(self.page, {'salle': self.a1.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.periods).status_code, 403)
        self.client.force_login(self.agent('educ', 'educateur'))
        self.assertEqual(self.client.get(self.grid).status_code, 200)
        self.assertEqual(self.add().status_code, 403)
        self.client.force_login(self.agent('nouveau', 'director', allowed_modules=['emploi_du_temps'],
                                           can_create=False, can_delete=False))
        self.assertEqual(self.add().status_code, 403)

    def period(self, label, kind, start, end):
        return self.client.post(self.periods, dict(
            action='add_period', label=label, kind=kind, start_time=start, end_time=end))

    def test_periods_shape_grid_and_automatic_planning(self):
        self.assertFalse(self.client.get(self.grid).context['defined'])
        for values in (('Heure 1', 'cours', '07:15', '08:10'), ('Heure 2', 'cours', '08:10', '09:05'),
                       ('Récréation', 'recreation', '09:05', '09:20'), ('Heure 3', 'cours', '09:20', '10:15')):
            self.assertEqual(self.period(*values).status_code, 302)
        self.assertContains(self.period('X', 'cours', '08:00', '09:00'), 'chevauche « Heure 1 »')
        self.assertContains(self.period('X', 'cours', '12:00', '11:00'), 'doit suivre')
        self.assertEqual(str(self.client.get(self.periods).context['form'].initial['end_time']), '11:10:00')
        self.add(start_time='07:15', end_time='09:05')
        self.add(day_of_week=2, start_time='14:00', end_time='15:00')
        rows = self.client.get(self.grid).context['rows']
        self.assertEqual([len(row['cells'][0][2]) for row in rows], [1, 1, 0, 0, 0])
        self.assertTrue(rows[1]['cells'][0][2][0][1])
        self.assertIsNone(rows[-1]['period'])
        response = self.add(day_of_week=4, start_time='08:10', end_time='09:30')
        self.assertIn('déborde sur « Récréation »', ' '.join(str(m) for m in get_messages(response.wsgi_request)))
        found, missing, _ = suggest([self.other_course], [], 6, 110, '')
        self.assertEqual({(s.start_time, s.end_time) for s in found}, {(time(7, 15), time(9, 5))})
        self.assertEqual(missing, 0)
        self.assertEqual(self.client.get(url('timetable_hub')).context['duration'], '55')
        choices = self.client.get(url('teacher_schedule'), {'teacher': self.teacher.pk}).context['form'].fields['period'].choices
        self.assertEqual([value for value, _ in choices], ['', '07:15', '08:10', '09:20'])

    def test_periods_belong_to_one_school(self):
        foreign = TimetablePeriod.objects.create(
            institute=self.other, label='Ailleurs', start_time=time(8), end_time=time(9))
        self.assertNotContains(self.client.get(self.periods), 'Ailleurs')
        for action in ('edit_period', 'delete_period'):
            data = dict(action=action, period=foreign.pk, label='Y', kind='cours', start_time='08:00', end_time='09:00')
            self.assertEqual(self.client.post(self.periods, data).status_code, 404)
        self.assertEqual(self.period('Heure 1', 'cours', '08:00', '09:00').status_code, 302)
        own = TimetablePeriod.objects.get(institute=self.institute)
        self.client.post(self.periods, dict(action='delete_period', period=own.pk))
        self.assertEqual(TimetablePeriod.objects.get(), foreign)
