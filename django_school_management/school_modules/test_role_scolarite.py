"""Journée de travail des agents de scolarité : secrétaire, direction des études, éducateur, informaticien.

Chaque scénario passe par les écrans avec un compte du rôle, jamais avec celui de la direction.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Department
from django_school_management.students.models import AdmissionStudent, Enrollment, Student

from .models import (
    AnnualAcademicResult, ClassCapacity, PromotionRuleConfig, ReenrollmentDerogation, StudentExtendedProfile,
    StudentSanction, StudentTransferRequest, UserSchoolMembership,
)
from .test_logique_scolarite import ScolariteCase
from .test_modules_ecole import url

BIRTH = date(2013, 5, 4)
STUDIES = ('academic_officer', 'directeur_etudes')


class RoleCase(ScolariteCase):
    def setUp(self):
        super().setUp()
        self.institute.current_session = self.session
        self.institute.save()
        self.person = self.student.admission_student
        self.person.date_of_birth = BIRTH
        self.person.save()

    def enter(self, role):
        user = self.agent(f'compte_{role}', role)
        self.client.force_login(user)
        return user

    def form(self, **extra):
        return dict(dict(
            fiche_complete='1', nom='KONE', prenoms='SALI', date_naissance='2014-02-03', lieunaiss='ABOBO', idsexe='F',
            commune='ABOBO', quartier='CENTRE', etab_passe='EPP', classe_anterieure='CM2', moy_passee='6.5',
            statut_affecte='Affecté', regime='Non Boursier', idorphelin='NON', correspondant_type='PERE',
            telephonewh='0700000005', niveau_label='6ème', classe_indice='A', matricule='26CI0001'), **extra)

    def applicant(self, **extra):
        return AdmissionStudent.objects.create(**{**dict(
            name='Bamba Issa', fathers_name='P', mothers_name='M', email='b@x.test', gender='M',
            mobile_number='0700000004', guardian_mobile_number='0700000004', date_of_birth=date(2014, 1, 2),
            department_choice=self.department, choosen_department=self.department, paid=True), **extra})


class DerogationCannotBeBypassedTests(RoleCase):
    """Un redoublant ou un élève exclu ne monte de classe qu'avec une dérogation approuvée par une autre personne."""

    def setUp(self):
        super().setUp()
        self.next = AcademicSession.objects.create(year=self.session.year + 1, created_by=self.user)
        self.institute.current_session = self.next
        self.institute.save()
        self.fifth = Department.objects.create(name='5ème A', short_name='5A', code=501, institute=self.institute)
        self.enrollment(self.student)
        rules = PromotionRuleConfig.for_institute(self.institute)
        rules.allow_derogations = True
        rules.save()
        self.result = AnnualAcademicResult.objects.create(
            institute=self.institute, student=self.student, academic_session=self.session, level_code='6ème',
            mga=Decimal('6'), council_decision='redoublant', council_closed=True, validation_status='validated')

    def twin(self, **extra):
        names = self.person.name.split()
        return self.form(nom=names[-1], prenoms=' '.join(names[:-1]), date_naissance=BIRTH.isoformat(),
                         niveau_label='5ème', **extra)

    def reenroll(self, department):
        return self.client.post(url('reinscription_ancien_detail', self.student.pk), dict(
            target_department_id=department.pk, nom='KONE', prenoms='AWA', date_naissance=BIRTH.isoformat()))

    def ask(self, level='5ème'):
        self.client.post(url('reinscription_ancien_detail', self.student.pk), dict(
            action='request_derogation', derogation_level=level, derogation_reason='Décision de la direction'))
        return ReenrollmentDerogation.objects.latest('pk')

    def decide(self, row, action='approve_derogation'):
        return self.client.post(url('reinscription_admin'), dict(action=action, derogation_id=row.pk))

    def test_former_pupil_is_not_a_new_pupil(self):
        for role in ('secretaire', *STUDIES):
            with self.subTest(role=role):
                self.enter(role)
                response = self.client.post(url('inscription_complete'), self.twin())
                self.assertIn('Réinscrire', self.texts(response))
        self.assertEqual(Student._base_manager.filter(ac_session=self.next).count(), 0)

    def test_excluded_or_removed_pupil_is_recognised_too(self):
        Student._base_manager.filter(pk=self.student.pk).update(is_dropped=True)
        self.enter('secretaire')
        self.assertIn('Réinscrire', self.texts(self.client.post(url('inscription_complete'), self.twin())))

    def test_applicants_list_does_not_bypass_the_rule(self):
        self.enter('secretaire')
        person = self.applicant(name=self.person.name, date_of_birth=BIRTH, admitted=True,
                                department_choice=self.fifth, choosen_department=self.fifth)
        response = self.client.post(reverse('students:admission_confirmation'), dict(registrant_choice=[person.pk]))
        self.assertIn('Réinscrire', self.texts(response))
        self.assertFalse(Student._base_manager.filter(admission_student=person).exists())

    def test_file_import_does_not_bypass_the_rule(self):
        from .test_fichiers_echange import PUPILS, as_csv, pupil
        self.enter('directeur_etudes')
        names = self.person.name.split()
        line = pupil(surname=names[1], given=names[0], level='5EME')
        line[9:12] = ['4', '5', '2013']
        reply = self.client.post(url('fichiers_echange'), dict(
            onglet='eleves', action='preview', file=as_csv(PUPILS, line)))
        self.assertContains(reply, 'Réinscrire')

    def test_level_is_locked_after_reenrollment(self):
        self.enter('secretaire')
        self.reenroll(self.department)
        self.student.refresh_from_db()
        self.assertEqual(self.student.ac_session, self.next)
        change = dict(action='update_profile', student_id=self.student.pk, niveau_label='5ème', classe_indice='A')
        for login in (None, self.user):
            if login:
                self.client.force_login(login)
            self.assertIn('dérogation', self.texts(self.client.post(url('modif_inscription'), change)))
            self.person.refresh_from_db()
            self.assertEqual(self.person.choosen_department, self.department)
        # Changer d'indice dans le même niveau reste une correction ordinaire.
        self.client.post(url('modif_inscription'), dict(change, niveau_label='6ème', classe_indice='B'))
        self.person.refresh_from_db()
        self.assertTrue(self.person.choosen_department.name.startswith('6ème B'))
        # Une dérogation approuvée par la direction rouvre le niveau demandé, et lui seul.
        self.client.force_login(self.agent('greffe', 'secretaire'))
        row = self.ask()
        self.client.force_login(self.user)
        self.decide(row)
        self.client.post(url('modif_inscription'), change)
        self.person.refresh_from_db()
        self.assertEqual(self.person.choosen_department, self.fifth)

    def test_no_schooling_role_approves_a_derogation(self):
        self.enter('secretaire')
        row = self.ask()
        for role in ('secretaire', *STUDIES, 'educateur', 'informaticien'):
            with self.subTest(role=role):
                self.client.force_login(self.agent(f'autre_{role}', role))
                self.assertEqual(self.decide(row).status_code, 403)
        row.refresh_from_db()
        self.assertEqual(row.status, 'pending')

    def test_readmission_after_an_interruption(self):
        self.result.council_decision = 'interruption'
        self.result.save()
        self.enter('secretaire')
        self.assertIn('dérogation', self.texts(self.reenroll(self.department)))
        row = self.ask('6ème')
        self.assertIn('refusée', self.texts(self.reenroll(self.department)))
        self.client.force_login(self.user)
        self.decide(row)
        self.client.force_login(self.agent('greffe', 'secretaire'))
        self.assertIn('refusée', self.texts(self.reenroll(self.fifth)))
        self.reenroll(self.department)
        self.student.refresh_from_db()
        self.assertEqual(self.student.ac_session, self.next)

    def test_exclusion_is_never_lifted_by_a_derogation(self):
        self.result.council_decision = 'exclu'
        self.result.save()
        self.enter('secretaire')
        row = self.ask('6ème')
        self.client.force_login(self.user)
        self.decide(row)
        self.assertIn('exclu', self.texts(self.reenroll(self.department)))
        self.student.refresh_from_db()
        self.assertEqual(self.student.ac_session, self.session)


class SecretaryTests(RoleCase):
    def setUp(self):
        super().setUp()
        self.enter('secretaire')

    def test_applications_from_reception_to_the_class(self):
        person = self.applicant(paid=False)
        self.assertContains(self.client.get(reverse('students:all_applicants')), 'Bamba Issa')
        self.client.post(reverse('students:admit_student', args=[person.pk]))
        person.refresh_from_db()
        self.assertFalse(person.admitted, 'les frais ne sont pas réglés')
        self.client.post(reverse('students:mark_as_paid_or_unpaid'), dict(registrant_id=person.pk))
        self.client.post(reverse('students:admit_student', args=[person.pk]))
        self.client.post(reverse('students:admission_confirmation'), dict(registrant_choice=[person.pk]))
        pupil = Student.objects.get(admission_student=person)
        self.assertEqual(pupil.ac_session, self.session)
        # Une fois inscrit, le candidat ne se refuse plus : son dossier élève fait foi.
        self.assertEqual(self.client.post(reverse('students:reject_applicant', args=[person.pk])).status_code, 404)

    def test_other_school_stays_hidden(self):
        person = self.applicant(department_choice=self.foreign_department, choosen_department=self.foreign_department)
        self.assertEqual(self.client.get(reverse('students:admit_student', args=[person.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('students:update_student', args=[self.foreign.pk])).status_code, 404)
        self.assertEqual(self.client.post(url('modif_inscription'), dict(
            action='restore_enrollment', student_id=self.foreign.pk)).status_code, 404)
        page = self.client.get(url('print_document', 'certificat_scolarite'), {'student': self.foreign.pk})
        self.assertEqual(page.status_code, 400)

    def test_an_error_keeps_the_whole_form(self):
        self.client.post(url('inscription_complete'), self.form(telephonewh='12'))
        page = self.client.get(url('inscription_complete'))
        self.assertEqual(page.context['saisie']['prenoms'], 'SALI')
        self.assertContains(page, 'Votre saisie est conservée')
        self.assertIsNone(self.client.get(url('inscription_complete')).context['saisie'])
        self.client.post(url('inscription_complete'), self.form())
        self.assertTrue(Student.objects.filter(registration_number='26CI0001').exists())

    def test_certificates_without_any_mark(self):
        for kind in ('certificat_scolarite', 'attestation_frequentation', 'liste_classe', 'fiche_inscription'):
            with self.subTest(kind=kind):
                page = self.client.get(url('print_document', kind), {'student': self.student.pk})
                self.assertContains(page, self.person.name)
        for kind in ('bulletin', 'resultats_trimestriels', 'tableau_honneur', 'badges_personnel'):
            with self.subTest(kind=kind):
                self.assertEqual(self.client.get(url('print_document', kind), {'student': self.student.pk}).status_code, 403)
        self.assertContains(self.client.get(url('student_dossier', self.student.pk)), 'Certificat de scolarité')
        hub = self.client.get(url('impressions_hub'))
        self.assertContains(hub, 'Certificat de scolarité')
        self.assertNotContains(hub, 'Tableau d’honneur')

    def test_print_right_is_respected(self):
        self.client.force_login(self.agent('sans_impression', 'secretaire', allowed_modules=['inscription', 'impressions'],
                                           can_print=False))
        page = self.client.get(url('student_dossier', self.student.pk))
        self.assertNotContains(page, 'Certificat de scolarité')
        self.assertEqual(self.client.get(url('impressions_hub')).status_code, 403)

    def test_missing_birth_date_can_be_completed(self):
        self.person.date_of_birth = None
        self.person.save()
        row = self.enrollment(self.student)
        self.client.post(url('modif_inscription'), dict(
            action='update_profile', student_id=self.student.pk, date_naissance='2013-05-04', nom_complet='Koné  Awa Marie'))
        self.person.refresh_from_db()
        row.refresh_from_db()
        self.assertEqual((self.person.name, self.person.date_of_birth), ('KONÉ AWA MARIE', BIRTH))
        self.assertEqual((row.full_name, row.date_of_birth), ('KONÉ AWA MARIE', BIRTH))
        for value in ('2999-01-01', 'hier'):
            self.assertIn('naissance', self.texts(self.client.post(url('modif_inscription'), dict(
                action='update_profile', student_id=self.student.pk, date_naissance=value))))
        double = self.pupil('Autre')
        response = self.client.post(url('modif_inscription'), dict(
            action='update_profile', student_id=double.pk, date_naissance='2013-05-04', nom_complet='Awa Marie KONE'))
        self.assertIn('Un autre dossier', self.texts(response))

    def test_removed_pupil_comes_back(self):
        self.client.post(url('modif_inscription'), dict(action='drop_enrollment', student_id=self.student.pk))
        names = self.person.name.split()
        response = self.client.post(url('inscription_complete'), self.form(
            nom=names[0], prenoms=' '.join(names[1:]), date_naissance=BIRTH.isoformat()))
        self.assertIn('Rétablissez', self.texts(response))
        self.assertContains(self.client.get(url('modif_inscription')), 'Rétablir une inscription')
        limit = ClassCapacity.objects.create(department=self.department, ac_session=self.session, max_students=0)
        restore = dict(action='restore_enrollment', student_id=self.student.pk)
        self.assertIn('effectif', self.texts(self.client.post(url('modif_inscription'), restore)))
        limit.delete()
        self.client.post(url('modif_inscription'), restore)
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())

    def test_quick_grid_reports_errors_and_updates_the_yearly_file(self):
        row, second = self.enrollment(self.student, assigned_status='N'), self.pupil('Zoé Deux', matricule='DEUX2')
        response = self.client.post(url('edition_rapide_lv2_matricules'), {
            'action': 'save_bulk_profiles', 'student_ids': [self.student.pk, second.pk, 'x'],
            f'mat_{self.student.pk}': '26CI0009', f'lv2_{self.student.pk}': 'Espagnol', f'stat_{self.student.pk}': 'Affecté',
            f'mat_{second.pk}': '26CI0009'})
        self.assertIn('déjà attribué', self.texts(response))
        self.student.refresh_from_db()
        second.refresh_from_db()
        row.refresh_from_db()
        self.assertEqual((self.student.registration_number, second.registration_number), ('26CI0009', 'DEUX2'))
        self.assertEqual((self.student.extended_profile.lv2, row.assigned_status), ('Espagnol', 'Y'))
        response = self.client.post(url('edition_rapide_lv2_matricules'), {
            'action': 'save_bulk_profiles', 'student_ids': [second.pk], f'mat_{second.pk}': 'X' * 21})
        self.assertIn('invalide', self.texts(response))

    def test_transfer_sent_by_mistake_is_cancelled(self):
        self.client.post(url('transferts_eleves'), dict(
            action='create_transfer', student_id=self.student.pk, to_institute=self.other.pk))
        row = StudentTransferRequest.objects.get()
        cancel = dict(action='cancel', transfer_id=row.pk)
        # L'école d'accueil refuse ou accepte, elle n'annule pas la demande d'une autre école.
        self.client.force_login(self.agent('voisine', 'secretaire', self.other))
        self.assertEqual(self.client.post(url('transferts_eleves'), cancel).status_code, 404)
        self.client.force_login(self.agent('greffe', 'secretaire'))
        self.client.post(url('transferts_eleves'), cancel)
        row.refresh_from_db()
        self.assertEqual(row.status, 'rejected')
        self.assertContains(self.client.get(url('transferts_eleves')), 'Annulé')
        self.assertEqual(self.client.post(url('transferts_eleves'), cancel).status_code, 404)

    def test_direction_validates_a_submitted_file(self):
        row = self.enrollment(None, status='submitted')
        review = reverse('students:enrollment_admin_review', args=[row.pk])
        page = self.client.get(reverse('students:enrollment_detail', args=[row.pk]))
        self.assertContains(page, 'attend la validation de la direction')
        self.assertNotContains(page, review)
        self.assertEqual(self.client.post(review, dict(action='approve')).status_code, 403)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse('students:enrollment_detail', args=[row.pk])), review)

    def test_second_language_is_expected_from_the_class_name(self):
        fourth = Department.objects.create(name='4ème A', short_name='4A', code=404, institute=self.institute)
        pupil = self.pupil('Sans Langue', fourth)
        page = self.client.get(url('actualisation_eleves'))
        self.assertEqual(page.context['stats']['missing_lv2'], 1)
        self.assertNotContains(page, url('reinscription_ancien_detail', pupil.pk))


class StudiesTests(RoleCase):
    """« Directeur des études » et « Directeur des études / Censeur » désignent le même travail."""

    maxDiff = None

    def test_same_pages_for_both_labels(self):
        pages = [
            reverse('students:all_applicants'), reverse('students:admitted_student_list'), url('student_dossier', self.student.pk),
            url('conseils_classe'), url('conseil_classe') + f'?classe={self.department.pk}:&trimestre=1', url('modif_inscription'),
            url('rapports_officiels'), url('seances'), url('timetable_hub'), url('desps'), url('impressions_hub'),
            url('daily_attendance'), url('attendance_report'), url('notes_hub'), url('cartes'),
            url('convocation_pdf', self.student.pk), reverse('students:update_student', args=[self.student.pk])]
        codes = {}
        for role in STUDIES:
            self.enter(role)
            codes[role] = [(page, self.client.get(page).status_code) for page in pages]
        self.assertEqual(*codes.values())
        self.assertEqual([row for row in codes['directeur_etudes'] if row[1] not in (200, 302)], [])

    def test_both_record_a_sanction_only_the_studies_director_signs(self):
        for role in STUDIES:
            with self.subTest(role=role):
                self.enter(role)
                self.client.post(url('student_dossier', self.student.pk), dict(
                    action='sanction', day=timezone.localdate(), kind='warning', reason=f'Retards {role}'))
                self.assertTrue(StudentSanction.objects.filter(reason=f'Retards {role}').exists())
                page = self.client.get(url('conseil_classe'), {'classe': f'{self.department.pk}:', 'trimestre': '1'})
                self.assertEqual(page.context['may_sign'], role == 'directeur_etudes')

    def test_membership_role_counts_not_the_account_label(self):
        user = self.agent('nommee', 'teacher')
        UserSchoolMembership.objects.create(user=user, institute=self.institute, role='academic_officer')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('students:all_applicants')).status_code, 200)


class EducatorTests(RoleCase):
    def test_parents_are_summoned_from_the_file(self):
        for role in ('educateur', 'educator'):
            with self.subTest(role=role):
                self.enter(role)
                page = self.client.get(url('student_dossier', self.student.pk))
                self.assertContains(page, 'Convoquer les parents')
                self.assertNotContains(page, 'id="notes"')
                pdf = self.client.get(url('convocation_pdf', self.student.pk), dict(
                    jour=(timezone.localdate() + timedelta(days=2)).isoformat(), heure='08:30', motif='Retards'))
                self.assertEqual((pdf.status_code, pdf['Content-Type']), (200, 'application/pdf'))
                self.assertEqual(self.client.get(url('convocation_pdf', self.foreign.pk)).status_code, 404)
                # La fiche de suivi porte des moyennes : elle reste fermée.
                self.assertEqual(self.client.get(url('suivi_eleve', self.student.pk)).status_code, 403)

    def test_no_file_edition(self):
        self.enter('educateur')
        for page in (reverse('students:update_student', args=[self.student.pk]), reverse('students:all_applicants'),
                     url('modif_inscription'), url('impressions_hub')):
            self.assertEqual(self.client.get(page).status_code, 403, page)


class TechnicianTests(RoleCase):
    def test_configuration_without_people_files(self):
        self.enter('informaticien')
        for name in ('configuration', 'pointeuses', 'codes_inconnus', 'desps'):
            self.assertEqual(self.client.get(url(name)).status_code, 200, name)
        for name in ('payroll', 'user_access', 'user_privileges', 'impressions_hub', 'notes_hub', 'modif_inscription'):
            self.assertEqual(self.client.get(url(name)).status_code, 403, name)
        self.assertEqual(self.client.get(url('convocation_pdf', self.student.pk)).status_code, 403)
