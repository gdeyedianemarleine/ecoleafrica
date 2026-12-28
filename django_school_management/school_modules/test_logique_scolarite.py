"""Règles métier et onglets : inscriptions, réinscriptions, comptes, statistiques, SMS et photos."""
from decimal import Decimal

from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester
from django_school_management.result.models import Result
from django_school_management.students.models import AdmissionStudent, Enrollment, Student

from .models import (
    AnnualAcademicResult, ClassCapacity, PromotionRuleConfig, ReenrollmentAuditLog, ReenrollmentDerogation,
    SMSMessage, StudentExtendedProfile, StudentTransferRequest, UserMenuPermission, UserSchoolMembership,
)
from .services_reinscription import (
    ReenrollmentRuleError, class_headcount, compute_and_sync_annual_results, evaluate_student_reenrollment,
    execute_reenrollment,
)
from .test_modules_ecole import SchoolCase, url


class ScolariteCase(SchoolCase):
    def pupil(self, name, department=None, session=None, **extra):
        department = department or self.department
        person = AdmissionStudent.objects.create(
            name=name, fathers_name='P', mothers_name='M', email=f'{name.lower().replace(" ", ".")}@x.test',
            mobile_number='0700000003', guardian_mobile_number='0700000003', gender='M',
            department_choice=department, choosen_department=department, admitted=True, paid=True)
        batch, _ = Batch.objects.get_or_create(year=session or self.session, department=department,
                                               defaults={'number': department.code})
        return Student.objects.create(
            admission_student=person, registration_number=extra.pop('matricule', None), semester=self.semester,
            ac_session=session or self.session, batch=batch, guardian_mobile='0700000003', **extra)

    def enrollment(self, student=None, **extra):
        values = dict(institute=self.institute, student=student, status='approved', academic_session=self.session,
                      department=self.department, level='6eme', full_name='Koné Awa', gender='F',
                      mobile_number='0700000002', created_by=self.user)
        return Enrollment.objects.create(**{**values, **extra})

    def texts(self, response):
        return ' '.join(str(m) for m in get_messages(response.wsgi_request))


class ReenrollmentRulesTests(ScolariteCase):
    def setUp(self):
        super().setUp()
        self.next = AcademicSession.objects.create(year=2026, created_by=self.user)
        self.institute.current_session = self.next
        self.institute.save()
        self.fifth = Department.objects.create(name='5ème A', short_name='5A', code=501, institute=self.institute)
        self.sixth = self.enrollment(self.student)
        self.config = PromotionRuleConfig.for_institute(self.institute)

    def result(self, student=None, **extra):
        values = dict(institute=self.institute, student=student or self.student, academic_session=self.session,
                      level_code='6ème', mga=Decimal('12'), avg_t1=Decimal('12'), avg_t2=Decimal('12'),
                      avg_t3=Decimal('12'), council_decision='admis', council_closed=True,
                      validation_status='validated')
        return AnnualAcademicResult.objects.create(**{**values, **extra})

    def mark(self, value, terms=(1, 2, 3), student=None):
        for number in terms:
            term, _ = Semester.objects.get_or_create(number=number, defaults={'created_by': self.user})
            Result.objects.create(student=student or self.student, semester=term, subject=self.subject,
                                  theory_marks=value)

    def evaluate(self):
        return evaluate_student_reenrollment(self.student, self.institute, self.next, self.session)

    def test_capacity_page_does_not_bypass_reenrollment(self):
        response = self.client.post(url('class_capacity'), dict(
            action='reinscrire', student_id=self.student.pk, ac_session=self.next.pk, semester=self.semester.pk))
        self.assertRedirects(response, url('reinscription_ancien_detail', self.student.pk))
        self.student.refresh_from_db()
        self.assertEqual(self.student.ac_session, self.session)
        second = Semester.objects.create(number=2, created_by=self.user)
        self.client.post(url('class_capacity'), dict(action='reinscrire', student_id=self.student.pk, semester=second.pk))
        self.student.refresh_from_db()
        self.assertEqual((self.student.semester, self.student.ac_session), (second, self.session))
        for data in (dict(student_id='abc'), dict(student_id=self.student.pk, semester='x'),
                     dict(student_id=self.foreign.pk, semester=second.pk)):
            self.assertEqual(self.client.post(url('class_capacity'), dict(data, action='reinscrire')).status_code, 404)

    def test_dropped_pupils_free_their_place(self):
        ClassCapacity.objects.create(department=self.fifth, ac_session=self.next, max_students=1)
        gone = self.pupil('Parti', self.fifth, self.next, is_dropped=True)
        self.enrollment(gone, department=self.fifth, academic_session=self.next)
        self.assertEqual(class_headcount(self.fifth, self.next), 0)
        self.result()
        self.assertTrue(self.evaluate().can_reenroll)
        self.enrollment(None, department=self.fifth, academic_session=self.next)
        # Une nouvelle classe reste possible, mais la classe pleine est toujours refusée.
        self.assertTrue(self.evaluate().can_reenroll)
        self.assertIn('complètes', ' '.join(self.evaluate().warnings))
        with self.assertRaises(ReenrollmentRuleError) as caught:
            execute_reenrollment(self.student, self.institute, self.fifth, self.user, '', self.next, self.session)
        self.assertEqual(caught.exception.code, 'CLASS_CAPACITY_FULL')

    def test_web_refusal_is_logged(self):
        self.result(mga=Decimal('6'), council_decision='redoublant')
        response = self.client.post(url('reinscription_ancien_detail', self.student.pk), dict(
            target_department_id=self.fifth.pk, nom='KONE', prenoms='AWA'))
        self.assertIn('refusée', self.texts(response))
        self.assertEqual(ReenrollmentAuditLog.objects.get(student=self.student).outcome, 'refused')
        self.assertFalse(Enrollment.objects.filter(academic_session=self.next).exists())

    def test_sync_keeps_official_results(self):
        self.mark(15)
        row = self.result(mga=Decimal('9'), council_decision='redoublant', validation_status='corrected', version=2)
        compute_and_sync_annual_results(self.institute, self.session, self.user, publish=True)
        row.refresh_from_db()
        self.assertEqual((row.mga, row.validation_status, row.council_decision), (Decimal('9'), 'corrected', 'redoublant'))
        AnnualAcademicResult.objects.filter(pk=row.pk).update(validation_status='validated')
        compute_and_sync_annual_results(self.institute, self.session, self.user, publish=False)
        row.refresh_from_db()
        self.assertEqual((row.mga, row.validation_status), (Decimal('9'), 'validated'))

    def test_sync_never_readmits_an_excluded_pupil(self):
        self.mark(15)
        row = self.result(council_decision='exclu')
        compute_and_sync_annual_results(self.institute, self.session, self.user, publish=True)
        row.refresh_from_db()
        # Un résultat validé n'est plus jamais recalculé.
        self.assertEqual((row.mga, row.council_decision), (Decimal('12'), 'exclu'))
        AnnualAcademicResult.objects.filter(pk=row.pk).update(validation_status='draft', council_closed=False)
        compute_and_sync_annual_results(self.institute, self.session, self.user, publish=True)
        row.refresh_from_db()
        self.assertEqual((row.mga, row.council_decision), (Decimal('15'), 'exclu'))
        self.assertEqual(self.evaluate().blocking_code, 'STUDENT_EXCLUDED')

    def test_sync_keeps_a_hand_entered_average_without_marks(self):
        row = self.result()
        compute_and_sync_annual_results(self.institute, self.session, self.user, publish=True)
        row.refresh_from_db()
        self.assertEqual((row.mga, row.validation_status), (Decimal('12'), 'validated'))

    def test_incomplete_year_is_not_published(self):
        self.mark(15, terms=(1,))
        compute_and_sync_annual_results(self.institute, self.session, self.user, publish=True)
        row = AnnualAcademicResult.objects.get(student=self.student)
        self.assertEqual((row.validation_status, row.council_closed, row.annual_rank), ('incomplete', False, None))
        self.assertEqual(self.evaluate().blocking_code, 'RESULTS_INCOMPLETE')
        self.mark(15, terms=(2, 3))
        compute_and_sync_annual_results(self.institute, self.session, self.user, publish=True)
        self.assertTrue(self.evaluate().can_reenroll)

    def test_equal_averages_share_the_rank(self):
        twin = self.pupil('Jumeau')
        self.mark(15)
        self.mark(15, student=twin)
        response = self.client.post(url('reinscription_admin'), dict(
            action='sync_results', session_id=self.session.pk, auto_publish='on'))
        self.assertIn('2 résultat(s)', self.texts(response))
        self.assertEqual(set(AnnualAcademicResult.objects.values_list('annual_rank', flat=True)), {1})

    def test_rules_follow_the_role_in_the_selected_school(self):
        clerk = self.agent('double', 'admin', self.other)
        clerk.is_staff = True
        clerk.save()
        UserSchoolMembership.objects.create(user=clerk, institute=self.institute, role='secretaire', is_active=True)
        derogation = ReenrollmentDerogation.objects.create(
            institute=self.institute, student=self.student, from_session=self.session, to_session=self.next,
            from_level='6ème', requested_level='5ème', reason='R', official_reference='PV')
        self.client.force_login(clerk)
        session = self.client.session
        session['selected_school_id'] = self.institute.pk
        session.save()
        page = self.client.get(url('reinscription_admin'))
        self.assertEqual(page.context['space'].school, self.institute)
        self.assertFalse(page.context['can_approve_derogation'])
        for data in (dict(action='save_config', passing_threshold='1', allow_derogations='on'),
                     dict(action='approve_derogation', derogation_id=derogation.pk)):
            self.assertEqual(self.client.post(url('reinscription_admin'), data).status_code, 403)
        derogation.refresh_from_db()
        self.assertEqual(derogation.status, 'pending')

    def test_derogation_is_decided_once(self):
        row = ReenrollmentDerogation.objects.create(
            institute=self.institute, student=self.student, from_session=self.session, to_session=self.next,
            from_level='6ème', requested_level='5ème', reason='R', official_reference='PV', status='rejected')
        self.client.post(url('reinscription_admin'), dict(action='approve_derogation', derogation_id=row.pk))
        row.refresh_from_db()
        self.assertEqual(row.status, 'rejected')

    def test_derogation_request_is_validated(self):
        self.config.allow_derogations = True
        self.config.save()
        page = url('reinscription_ancien_detail', self.student.pk)
        data = dict(action='request_derogation', derogation_level='5ème', derogation_reason='Motif')
        for bad in (dict(derogation_level='9ème'), dict(official_reference='x' * 121),
                    dict(supporting_document=SimpleUploadedFile('a.exe', b'MZ')),
                    dict(supporting_document=SimpleUploadedFile('a.pdf', b'0' * (5 * 1024 * 1024 + 1)))):
            self.client.post(page, {**data, **bad})
            self.assertFalse(ReenrollmentDerogation.objects.exists())
        self.client.post(page, data)
        self.assertEqual(ReenrollmentDerogation.objects.get().requested_level, '5ème')

    def test_invalid_identifiers_and_choices(self):
        page = url('reinscription_admin')
        for data in (dict(action='upsert_result', student_id='abc'), dict(action='sync_results', session_id='abc'),
                     dict(action='upsert_result', student_id=self.student.pk, session_id='x'),
                     dict(action='approve_derogation', derogation_id='²')):
            self.assertEqual(self.client.post(page, data).status_code, 404, data)
        base = dict(action='upsert_result', student_id=self.student.pk, session_id=self.session.pk, mga='12')
        for bad in (dict(level_code='Zème'), dict(council_decision='x'), dict(validation_status='x'),
                    dict(oriented_level='x')):
            self.client.post(page, {**base, **bad})
            self.assertFalse(AnnualAcademicResult.objects.exists(), bad)
        self.client.post(page, dict(base, annual_rank='9' * 30))
        self.assertIsNone(AnnualAcademicResult.objects.get().annual_rank)

    def test_collective_rejects_forged_values(self):
        self.result()
        page = url('reinscription_collective')
        self.assertEqual(self.client.get(page, {'previous_department': '²'}).status_code, 200)
        key = self.student.pk
        base = {'action': 'execute_collective', 'student_ids': [key, '²']}
        for extra in ({f'target_dept_{key}': 'abc'},
                      {f'target_dept_{key}': self.fifth.pk, f'target_indice_{key}': 'INCONNU'}):
            report = self.client.post(page, {**base, **extra}).context['execution_report']
            self.assertEqual((len(report['succeeded']), len(report['refused'])), (0, 1))
        report = self.client.post(page, {**base, f'target_dept_{key}': self.fifth.pk}).context['execution_report']
        self.assertEqual(len(report['succeeded']), 1)


class EnrollmentRulesTests(ScolariteCase):
    data = {'nom': 'YAO', 'prenoms': 'ADA', 'niveau_label': '6ème A', 'telephonewh': '0102030405',
            'idsexe': 'F', 'date_naissance': '2012-02-01'}

    def enrol(self, **extra):
        response = self.client.post(url('inscription_complete'), {**self.data, **extra})
        return self.texts(response)

    def test_same_pupil_is_not_enrolled_twice(self):
        self.enrol(matricule='A1')
        self.assertIn('déjà inscrit', self.enrol(matricule='A2'))
        self.assertEqual(Student.objects.filter(admission_student__name='YAO ADA').count(), 1)
        self.enrol(matricule='A3', date_naissance='2013-02-01')
        self.assertEqual(Student.objects.filter(admission_student__name='YAO ADA').count(), 2)

    def test_matricule_is_unique_whatever_the_case(self):
        Student.objects.filter(pk=self.student.pk).update(registration_number='mat00z')
        self.assertIn('déjà attribué', self.enrol(matricule='MAT00Z'))
        other = self.pupil('Autre')
        self.client.post(url('modif_inscription'), dict(action='update_profile', student_id=other.pk, matricule='MAT00Z'))
        other.refresh_from_db()
        self.assertIsNone(other.registration_number)

    def test_pending_file_keeps_its_matricule(self):
        draft = self.enrollment(None, status='draft', matricule='AFF100', full_name='YAO ADA')
        self.assertIn('dossier existe déjà', self.enrol(matricule='aff100'))
        draft.status = 'rejected'
        draft.save()
        self.enrol(matricule='AFF100')
        self.assertTrue(Student.objects.filter(registration_number='AFF100').exists())
        # Le dossier d'une autre école n'est ni bloquant ni révélé.
        self.enrollment(None, status='draft', matricule='AFF200', institute=self.other, department=self.foreign_department)
        self.enrol(matricule='AFF200', nom='ZADI')
        self.assertTrue(Student.objects.filter(registration_number='AFF200').exists())

    def test_correction_updates_the_annual_file(self):
        from .fee_rules import billing_students, student_terms
        row = self.enrollment(self.student, assigned_status='Y')
        old = self.enrollment(self.student, assigned_status='Y', academic_session=AcademicSession.objects.create(year=2020))
        fifth = Department.objects.create(name='5ème', short_name='5', code=500, institute=self.institute)
        self.client.post(url('modif_inscription'), dict(
            action='update_profile', student_id=self.student.pk, niveau_label='5ème', statut_affecte='Non Affecté'))
        row.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual((row.department, row.level, row.assigned_status), (fifth, '5eme', 'N'))
        self.assertEqual((old.department, old.assigned_status), (self.department, 'Y'))
        pupil = billing_students(Student.objects.filter(pk=self.student.pk)).get()
        self.assertEqual(student_terms(pupil), ('5eme', 'unassigned'))

    def test_transfer_and_distribution_inputs(self):
        page = url('transferts_eleves')
        for data in (dict(action='create_transfer', student_id='abc', to_institute=self.other.pk),
                     dict(action='create_transfer', student_id=self.student.pk, to_institute='abc'),
                     dict(action='approve', transfer_id='abc')):
            self.assertEqual(self.client.post(page, data).status_code, 404)
        self.assertFalse(StudentTransferRequest.objects.exists())
        page = url('repartition_auto')
        self.assertEqual(self.client.get(page, {'department': 'abc'}).status_code, 200)
        self.assertIn('Choisissez', self.texts(self.client.post(page, dict(department='abc'))))
        # Une seule classe ouverte : rien à répartir, et aucune classe créée.
        response = self.client.post(page, dict(department=self.department.pk, num_classes=3))
        self.assertIn('deux classes', self.texts(response))
        self.assertFalse(StudentExtendedProfile.objects.filter(student=self.student).exclude(classe_indice='').exists())

    def test_current_year_only(self):
        self.institute.current_session = self.session
        self.institute.save()
        self.pupil('Ancien Parti', session=AcademicSession.objects.create(year=2020))
        self.assertEqual(self.client.get(url('photos_hub')).context['total_count'], 1)
        self.assertEqual(self.client.get(url('actualisation_eleves')).context['stats']['total'], 1)
        self.assertNotContains(self.client.get(url('transferts_eleves')), 'Ancien Parti')


class AccountRulesTests(ScolariteCase):
    def reset(self, user):
        response = self.client.post(url('password_activation'), dict(
            user_id=getattr(user, 'pk', user), new_password='Nv7!mangue-bleue', confirm_password='Nv7!mangue-bleue'))
        if hasattr(user, 'pk'):
            user.refresh_from_db()
            return response.status_code, user.check_password('Nv7!mangue-bleue')
        return response.status_code

    def test_direction_and_shared_accounts_are_protected(self):
        boss = self.agent('fondateur', 'fondateur')
        promoted = self.agent('promu')
        UserSchoolMembership.objects.create(user=promoted, institute=self.institute, role='director', is_active=True)
        shared = self.agent('partage')
        UserSchoolMembership.objects.create(user=shared, institute=self.other, role='director', is_active=True)
        listed = self.client.get(url('password_activation')).context['users']
        for user in (boss, promoted, shared):
            self.assertEqual(self.reset(user), (404, False), user)
            self.assertNotIn(user, listed)
        self.assertEqual(self.reset(self.agent('simple')), (302, True))
        self.assertEqual(self.reset(self.agent('externe', school=self.other)), (404, False))
        self.assertEqual(self.reset('abc'), 404)
        self.assertIn(self.user, listed)
        self.assertEqual(self.reset(self.user), (302, True))

    def test_school_name_is_required(self):
        for name in (' ', 'x' * 500):
            self.client.post(url('institute_info'), dict(name=name))
            self.institute.refresh_from_db()
            self.assertEqual(self.institute.name, 'Groupe Scolaire Excellence QA')

    def test_conduct_setting_stays_on_the_site(self):
        page = url('toggle_conduite_moyenne')
        self.assertRedirects(self.client.post(page, dict(next='https://evil.test/')), url('parametrage_hub'))
        self.assertRedirects(self.client.post(page, dict(next=url('notes_hub'))), url('notes_hub'))


class OngletsTests(ScolariteCase):
    def assertTabs(self, page, expected, active):
        import re
        html = page.content.decode()
        tabs = re.findall(r'role="tab" id="onglet-([\w-]+)"[^>]*?aria-controls="([\w-]+)" aria-selected="(\w+)"', html)
        self.assertEqual([tab[0] for tab in tabs], expected)
        self.assertEqual([tab[0] for tab in tabs if tab[2] == 'true'], [active])
        for key, panel, selected in tabs:
            tag = re.search(rf'<div id="{panel}"[^>]*>', html).group(0)
            self.assertIn(f'role="tabpanel" aria-labelledby="onglet-{key}"', tag)
            self.assertEqual(tag.endswith(' hidden>'), selected == 'false', key)

    def test_sms_tabs_follow_the_workflow(self):
        order, page = ['preparer', 'pending', 'sent', 'inbox'], url('sms_hub')
        for query, active in (({}, 'preparer'), ({'tab': 'inbox'}, 'inbox'), ({'tab': 'zzz'}, 'preparer'),
                              ({'start': '2025-01-01'}, 'sent')):
            self.assertTabs(self.client.get(page, query), order, active)
        response = self.client.post(page, dict(action='send_sms', recipient_phone='0700000001', body='Bonjour'))
        self.assertRedirects(response, page + '?tab=pending')
        self.assertRedirects(self.client.post(page, dict(action='send_sms', body='x')), page + '?tab=preparer')
        self.assertTabs(self.client.post(page, dict(action='calculate_size', sample_text='abc')), order, 'preparer')
        for anchor in ('sms-compose-card', 'sms-history-card'):
            self.assertContains(self.client.get(page), f'id="{anchor}"', count=1)

    def test_bulk_sms_category_and_empty_file(self):
        def send(content, **extra):
            return self.client.post(url('sms_hub'), dict(
                action='send_bulk_csv', csv_file=SimpleUploadedFile('a.csv', content.encode()), **extra))
        self.assertRedirects(send('nom;numero\nA;1\n'), url('sms_hub') + '?tab=preparer')
        self.assertRedirects(send('nom;telephone;message\nA;0700000001;Solde\n', category='relance'),
                             url('sms_hub') + '?tab=pending')
        self.assertEqual(SMSMessage.objects.get().category, 'relance')

    def test_photo_tabs_survive_actions(self):
        page, order = url('photos_hub'), ['without-photo', 'with-photo']
        self.assertTabs(self.client.get(page), order, 'without-photo')
        self.assertTabs(self.client.get(page, {'tab': 'with-photo', 'q': 'Awa'}), order, 'with-photo')
        response = self.client.post(page, dict(action='delete_photo', student_id=self.student.pk, tab='with-photo', q='Awa'))
        self.assertRedirects(response, page + '?tab=with-photo&q=Awa')
        for action in ('upload_photo', 'delete_photo'):
            self.assertEqual(self.client.post(page, dict(action=action, student_id='abc')).status_code, 404)

    def test_statistics_navigation(self):
        page = self.client.get(url('statistiques_hub'), {'tab': 'lv2'})
        self.assertContains(page, 'href="?tab=lv2" class="drena-tab-link is-active" aria-current="page"')
        self.assertContains(page, 'aria-current="page"><', count=0)
        self.assertTemplateUsed(self.client.get(url('statistiques_hub'), {'tab': 'inconnu'}), 'school_modules/effectifs.html')

    def test_each_tile_has_one_home(self):
        settings, others = (self.client.get(url(name)) for name in ('parametrage_hub', 'autres_actions_hub'))
        tile = 'href="{}" class="epa-quick-tile'
        both = {name: [page.content.decode().count(tile.format(url(name))) for page in (settings, others)] for name in (
            'configuration', 'grade_deadlines', 'teacher_deadlines', 'subject_coefficients', 'fee_config', 'user_access',
            'user_privileges', 'permission_matrix', 'password_activation', 'login_history', 'parametrage_hub',
            'staff_attendance', 'profs_hub', 'statistiques_hub', 'edition_rapide_lv2_matricules',
            'diagnostic_images_pdf', 'fiche_preparametrage', 'remontee_desps', 'impressions_hub', 'archives_hub')}
        for name, counts in both.items():
            self.assertEqual(sum(counts), 1, (name, counts))

    def test_tiles_follow_rights(self):
        for key in ('droits', 'coefficients', 'photos'):
            UserMenuPermission.objects.create(user=self.user, institute=self.institute, menu_item=key, granted=False)
        page = self.client.get(url('parametrage_hub'))
        tile = 'href="{}" class="epa-quick-tile'
        for name in ('user_access', 'user_privileges', 'permission_matrix', 'subject_coefficients'):
            self.assertNotContains(page, tile.format(url(name)))
            self.assertEqual(self.client.get(url(name)).status_code, 403, name)
        self.assertContains(page, tile.format(url('login_history')))
        page = self.client.get(url('autres_actions_hub'))
        self.assertNotContains(page, tile.format(url('diagnostic_images_pdf')))
