"""Assistant par enseignement : règles, estimation, aides à la décision, recherche en français, droits, cloisonnement."""
from datetime import date, time, timedelta
from decimal import Decimal

from django.db.models import QuerySet

from django_school_management.academics.models import Department, Subject
from django_school_management.students.models import Student

from .assistant import Assistant
from .enseignements_models import TeacherService, WeeklyHours
from .models import (
    AnnualAcademicResult, ClassCapacity, ClassCouncil, Composition, CompositionMark, DailyAttendance, FeeInvoice,
    PrimarySubject, SchoolConfiguration, SMSMessage, TeacherAssignment, TimetableSlot,
)
from .pilotage import Teaching, forecast, official
from .preparation import steps
from .recherche_phrases import Demand, Refused
from .suivi_eleves import needed
from .technique_models import Filiere, Stage
from .test_assistant import TODAY, AssistantCase
from .test_modules_ecole import url


class TypeCase(AssistantCase):
    def types(self, *kinds):
        SchoolConfiguration.objects.update_or_create(institute=self.institute, defaults=dict(
            types_enseignement=list(kinds), enseignement='general', nommage='lettres'))

    def classroom(self, name, code, school=None):
        return Department.objects.create(name=name, short_name=name[:5], code=code, institute=school or self.institute,
                                         created_by=self.user)

    def child(self, name, department, **info):
        student = self.pupil(name)
        person = student.admission_student
        person.choosen_department = person.department_choice = department
        for key, value in info.items():
            setattr(person, key, value)
        person.save()
        return student

    def invoice(self, number, days, student):
        return FeeInvoice.objects.create(
            institute=self.institute, student=student, invoice_number=number, invoice_type='tuition', total_amount=10000,
            due_date=TODAY - timedelta(days=days), issue_date=TODAY - timedelta(days=90), status='issued')

    def composition(self, department, month, held_on, **marks):
        """Une matière sur 20 ; `marks` : {nom de l'élève: note}."""
        item = Composition.objects.create(institute=self.institute, ac_session=self.session, department=department,
                                          level='CE1', period=month, held_on=held_on)
        subject = item.subjects.create(name='Calcul', scale=20)
        for name, score in marks.items():
            CompositionMark.objects.create(subject=subject, score=score, student=Student.objects.get(
                admission_student__name=name))
        return item

    def rows(self, key, user=None):
        alert = self.found(user).get(key)
        return [row['title'] for row in alert.rows()] if alert else []


class RuleTests(TypeCase):
    def test_primary_rules(self):
        self.types('primaire')
        ce1, cm2 = self.classroom('CE1 A', 701), self.classroom('CM2 A', 702)
        for name in ('Anna', 'Bintou'):
            self.child(name, ce1)
        self.child('Carl', cm2)
        self.composition(ce1, 11, date(2026, 11, 20), Anna=12)
        found = self.found()
        self.assertEqual(found['compositions'].count, 1)
        self.assertIn('1 case vide', found['compositions'].rows()[0]['detail'])
        self.assertEqual(self.rows('composition-mois'), ['CE1 A', 'CM2 A'])  # décembre
        self.assertEqual(self.rows('baremes'), ['CE1', 'CM2'])
        self.assertIn('matricule', found['cepe'].rows()[0]['detail'])
        # Les classes du primaire n'ont ni programme trimestriel ni conseil de classe.
        self.assertNotIn('CE1 A', self.rows('programme'))
        self.assertFalse([title for title in self.rows('conseils') if 'CE1' in title])
        PrimarySubject.objects.create(institute=self.institute, level='CE1', name='Calcul', scale=20)
        self.assertEqual(self.rows('baremes'), ['CM2'])
        PrimarySubject.objects.create(institute=self.other, level='CM2', name='Calcul', scale=20)
        self.assertEqual(self.rows('baremes'), ['CM2'])

    def test_councils_and_exam_candidates(self):
        self.types('secondaire')
        self.assertEqual(len(self.rows('conseils')), 1)
        council = ClassCouncil.objects.create(institute=self.institute, ac_session=self.session,
                                              department=self.department, term=1)
        self.assertEqual(len(self.rows('conseils')), 1)  # brouillon
        ClassCouncil.objects.filter(pk=council.pk).update(signed_at='2026-12-10T10:00:00Z')
        self.assertEqual(self.rows('conseils'), [])
        self.child('Diane', self.classroom('3ème A', 703))
        alert = self.found()['candidats-bepc']
        self.assertIn('matricule', alert.rows()[0]['detail'])
        self.assertNotIn('candidats-bac', self.found())
        self.assertNotIn('candidats-bepc', self.found(self.agent('sec', 'secretaire')))

    def test_technical_rules(self):
        self.types('professionnel')
        sewing = self.child('Fatou', self.classroom('CAP 2 Couture A', 704))
        self.child('Gnagne', self.classroom('CAP 1 Froid A', 705))
        track = Filiere.objects.create(institute=self.institute, nom='Couture', diplome='CAP', sigle='Couture', annees=3)
        self.assertEqual(self.rows('filieres'), [str(track)])
        self.assertEqual(self.rows('seuils'), [str(track)])
        self.assertEqual([s['title'] for s in self.found()['sans-filiere'].rows()], ['Gnagne'])
        self.assertNotIn('stages', self.found())  # aucune année choisie
        track.stages_attendus, track.seuil = [2], 10
        track.save()
        self.assertEqual([s.pk for s in self.found()['stages'].rows()], [sewing.pk])
        self.assertNotIn('seuils', self.found())
        Stage.objects.create(institute=self.institute, student=sewing, classe='CAP 2 Couture A', ac_session=self.session,
                             entreprise='Atelier', tuteur='T', debut=date(2026, 11, 1), fin=date(2026, 12, 1))
        found = self.found()
        self.assertNotIn('stages', found)
        self.assertEqual(found['stages-evaluation'].count, 1)
        Stage.objects.update(note=0)
        self.assertNotIn('stages-evaluation', self.found())

    def test_track_years_are_checked(self):
        self.types('professionnel')
        data = dict(ecole=self.institute.pk, action='create_track', nom='Froid', diplome='CAP', sigle='Froid', annees=2)
        page = self.client.post(url('filieres'), dict(data, stages_attendus=[3]))
        self.assertContains(page, 'La formation dure 2 an(s).')
        self.client.post(url('filieres'), dict(data, stages_attendus=[2]))
        self.assertEqual(Filiere.objects.get().stages_attendus, [2])


class FollowTests(TypeCase):
    def test_primary_pupils_follow_their_compositions(self):
        self.types('primaire')
        ce1 = self.classroom('CE1 A', 701)
        for name in ('Anna', 'Bintou', 'Carl'):
            self.child(name, ce1)
        self.composition(ce1, 11, date(2026, 11, 20), Anna=18, Bintou=10, Carl=16)
        self.composition(ce1, 12, date(2026, 12, 18), Anna=14, Bintou=8, Carl=16)
        found = self.found()['suivi']
        self.assertEqual({line['title']: line['reasons'] for line in found.lines(found.rows())}, {
            'Anna': 'moyenne 7 sur 10 ; −2 points depuis la composition précédente',
            'Bintou': 'moyenne 4 sur 10 ; −1 point depuis la composition précédente'})
        page = self.client.get(url('eleves_suivis'), {'motif': 'resultats'})
        self.assertContains(page, 'Bintou')
        self.assertNotContains(page, 'Anna')
        bintou = Student.objects.get(admission_student__name='Bintou')
        page = self.client.get(url('suivi_eleve', bintou.pk))
        # (4,5 + 2 × p) ÷ 3 ≥ 5 donne p ≥ 5,25.
        self.assertContains(page, 'Il faudrait au moins 5,25 sur 10 à la composition de passage')
        self.assertContains(page, 'Estimation')

    def test_projection_follows_the_official_weights(self):
        self.assertEqual(needed(10, (8, 9, None), (1, 2, 2)), Decimal('12.00'))
        self.assertEqual(needed(10, (8, None, None), (1, 2, 2)), Decimal('10.50'))
        self.assertEqual(needed(10, (Decimal('9.99'), 10, None), (1, 1, 1)), Decimal('10.01'))
        self.assertIsNone(needed(10, (8, 9, 10), (1, 2, 2)))
        self.types('secondaire')
        self.grade(self.student, 6)
        page = self.client.get(url('suivi_eleve', self.student.pk))
        self.assertContains(page, 'Il faudrait au moins 11 sur 20 en moyenne aux trimestres 2 et 3')
        self.grade(self.student, 2, self.second)  # trimestre en cours : hors du calcul
        self.assertContains(self.client.get(url('suivi_eleve', self.student.pk)), 'au moins 11 sur 20')

    def test_unpaid_is_shown_only_with_the_right(self):
        self.types('secondaire')
        self.grade(self.student, 6)
        self.invoice('F1', 60, self.student)
        path = url('suivi_eleve', self.student.pk)
        self.assertContains(self.client.get(path), 'en retard de paiement')
        self.assertContains(self.client.get(url('eleves_suivis'), {'motif': 'impayes'}), 'Koné Awa')
        self.client.force_login(self.professor(subject=self.subject, department=self.department))
        self.assertNotContains(self.client.get(path), 'retard de paiement')
        self.assertContains(self.client.get(path), 'vous ne voyez que vos matières')
        self.assertNotContains(self.client.get(url('eleves_suivis')), 'Impayés')

    def test_message_is_prepared_never_sent(self):
        path = url('suivi_eleve', self.student.pk)
        self.client.post(path, {'texte': 'Merci de nous contacter.'})
        self.client.post(path, {'texte': 'Merci de nous contacter.'})
        message = SMSMessage.objects.get()
        self.assertEqual((message.status, message.queued_at, message.student), ('pending', None, self.student))
        self.assertEqual(self.client.get(url('convocation_pdf', self.student.pk), {'jour': '2027-02-01'}).content[:4], b'%PDF')

    def test_rights_and_other_schools(self):
        for name in ('suivi_eleve', 'convocation_pdf'):
            self.assertEqual(self.client.get(url(name, self.foreign.pk)).status_code, 404)
        self.client.force_login(self.professor())  # aucune classe attribuée
        self.assertEqual(self.client.get(url('suivi_eleve', self.student.pk)).status_code, 404)
        for role in ('caissiere', 'educateur', 'secretaire'):
            self.client.force_login(self.agent('r_' + role, role))
            self.assertEqual(self.client.get(url('eleves_suivis')).status_code, 403, role)
            self.assertEqual(self.client.get(url('pilotage')).status_code, 403, role)
            self.assertEqual(self.client.get(url('preparer_annee')).status_code, 403, role)


class DecisionTests(TypeCase):
    def test_teacher_hours_gaps_and_conflicts(self):
        self.types('secondaire')
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        row = next(r for r in Teaching(self.space()).teachers() if r['teacher'] == self.teacher)
        self.assertEqual((row['assigned'], row['unknown'], row['gap']), (None, 1, None))
        path, level = url('volumes_horaires'), Teaching(self.space()).classes[self.department.pk].split()[0]
        self.client.post(path, {'niveau': level, 'action': 'volumes', f'h_{self.subject.pk}': '4,5'})
        self.client.post(path, {'niveau': level, 'action': 'services', f'h_{self.teacher.pk}': '6'})
        self.assertEqual(WeeklyHours.objects.get().hours, Decimal('4.5'))
        for bad in ('-1', '4,1', 'abc', '99'):
            self.client.post(path, {'niveau': level, 'action': 'volumes', f'h_{self.subject.pk}': bad})
        self.assertEqual(WeeklyHours.objects.get().hours, Decimal('4.5'))
        for start, end in ((8, 10), (9, 11)):
            # Ancien planning, antérieur au contrôle qui refuse aujourd'hui deux cours simultanés.
            QuerySet(TimetableSlot).bulk_create([TimetableSlot(
                department=self.department, subject=self.subject, teacher=self.teacher, day_of_week=1,
                start_time=time(start), end_time=time(end))])
        teaching = Teaching(self.space())
        row = next(r for r in teaching.teachers() if r['teacher'] == self.teacher)
        self.assertEqual((row['assigned'], row['planned'], row['gap']), (Decimal('4.5'), 4, Decimal('-1.5')))
        self.assertEqual(teaching.gaps()[0]['gap'], Decimal('-0.5'))
        self.assertEqual(len(teaching.overlaps()), 1)
        self.assertEqual(len(teaching.overlaps()[0]['causes']), 2)
        self.assertContains(self.client.get(url('pilotage')), 'à compléter')
        self.client.post(path, {'niveau': level, 'action': 'volumes', f'h_{self.subject.pk}': ''})
        self.assertFalse(WeeklyHours.objects.exists())

    def test_official_hours_are_proposed_not_imposed(self):
        self.assertEqual(official('6ème', {1: 'Mathématiques', 2: 'SVT', 3: 'Broderie'}), {1: 4, 2: Decimal('1.5')})
        self.assertNotIn(1, official('Tle A', {1: 'Mathématiques'}))
        self.assertEqual(official('CAP 1 Couture', {1: 'Mathématiques'}), {})
        both = official('6ème', {1: 'Arts Plastiques', 2: 'Éducation Musicale'})
        self.assertEqual(both, {})

    def test_teacher_of_another_school_is_ignored(self):
        self.client.post(url('volumes_horaires'), {'action': 'services', 'h_999999': '10'})
        self.assertFalse(TeacherService.objects.exists())
        self.assertEqual(self.client.get(url('volumes_horaires'), {'niveau': 'CM2'}).status_code, 404)

    def decide(self, student, decision, **extra):
        AnnualAcademicResult.objects.create(
            institute=self.institute, student=student, academic_session=self.session, level_code='6ème',
            council_decision=decision, council_closed=True, validation_status=AnnualAcademicResult.STATUS_VALIDATED, **extra)

    def test_forecast_counts_validated_decisions_only(self):
        self.types('primaire', 'secondaire')
        sixth, last = self.classroom('6ème B', 706), self.classroom('Tle D A', 707)
        up, again, waiting = (self.child(name, sixth) for name in ('Up', 'Again', 'Waiting'))
        done = self.child('Done', last)
        self.decide(up, 'admis')
        self.decide(again, 'redoublant')
        self.decide(done, 'fin_cycle')
        AnnualAcademicResult.objects.create(institute=self.institute, student=waiting, academic_session=self.session,
                                            level_code='6ème', council_decision='admis')  # non publié
        data = forecast(self.space())
        rows = {row['level']: row for row in data['rows']}
        self.assertEqual((rows['5ème']['up'], rows['5ème']['total']), (1, 1))
        self.assertEqual(rows['6ème']['again'], 1)
        self.assertGreaterEqual(rows['6ème']['waiting'], 1)
        self.assertEqual(data['leaving'], [('Fin de cycle', 1)])
        self.assertEqual(data['total'], 2)

    def test_leaving_when_the_next_level_is_not_taught(self):
        self.types('primaire')
        pupil = self.child('Ruth', self.classroom('CM2 A', 708))
        Student.objects.exclude(pk=pupil.pk).filter(admission_student__choosen_department=self.department).delete()
        Department.objects.filter(pk=self.department.pk).update(institute=self.other)
        self.decide(pupil, 'admis')
        self.assertEqual(forecast(self.space())['leaving'], [('Niveau suivant absent de l’école', 1)])

    def test_overcrowded_class(self):
        self.pupil('Deuxième')
        ClassCapacity.objects.create(department=self.department, ac_session=self.session, max_students=1)
        self.assertContains(self.client.get(url('pilotage'), {'vue': 'effectifs'}), 'Sureffectif')


class PreparationTests(TypeCase):
    def keys(self):
        return {row['key']: row for row in steps(self.space())}

    def test_only_the_steps_of_the_school(self):
        self.types('secondaire')
        rows = self.keys()
        self.assertTrue({'annee', 'calendrier', 'niveaux', 'matieres', 'coefficients', 'professeurs', 'frais'} <= set(rows))
        self.assertFalse({'filieres', 'baremes', 'maitres', 'cepe'} & set(rows))
        self.assertEqual((rows['calendrier']['done'], rows['calendrier']['state']), (3, 'fait'))
        self.assertEqual(rows['professeurs']['state'], 'faire')
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        self.assertEqual(self.keys()['professeurs']['state'], 'fait')
        self.assertContains(self.client.get(url('preparer_annee')), 'Comment cette étape est comptée')

    def test_primary_and_vocational_steps(self):
        self.types('primaire', 'professionnel')
        rows = self.keys()
        self.assertTrue({'filieres', 'baremes', 'maitres'} <= set(rows))
        self.assertEqual(rows['baremes']['state'], 'attente')


class HiddenFieldTests(TypeCase):
    def test_hidden_choices_keep_their_stored_value(self):
        from .models import PromotionRuleConfig, StudentExtendedProfile
        self.types('primaire')
        Department.objects.filter(pk=self.department.pk).update(name='CE1 A')  # une classe de 6ème garderait le secondaire
        profile, _ = StudentExtendedProfile.objects.get_or_create(student=self.student)
        StudentExtendedProfile.objects.filter(pk=profile.pk).update(lv2='Espagnol')
        path, pk = url('edition_rapide_lv2_matricules'), self.student.pk
        data = {'action': 'save_bulk_profiles', 'student_ids': [pk], f'mat_{pk}': 'M77', f'stat_{pk}': 'Affecté'}
        self.client.post(path, data)
        profile.refresh_from_db()
        self.assertEqual((profile.lv2, profile.statut_affecte), ('Espagnol', 'Affecté'))
        self.client.post(path, {**data, f'lv2_{pk}': ''})
        profile.refresh_from_db()
        self.assertFalse(profile.lv2)
        PromotionRuleConfig.objects.update_or_create(institute=self.institute, defaults={'allow_terminale_repeat': True})
        self.assertContains(self.client.get(url('reinscription_admin')),
                            '<input type="hidden" name="allow_terminale_repeat" value="on">', html=True)

    def test_coefficients_do_not_propose_primary_levels(self):
        self.types('primaire', 'secondaire')
        self.child('Anna', self.classroom('CE1 A', 701))
        page = self.client.get(url('subject_coefficients'))
        self.assertEqual(page.context['level'], '6ème')
        self.assertNotContains(page, 'value="CE1"')


class PhraseTests(TypeCase):
    def ask(self, phrase, user=None):
        demand = Demand(self.space(user), phrase)
        found = demand.run()
        return sorted(row['name'] if isinstance(row, dict) else row.admission_student.name for row in found), demand

    def names(self, phrase, user=None):
        return self.ask(phrase, user)[0]

    def setUp(self):
        super().setUp()
        self.third, self.fourth = self.classroom('3ème A', 710), self.classroom('4ème A', 711)
        self.child('Zadi Paul', self.third, gender='M')
        self.child('Yao Marie', self.third, gender='F', photo='p.jpg')
        self.child('Koffi Jean', self.fourth, gender='M')

    def test_classes_and_files(self):
        self.assertEqual(self.names('élèves de 3ème A sans photo'), ['Zadi Paul'])
        self.assertEqual(self.names('Élèves de 3e avec photo'), ['Yao Marie'])
        self.assertEqual(self.names('garçons de troisième et quatrième'), ['Koffi Jean', 'Zadi Paul'])
        self.assertEqual(self.names('élèves nommés yao'), ['Yao Marie'])
        self.assertEqual(self.names('Terminale'), [])
        self.assertEqual(self.names('filles du collège sans matricule'), ['Yao Marie'])

    def test_absences_payments_and_averages(self):
        DailyAttendance.objects.create(institute=self.institute, department=self.department, student=self.student,
                                       day=TODAY, status='absent')
        self.assertEqual(self.names('absents aujourd’hui'), ['Koné Awa'])
        self.assertEqual(self.names("absents d'hier"), [])
        self.assertEqual(self.names('Absents aujourd\'hui en 3ème A'), [])
        self.invoice('F1', 60, self.student)
        self.assertEqual(self.names('impayés 6ème'), ['Koné Awa'])
        self.assertEqual(self.names('élèves qui n’ont pas payé'), ['Koné Awa'])
        self.grade(self.student, 8)
        self.assertEqual(self.names('moyenne sous 10 au trimestre 1'), ['Koné Awa'])
        self.assertEqual(self.names('moyenne de 9 ou plus au 1er trimestre'), [])
        self.assertEqual(self.names('élèves à suivre'), ['Koné Awa'])

    def test_unknown_or_ambiguous_phrases_give_no_list(self):
        for phrase in ('élèves qui ne sont pas absents', 'tous sauf 3ème A', 'filles ou absents aujourd’hui'):
            with self.assertRaises(Refused, msg=phrase):
                self.names(phrase)
        page = self.client.get(url('demander'), {'q': 'élèves qui ne sont pas absents'})
        self.assertContains(page, 'pas comprise en entier')
        self.assertNotContains(page, 'Zadi')

    def test_rights(self):
        cashier, secretary = self.agent('caisse', 'caissiere'), self.agent('secr', 'secretaire')
        with self.assertRaises(Refused):
            self.names('absents aujourd’hui', cashier)
        with self.assertRaises(Refused):
            self.names('impayés', secretary)
        with self.assertRaises(Refused):
            self.names('moyenne sous 10', self.agent('edu', 'educateur'))
        self.assertEqual(self.names('sans photo 3ème A', secretary), ['Zadi Paul'])
        teacher = self.professor(subject=self.subject, department=self.fourth)
        self.assertEqual(self.names('élèves sans photo', teacher), ['Koffi Jean'])
        with self.assertRaises(Refused):
            self.names('professeurs de 3ème A', teacher)

    def test_other_schools_never_appear(self):
        self.assertEqual(self.names('Étranger'), [])
        self.assertNotIn('Élève Étranger', self.names('tous les élèves'))
        self.assertNotIn('Élève Étranger', self.names('élèves sans photo'))

    def test_teachers(self):
        TeacherAssignment.objects.create(teacher=self.teacher, subject=self.subject, department=self.department)
        self.assertEqual(self.names('professeurs de 6ème'), [self.teacher.name])
        self.assertEqual(self.names('professeurs de 3ème A'), [])
        self.assertEqual(self.names(f'profs de {self.subject.name}'), [self.teacher.name])

    def test_examples_are_all_understood(self):
        page = self.client.get(url('demander'))
        phrases = [text for _, texts in page.context['examples'] for text in texts]
        self.assertGreater(len(phrases), 15)
        for phrase in phrases:
            demand = self.ask(phrase)[1]
            left = [w for w in demand.understood if 'contenant' in w and 'koné' not in phrase.casefold()
                    and 'mathématiques' not in phrase]
            self.assertFalse(left, phrase)
