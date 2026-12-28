"""
Suite de tests automatisés pour le système intelligent, automatique et sécurisé
de réinscription des anciens élèves (ÉCOLE PRO AFRICA).
"""

from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import (
    AnnualAcademicResult,
    ClassCapacity,
    PromotionRuleConfig,
    ReenrollmentAuditLog,
    ReenrollmentDerogation,
    StudentTransferRequest,
)
from django_school_management.school_modules.services_reinscription import (
    ReenrollmentRuleError,
    evaluate_student_reenrollment,
    execute_reenrollment,
    preview_collective_reenrollment,
)
from django_school_management.students.models import AdmissionStudent, Enrollment, Student

User = get_user_model()


class SmartReenrollmentTests(TestCase):
    """Couvre toutes les règles métier, 17 situations particulières, sécurité API, dérogations et réinscription collective."""

    def setUp(self):
        # Administrateur d'école NON-superuser (espaces cloisonnés)
        self.admin = User.objects.create_user(
            username='directeur_test',
            email='directeur@ecolepro.ci',
            password='Password123!',
            is_staff=True,
            approval_status='a',
            requested_role='admin',
        )
        self.session_prev = AcademicSession.objects.create(year=2025)
        self.session_curr = AcademicSession.objects.create(year=2026)

        self.school_a = InstituteProfile.objects.create(
            name='Collège Moderne Test A',
            country='CI',
            active=True,
            current_session=self.session_curr,
            created_by=self.admin,
        )
        self.admin.institute = self.school_a
        self.admin.save(update_fields=['institute'])
        self.school_b = InstituteProfile.objects.create(
            name='Collège Moderne Test B',
            country='CI',
            active=False,
            current_session=self.session_curr,
            created_by=self.admin,
        )

        self.semester = Semester.objects.create(number=1)

        # Départements / classes de l'école A
        self.dept_cp1 = Department.objects.create(name='CP1', short_name='CP1', code=101, institute=self.school_a)
        self.dept_cp2 = Department.objects.create(name='CP2', short_name='CP2', code=102, institute=self.school_a)
        self.dept_cm2 = Department.objects.create(name='CM2', short_name='CM2', code=106, institute=self.school_a)
        self.dept_6e = Department.objects.create(name='6ème', short_name='6E', code=201, institute=self.school_a)
        self.dept_5e = Department.objects.create(name='5ème', short_name='5E', code=202, institute=self.school_a)
        self.dept_3e = Department.objects.create(name='3ème', short_name='3E', code=204, institute=self.school_a)
        self.dept_2nde = Department.objects.create(name='2nde C', short_name='2C', code=301, institute=self.school_a)
        self.dept_tle = Department.objects.create(name='Terminale D', short_name='TD', code=303, institute=self.school_a)

        # Département de l'école B
        self.dept_b_6e = Department.objects.create(name='6ème B', short_name='6EB', code=401, institute=self.school_b)

        self.config = PromotionRuleConfig.for_institute(self.school_a)

        self.client.force_login(self.admin)
        self.api_client = APIClient()
        self.api_client.force_authenticate(user=self.admin)

    def test_configured_class_controls_reenrollment(self):
        from .models import SchoolConfiguration, StudentExtendedProfile
        SchoolConfiguration.objects.create(institute=self.school_a, enseignement='general',
                                           nommage='lettres', plan={'5ème': 1})
        target = Department.objects.create(name='5ème A', short_name='5A', code=502, institute=self.school_a)
        student, _ = self._make_student('TEST PLAN', self.dept_6e)
        self._make_annual_result(student)
        ev = evaluate_student_reenrollment(student, self.school_a, self.session_curr, self.session_prev)
        # Le plan ne limite plus les classes proposées : l'indice est choisi librement.
        self.assertEqual([cap['department'] for cap in ev.compatible_departments], [self.dept_5e, target])
        self.assertEqual(ev.niveaux_ouvrables, ['5ème'])
        execute_reenrollment(student, self.school_a, target, self.admin, 'Z', self.session_curr, self.session_prev)
        profile = StudentExtendedProfile.objects.get(student=student)
        self.assertEqual((profile.niveau_label, profile.classe_indice), ('5ème', 'A'))

    def test_new_class_opens_at_reenrollment(self):
        student, _ = self._make_student('NOUVELLE CLASSE', self.dept_6e)
        self._make_annual_result(student)
        args = self.school_a, None, self.admin, '', self.session_curr, self.session_prev
        with self.assertRaises(ReenrollmentRuleError) as caught:
            execute_reenrollment(student, *args, classe=('3ème', 'B'))
        self.assertEqual(caught.exception.code, 'INCOMPATIBLE_LEVEL')
        self.assertFalse(Department.objects.filter(name='3ème B').exists())
        enrollment, _, _ = execute_reenrollment(student, *args, classe=('5ème', 'B'))
        self.assertEqual((enrollment.department.name, enrollment.department.institute), ('5ème B', self.school_a))
        student.refresh_from_db()
        self.assertEqual((student.batch.department, student.batch.year), (enrollment.department, self.session_curr))

    def _make_student(self, name, dept, session=None, institute=None, enrollment_status='approved', level_code='6eme'):
        session = session or self.session_prev
        institute = institute or self.school_a
        adm = AdmissionStudent.objects.create(
            name=name,
            email=f"{name.lower().replace(' ', '_')}@test.ci",
            mobile_number='0701020304',
            choosen_department=dept,
            department_choice=dept,
            admitted=True,
        )
        batch, _ = Batch.objects.get_or_create(
            year=session,
            department=dept,
            defaults={'number': dept.code},
        )
        student = Student.objects.create(
            admission_student=adm,
            ac_session=session,
            semester=self.semester,
            batch=batch,
            registration_number=f"MAT-{adm.pk:04d}",
            temporary_id=f"ID-{adm.pk:04d}",
        )
        enr = None
        if enrollment_status:
            enr = Enrollment.objects.create(
                institute=institute,
                student=student,
                admission_student=adm,
                enrollment_type='new',
                status=enrollment_status,
                academic_session=session,
                department=dept,
                level=level_code,
                full_name=name,
                gender='M',
                mobile_number='0701020304',
                created_by=self.admin,
            )
        return student, enr

    def _make_annual_result(self, student, level_code='6ème', mga=Decimal('12.50'), **kwargs):
        defaults = {
            'institute': self.school_a,
            'student': student,
            'academic_session': self.session_prev,
            'level_code': level_code,
            'classe_label': f'{level_code} 1',
            'avg_t1': mga,
            'avg_t2': mga,
            'avg_t3': mga,
            'mga': mga,
            'annual_rank': 5,
            'class_size': 40,
            'council_decision': (
                AnnualAcademicResult.DECISION_ADMIS
                if (mga is not None and mga >= Decimal('10.00'))
                else AnnualAcademicResult.DECISION_REDOUBLANT
            ),
            'council_closed': True,
            'validation_status': AnnualAcademicResult.STATUS_VALIDATED,
        }
        defaults.update(kwargs)
        return AnnualAcademicResult.objects.create(**defaults)

    # ── 1. RÈGLES FONDAMENTALES (MGA >= 10 ADMIS / MGA < 10 REDOUBLANT) ──

    def test_admis_mga_ge_10_promotes_to_next_level_and_reuses_student(self):
        student, _ = self._make_student('KOUASSI JEAN', self.dept_6e)
        self._make_annual_result(student, level_code='6ème', mga=Decimal('13.45'))
        count_before = Student._base_manager.count()

        ev = evaluate_student_reenrollment(student, self.school_a, self.session_curr, self.session_prev)
        self.assertTrue(ev.can_reenroll)
        self.assertEqual(ev.status_badge, 'ADMIS')
        self.assertEqual(ev.authorized_level, '5ème')

        new_enr, audit, _ = execute_reenrollment(
            student=student,
            institute=self.school_a,
            target_department=self.dept_5e,
            user=self.admin,
            classe_indice='A',
            target_session=self.session_curr,
            previous_session=self.session_prev,
        )
        # Ne jamais créer un second Student
        self.assertEqual(Student._base_manager.count(), count_before)
        self.assertEqual(new_enr.student_id, student.pk)
        self.assertEqual(new_enr.enrollment_type, 're')
        self.assertEqual(new_enr.department_id, self.dept_5e.pk)
        self.assertEqual(audit.outcome, ReenrollmentAuditLog.OUTCOME_APPROVED)
        self.assertEqual(audit.mga_used, Decimal('13.45'))

    def test_redoublant_mga_lt_10_refuses_higher_level_and_allows_same_level(self):
        student, _ = self._make_student('YAO PAUL', self.dept_6e)
        self._make_annual_result(student, level_code='6ème', mga=Decimal('8.75'))

        ev = evaluate_student_reenrollment(student, self.school_a, self.session_curr, self.session_prev)
        self.assertTrue(ev.can_reenroll)
        self.assertEqual(ev.status_badge, 'REDOUBLANT')
        self.assertEqual(ev.authorized_level, '6ème')

        # Tentative illégale en 5ème -> refusée + journalisée
        with self.assertRaises(ReenrollmentRuleError) as ctx:
            execute_reenrollment(
                student=student,
                institute=self.school_a,
                target_department=self.dept_5e,
                user=self.admin,
                target_session=self.session_curr,
                previous_session=self.session_prev,
            )
        self.assertEqual(ctx.exception.code, 'INCOMPATIBLE_LEVEL')
        self.assertEqual(ctx.exception.audit_log.outcome, ReenrollmentAuditLog.OUTCOME_REFUSED)

        # Réinscription dans son ancien niveau (6ème) -> autorisée
        new_enr, audit, _ = execute_reenrollment(
            student=student,
            institute=self.school_a,
            target_department=self.dept_6e,
            user=self.admin,
            target_session=self.session_curr,
            previous_session=self.session_prev,
        )
        self.assertEqual(new_enr.department_id, self.dept_6e.pk)
        self.assertEqual(audit.outcome, ReenrollmentAuditLog.OUTCOME_APPROVED)

    def test_configurable_passing_threshold(self):
        self.config.passing_threshold = Decimal('12.00')
        self.config.save()

        student, _ = self._make_student('KONAN AWA', self.dept_6e)
        self._make_annual_result(
            student,
            level_code='6ème',
            mga=Decimal('11.00'),
            council_decision=AnnualAcademicResult.DECISION_REDOUBLANT,
        )
        ev = evaluate_student_reenrollment(student, self.school_a, self.session_curr, self.session_prev)
        self.assertEqual(ev.status_badge, 'REDOUBLANT')
        self.assertEqual(ev.authorized_level, '6ème')

    # ── 2. CLASSES D'EXAMEN & FIN DE CYCLE ──

    def test_exam_class_3eme_requires_official_orientation(self):
        student, _ = self._make_student('TRAORE MOUSSA', self.dept_3e, level_code='3eme')
        res = self._make_annual_result(student, level_code='3ème', mga=Decimal('14.00'), orientation_approved=False)

        ev = evaluate_student_reenrollment(student, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev.can_reenroll)
        self.assertEqual(ev.blocking_code, 'ORIENTATION_REQUIRED')

        # Une fois l'orientation officielle enregistrée -> 2nde autorisée
        res.orientation_approved = True
        res.oriented_level = '2nde'
        res.oriented_serie = 'C'
        res.save()
        ev2 = evaluate_student_reenrollment(student, self.school_a, self.session_curr, self.session_prev)
        self.assertTrue(ev2.can_reenroll)
        self.assertEqual(ev2.authorized_level, '2nde')

    def test_terminale_fin_de_cycle_and_repeat_rule(self):
        st_admis, _ = self._make_student('DIALLO AMINATA', self.dept_tle, level_code='Tle')
        self._make_annual_result(st_admis, level_code='Terminale', mga=Decimal('13.00'))
        ev_admis = evaluate_student_reenrollment(st_admis, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev_admis.can_reenroll)
        self.assertEqual(ev_admis.blocking_code, 'END_OF_CYCLE')

        st_red, _ = self._make_student('BAMBA ISSA', self.dept_tle, level_code='Tle')
        self._make_annual_result(st_red, level_code='Terminale', mga=Decimal('8.50'))
        ev_red = evaluate_student_reenrollment(st_red, self.school_a, self.session_curr, self.session_prev)
        self.assertTrue(ev_red.can_reenroll)
        self.assertEqual(ev_red.authorized_level, 'Terminale')

    # ── 3. SITUATIONS PARTICULIÈRES BLOQUANTES ──

    def test_special_blocking_situations(self):
        # MGA absente
        s1, _ = self._make_student('S1 ABSENT MGA', self.dept_6e)
        ev1 = evaluate_student_reenrollment(s1, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev1.can_reenroll)
        self.assertEqual(ev1.blocking_code, 'MGA_MISSING')

        # MGA provisoire
        s2, _ = self._make_student('S2 PROVISOIRE', self.dept_6e)
        self._make_annual_result(s2, validation_status=AnnualAcademicResult.STATUS_DRAFT)
        ev2 = evaluate_student_reenrollment(s2, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev2.can_reenroll)
        self.assertEqual(ev2.blocking_code, 'MGA_PROVISIONAL')

        # Conseil non clôturé
        s3, _ = self._make_student('S3 CONSEIL OUVERT', self.dept_6e)
        self._make_annual_result(s3, council_closed=False)
        ev3 = evaluate_student_reenrollment(s3, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev3.can_reenroll)
        self.assertEqual(ev3.blocking_code, 'COUNCIL_NOT_CLOSED')

        # Élève exclu
        s4, _ = self._make_student('S4 EXCLU', self.dept_6e)
        self._make_annual_result(s4, council_decision=AnnualAcademicResult.DECISION_EXCLU)
        ev4 = evaluate_student_reenrollment(s4, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev4.can_reenroll)
        self.assertEqual(ev4.blocking_code, 'STUDENT_EXCLUDED')

        # Résultats contradictoires (MGA 8.00 mais décision Admis)
        s5, _ = self._make_student('S5 CONTRADICTOIRE', self.dept_6e)
        self._make_annual_result(s5, mga=Decimal('8.00'), council_decision=AnnualAcademicResult.DECISION_ADMIS)
        ev5 = evaluate_student_reenrollment(s5, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev5.can_reenroll)
        self.assertEqual(ev5.blocking_code, 'CONTRADICTORY_RESULTS')

        # Préinscription non confirmée (draft) exclue
        s6, _ = self._make_student('S6 DRAFT', self.dept_6e, enrollment_status='draft')
        self._make_annual_result(s6, mga=Decimal('14.00'))
        ev6 = evaluate_student_reenrollment(s6, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev6.can_reenroll)
        self.assertEqual(ev6.blocking_code, 'UNCONFIRMED_PREVIOUS_ENROLLMENT')

        # Élève transféré
        s7, _ = self._make_student('S7 TRANSFERE', self.dept_6e)
        self._make_annual_result(s7, mga=Decimal('14.00'))
        StudentTransferRequest.objects.create(
            student=s7,
            from_institute=self.school_a,
            to_institute=self.school_b,
            status='approved',
            requested_by=self.admin,
        )
        ev7 = evaluate_student_reenrollment(s7, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev7.can_reenroll)
        self.assertEqual(ev7.blocking_code, 'STUDENT_TRANSFERRED')

    def test_class_capacity_full_and_double_enrollment_blocked(self):
        # Plafond 5ème = 1 élève
        ClassCapacity.objects.create(department=self.dept_5e, ac_session=self.session_curr, max_students=1)

        s1, _ = self._make_student('CAPA UN', self.dept_6e)
        s2, _ = self._make_student('CAPA DEUX', self.dept_6e)
        self._make_annual_result(s1, mga=Decimal('14.00'))
        self._make_annual_result(s2, mga=Decimal('13.00'))

        # 1er élève passe
        execute_reenrollment(s1, self.school_a, self.dept_5e, self.admin, target_session=self.session_curr, previous_session=self.session_prev)

        # Double réinscription du 1er élève bloquée
        with self.assertRaises(ReenrollmentRuleError) as ctx_dup:
            execute_reenrollment(s1, self.school_a, self.dept_5e, self.admin, target_session=self.session_curr, previous_session=self.session_prev)
        self.assertEqual(ctx_dup.exception.code, 'ALREADY_REENROLLED')

        # 2ème élève bloqué car classe pleine
        with self.assertRaises(ReenrollmentRuleError) as ctx_full:
            execute_reenrollment(s2, self.school_a, self.dept_5e, self.admin, target_session=self.session_curr, previous_session=self.session_prev)
        self.assertEqual(ctx_full.exception.code, 'CLASS_CAPACITY_FULL')

    # ── 4. DÉROGATIONS CONTRÔLÉES (DÉSACTIVÉES PAR DÉFAUT) ──

    def test_derogation_disabled_by_default_and_never_alters_mga(self):
        self.assertFalse(self.config.allow_derogations)
        student, _ = self._make_student('DEROG ELEVE', self.dept_6e)
        res = self._make_annual_result(student, level_code='6ème', mga=Decimal('9.50'))

        derog = ReenrollmentDerogation.objects.create(
            institute=self.school_a,
            student=student,
            from_session=self.session_prev,
            to_session=self.session_curr,
            annual_result=res,
            from_level='6ème',
            requested_level='5ème',
            reason='Décision spéciale du conseil de classe après maladie longue',
            official_reference='PV-2026-009',
            status=ReenrollmentDerogation.STATUS_APPROVED,
            requested_by=self.admin,
            approved_by=self.admin,
        )
        # Tant que allow_derogations=False, la dérogation est ignorée
        ev_off = evaluate_student_reenrollment(student, self.school_a, self.session_curr, self.session_prev)
        self.assertEqual(ev_off.authorized_level, '6ème')

        # Activation des dérogations -> passage 5ème autorisé SANS modifier la MGA originale
        self.config.allow_derogations = True
        self.config.save()
        ev_on = evaluate_student_reenrollment(student, self.school_a, self.session_curr, self.session_prev)
        self.assertTrue(ev_on.can_reenroll)
        self.assertEqual(ev_on.authorized_level, '5ème')
        res.refresh_from_db()
        self.assertEqual(res.mga, Decimal('9.50'))
        self.assertEqual(ev_on.derogation.pk, derog.pk)

    # ── 5. ISOLATION MULTI-ÉTABLISSEMENTS & ANTI-CONTOURNEMENT API ──

    def test_multi_school_isolation_and_api_anti_bypass(self):
        # Élève de l'école B ne peut pas être réinscrit dans l'école A
        st_b, _ = self._make_student('ELEVE ECOLE B', self.dept_b_6e, institute=self.school_b)
        ev_cross = evaluate_student_reenrollment(st_b, self.school_a, self.session_curr, self.session_prev)
        self.assertFalse(ev_cross.can_reenroll)

        # Tentative de bypass API : élève redoublant (MGA 8.50) tente de forcer 5ème en forgeant mga=18.00
        st_red, _ = self._make_student('BYPASS TEST', self.dept_6e)
        self._make_annual_result(st_red, level_code='6ème', mga=Decimal('8.50'))

        resp = self.api_client.post(
            '/api/v1/modules/reinscription/execute/',
            {
                'student_id': st_red.pk,
                'target_department_id': self.dept_5e.pk,
                'mga': '18.00',  # falsifié par le client
                'status_badge': 'ADMIS',  # falsifié par le client
            },
            format='json',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data['code'], 'INCOMPATIBLE_LEVEL')
        self.assertIsNotNone(resp.data['audit_id'])
        self.assertEqual(
            ReenrollmentAuditLog.objects.get(pk=resp.data['audit_id']).outcome,
            ReenrollmentAuditLog.OUTCOME_REFUSED,
        )

    # ── 6. RÉINSCRIPTION COLLECTIVE & VUES WEB ──

    def test_collective_reenrollment_preview_execute_and_web_views(self):
        st_admis, _ = self._make_student('COLL ADMIS', self.dept_6e)
        st_red, _ = self._make_student('COLL RED', self.dept_6e)
        st_bloq, _ = self._make_student('COLL BLOQ', self.dept_6e)

        self._make_annual_result(st_admis, level_code='6ème', mga=Decimal('15.00'))
        self._make_annual_result(st_red, level_code='6ème', mga=Decimal('7.50'))
        # st_bloq n'a pas de MGA -> bloqué

        buckets = preview_collective_reenrollment(
            institute=self.school_a,
            previous_department_id=self.dept_6e.pk,
            target_session=self.session_curr,
            previous_session=self.session_prev,
        )
        self.assertEqual(len(buckets['admis']), 1)
        self.assertEqual(len(buckets['redoublants']), 1)
        self.assertEqual(len(buckets['bloques']), 1)

        # Exécution via API collective (1 valide + 1 tentative illégale sur le redoublant)
        resp = self.api_client.post(
            '/api/v1/modules/reinscription/collective-execute/',
            {
                'items': [
                    {'student_id': st_admis.pk, 'target_department_id': self.dept_5e.pk, 'classe_indice': '1'},
                    {'student_id': st_red.pk, 'target_department_id': self.dept_5e.pk, 'classe_indice': '1'},
                ]
            },
            format='json',
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['succeeded_count'], 1)
        self.assertEqual(resp.data['refused_count'], 1)

        # Vérification des 4 vues web
        for url in (
            reverse('school_modules:reinscription_ancien'),
            reverse('school_modules:reinscription_ancien_detail', kwargs={'student_id': st_admis.pk}),
            reverse('school_modules:reinscription_collective'),
            reverse('school_modules:reinscription_admin'),
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"Échec GET {url}")

    def test_renewal_form_updates_profile_and_annual_record(self):
        student, _ = self._make_student('ESSAI CIVIL', self.dept_6e)
        self._make_annual_result(student)
        url = reverse('school_modules:reinscription_ancien_detail', args=[student.pk])
        data = dict(target_department_id=self.dept_5e.pk, classe_indice='A', statut_affecte='Affecté',
                    telephonewh='1234567890', profession_mere='Médecin', lieuservice_mere='Centre',
                    idcommune='Centre', idlv2='Espagnol', moy_passee='2', date_naissance='2020-02-31')
        response = self.client.post(url, data)
        self.assertIn('date_naissance', response.context['form'].errors)
        self.assertFalse(Enrollment.objects.filter(student=student, academic_session=self.session_curr).exists())
        data['date_naissance'] = '2012-02-12'
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        student.refresh_from_db()
        profile = student.extended_profile
        self.assertEqual((profile.whatsapp_correspondant, profile.lieu_service_mere, profile.classe_indice),
                         ('1234567890', 'Centre', 'A'))
        dossier = Enrollment.objects.get(student=student, academic_session=self.session_curr)
        self.assertEqual((dossier.assigned_status, dossier.gpa), ('Y', Decimal('12.50')))

    def test_new_assignments_search_scoped_by_year_school_level_status(self):
        for name, dept, school, session, level, assigned in (
            ('TEST OUI', self.dept_6e, self.school_a, self.session_curr, '6eme', 'Y'),
            ('TEST AUTRE', self.dept_b_6e, self.school_b, self.session_curr, '6eme', 'Y'),
            ('TEST AVANT', self.dept_6e, self.school_a, self.session_prev, '6eme', 'Y'),
            ('TEST CINQ', self.dept_5e, self.school_a, self.session_curr, '5eme', 'Y'),
            ('TEST NON', self.dept_6e, self.school_a, self.session_curr, '6eme', 'N'),
        ):
            _, dossier = self._make_student(name, dept, session, school, level_code=level)
            dossier.assigned_status = assigned
            dossier.save()
        from .models import StudentExtendedProfile
        direct, _ = self._make_student('TEST DIRECT', self.dept_2nde, self.session_curr, enrollment_status=None)
        StudentExtendedProfile.objects.create(student=direct, statut_affecte='Affecté', niveau_label='2nde C')
        response = self.client.get(reverse('school_modules:nouveaux_affectes'), {'nom': 'test'})
        self.assertContains(response, 'TEST DIRECT')
        self.assertContains(response, 'TEST OUI')
        self.assertEqual(response.context['dossiers'].paginator.count, 1)

    def test_assignment_dossier_link_is_accessible(self):
        _, dossier = self._make_student('DOSSIER AFFECTE', self.dept_6e, self.session_curr)
        dossier.assigned_status = 'Y'
        dossier.save()
        response = self.client.get(reverse('school_modules:nouveaux_affectes'))
        url = reverse('students:enrollment_detail', args=[dossier.pk])
        self.assertContains(response, url)
        self.assertContains(self.client.get(url), 'DOSSIER AFFECTE')

    def test_assignment_draft_owner_can_resume_only_with_edit_permission(self):
        from .models import UserModulePermission
        _, draft = self._make_student('BROUILLON', self.dept_2nde, self.session_curr,
                                      enrollment_status='draft', level_code='2nde C 1')
        draft.assigned_status = 'Y'
        draft.save()
        listing = reverse('school_modules:nouveaux_affectes')
        url = reverse('students:enrollment_step', kwargs={'pk': draft.pk, 'step': 'identity'})
        self.assertContains(self.client.get(listing), url)
        self.assertEqual(self.client.get(url).status_code, 200)
        UserModulePermission.objects.update_or_create(
            user=self.admin, defaults={'allowed_modules': ['inscription'], 'can_edit': False, 'can_create': False},
        )
        response = self.client.get(listing)
        self.assertNotContains(response, url)
        self.assertNotContains(response, '>Nouvelle inscription</a>')

    def test_assignment_direct_labels_and_separate_years(self):
        from .models import StudentExtendedProfile
        for i, level in enumerate(('2de A', 'Seconde C 2', '6ème1', '6 e B', '', '5ème A')):
            student, enrollment = self._make_student(f'DIRECT {i}', self.dept_6e, self.session_curr)
            enrollment.academic_session = self.session_prev
            enrollment.matricule = f'ANCIEN-{i}'
            enrollment.save()
            StudentExtendedProfile.objects.create(student=student, statut_affecte='Affecté', niveau_label=level)
        response = self.client.get(reverse('school_modules:nouveaux_affectes'))
        self.assertEqual(response.context['students'].paginator.count, 5)
        self.assertNotContains(response, 'DIRECT 5')
        self.assertContains(response, reverse('school_modules:modif_inscription') + '?q=')
        self.assertContains(self.client.get(reverse('school_modules:modif_inscription'), {'q': 'DIRECT 2'}), 'DIRECT 2')

    def test_assignment_no_school_session_never_uses_other_school_year(self):
        self.school_a.current_session = None
        self.school_a.save(update_fields=['current_session'])
        Enrollment.objects.create(institute=self.school_a, department=self.dept_6e, full_name='ANNEE INCONNUE',
                                  academic_session=self.session_curr, level='6eme', assigned_status='Y',
                                  created_by=self.admin)
        response = self.client.get(reverse('school_modules:nouveaux_affectes'))
        self.assertContains(response, 'Aucune année scolaire active')
        self.assertNotContains(response, 'ANNEE INCONNUE')
