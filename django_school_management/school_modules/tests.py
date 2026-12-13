import builtins
import io
import tempfile
import zipfile
from datetime import date, time
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from django_school_management.academics.models import (
    AcademicSession,
    Batch,
    Department,
    Semester,
    Subject,
)
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import (
    AutoReminderSchedule,
    ClassCapacity,
    DeletedGradeLog,
    FeeConfig,
    FeeReduction,
    GradeDeadline,
    InKindFee,
    LoginAuditLog,
    SMSMessage,
    SchoolExpense,
    SchoolModuleSettings,
    StaffAttendance,
    StudentConductAbsence,
    SubjectCoefficient,
    TeacherAssignment,
    TeacherGradeDeadline,
    TuitionPayment,
)
from django_school_management.school_modules.services import (
    calculate_sms_segments,
    export_photos_zip_response,
    export_tabular_response,
)
from django_school_management.students.models import AdmissionStudent, Student
from django_school_management.teachers.models import Designation, Teacher

User = get_user_model()


# =============================================================================
# HELPER MIXIN : FIXTURES AUTONOMES (SANS DÉPENDANCE À UNE BDD EXTERNE)
# =============================================================================

class SchoolModulesFixtureMixin:
    """Crée un jeu de données complet et autonome pour les tests school_modules."""

    def create_base_fixtures(self):
        self.user = User.objects.create_user(
            username='admin_qa',
            email='admin_qa@ecole.test',
            password='Password123!',
            first_name='Admin',
            last_name='QA',
            requested_role='admin',
            approval_status='a',
            is_staff=True,
            # NON-superuser : administrateur d'école (espaces cloisonnés)
            is_active=True,
        )
        self.other_user = User.objects.create_user(
            username='prof_qa',
            email='prof_qa@ecole.test',
            password='Password123!',
            first_name='Jean',
            last_name='Kouassi',
            requested_role='teacher',
            approval_status='a',
            is_active=True,
        )
        self.institute = InstituteProfile.objects.create(
            name='Groupe Scolaire Excellence QA',
            school_code='QA001',
            motto='Travail - Discipline - Succès',
            active=True,
        )
        self.user.institute = self.institute
        self.user.save(update_fields=['institute'])
        self.session = AcademicSession.objects.create(
            year=2025,
            created_by=self.user,
        )
        self.designation = Designation.objects.create(title='Professeur Certifié')
        self.teacher = Teacher.objects.create(
            employee_id='EMP-001',
            name='Kouassi Jean',
            designation=self.designation,
            mobile='0701020304',
            email='kouassi@ecole.test',
            institute=self.institute,
            created_by=self.user,
        )
        self.department = Department.objects.create(
            name='6ème A',
            short_name='6A',
            code=601,
            institute=self.institute,
            created_by=self.user,
        )
        self.semester = Semester.objects.create(
            number=1,
            guide=self.teacher,
            created_by=self.user,
        )
        self.batch = Batch.objects.create(
            year=self.session,
            number=1,
            department=self.department,
        )
        self.subject = Subject.objects.create(
            name='Mathématiques',
            subject_code=101,
            instructor=self.teacher,
            theory_marks=20,
            practical_marks=0,
            created_by=self.user,
        )
        self.admission_student = AdmissionStudent.objects.create(
            name='Koné Awa',
            fathers_name='Koné Ibrahim',
            mothers_name='Traoré Mariam',
            email='awa.kone@ecole.test',
            current_address='Abidjan Cocody',
            permanent_address='Abidjan Cocody',
            mobile_number='0700000001',
            guardian_mobile_number='0700000002',
            department_choice=self.department,
            choosen_department=self.department,
            gender='F',
            admitted=True,
            paid=True,
        )
        self.student = Student.objects.create(
            admission_student=self.admission_student,
            roll='001',
            registration_number='MAT001',
            semester=self.semester,
            ac_session=self.session,
            batch=self.batch,
            guardian_mobile='0700000002',
            admitted_by=self.user,
        )
        self.fee_config = FeeConfig.objects.create(
            cycle='SECONDAIRE GENERAL',
            statut='Affecté',
            department=self.department,
            niveau_label='6ème',
            droit_inscription=Decimal('25000'),
            scolarite_annuelle=Decimal('150000'),
            autres_frais=Decimal('10000'),
            ac_session=self.session,
        )
        self.payment = TuitionPayment.objects.create(
            receipt_number='REC-20250101-TEST1',
            student=self.student,
            payment_type='scolarite',
            amount=Decimal('50000'),
            payment_method='especes',
            note='Premier versement',
            recorded_by=self.user,
        )


# =============================================================================
# 1. TESTS DES SERVICES MÉTIER
# =============================================================================

class SchoolModulesServiceTests(SimpleTestCase):
    """Tests unitaires des services métier (SMS, exports Excel/CSV)."""

    def test_calculate_sms_segments_empty_and_none(self):
        for empty_val in ('', None):
            res = calculate_sms_segments(empty_val)
            self.assertEqual(res['length'], 0)
            self.assertEqual(res['segments'], 0)
            self.assertEqual(res['encoding'], 'GSM-7 (Standard)')
            self.assertEqual(res['single_limit'], 160)
            self.assertEqual(res['multi_limit'], 153)

    def test_calculate_sms_segments_gsm7_single_and_multi(self):
        short_res = calculate_sms_segments('Bonjour parent, reunion demain a 10h.')
        self.assertEqual(short_res['encoding'], 'GSM-7 (Standard)')
        self.assertEqual(short_res['segments'], 1)

        exact_160 = calculate_sms_segments('A' * 160)
        self.assertEqual(exact_160['length'], 160)
        self.assertEqual(exact_160['segments'], 1)

        multi_161 = calculate_sms_segments('A' * 161)
        self.assertEqual(multi_161['length'], 161)
        self.assertEqual(multi_161['segments'], 2)

        multi_307 = calculate_sms_segments('A' * 307)
        self.assertEqual(multi_307['segments'], 3)

    def test_calculate_sms_segments_unicode_single_and_multi(self):
        short_uni = calculate_sms_segments('Élève admis avec félicitations !')
        self.assertEqual(short_uni['encoding'], 'Unicode (Accents / Spéciaux)')
        self.assertEqual(short_uni['single_limit'], 70)
        self.assertEqual(short_uni['multi_limit'], 67)
        self.assertEqual(short_uni['segments'], 1)

        exact_70 = calculate_sms_segments('é' * 70)
        self.assertEqual(exact_70['segments'], 1)

        multi_71 = calculate_sms_segments('é' * 71)
        self.assertEqual(multi_71['segments'], 2)

        multi_135 = calculate_sms_segments('é' * 135)
        self.assertEqual(multi_135['segments'], 3)

    def test_export_tabular_response_default_xlsx_or_csv(self):
        headers = ['Matricule', 'Nom', 'Moyenne']
        rows = [['MAT001', 'Koné Awa', 15.5], ['MAT002', 'Bamba Ali', None]]
        response = export_tabular_response('export_eleves', headers, rows)

        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment; filename=', response['Content-Disposition'])
        content_type = response['Content-Type']
        self.assertTrue(
            'spreadsheetml.sheet' in content_type or 'text/csv' in content_type,
            f'Content-Type inattendu : {content_type}',
        )
        self.assertGreater(len(response.content), 0)

        if 'spreadsheetml.sheet' in content_type:
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(response.content))
            ws = wb.active
            sheet_rows = list(ws.iter_rows(values_only=True))
            self.assertEqual(list(sheet_rows[0]), headers)
            self.assertEqual(list(sheet_rows[1]), ['MAT001', 'Koné Awa', 15.5])
            self.assertIn(sheet_rows[2][2], ('', None))

    def test_export_tabular_response_csv_fallback_when_openpyxl_unavailable(self):
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == 'openpyxl':
                raise ImportError('openpyxl non installé')
            return real_import(name, *args, **kwargs)

        with patch('builtins.__import__', side_effect=fake_import):
            response = export_tabular_response(
                'rapport.xlsx',
                ['Col1', 'Col2'],
                [['Val1', None]],
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('filename="rapport.csv"', response['Content-Disposition'])
        body = response.content.decode('utf-8')
        self.assertTrue(body.startswith('\ufeff'))
        self.assertIn('Col1;Col2', body)
        self.assertIn('Val1;', body)


class ExportPhotosZipServiceTests(SchoolModulesFixtureMixin, TestCase):
    """Tests du service d'export ZIP des photos élèves."""

    def setUp(self):
        self.create_base_fixtures()

    def test_export_photos_zip_without_photos_contains_readme(self):
        response = export_photos_zip_response(Student.objects.select_related('admission_student').all())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertIn('photos_eleves.zip', response['Content-Disposition'])

        with zipfile.ZipFile(io.BytesIO(response.content), 'r') as zf:
            names = zf.namelist()
            self.assertEqual(names, ['LISEZMOI.txt'])

    def test_export_photos_zip_with_student_photo(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                fake_img = SimpleUploadedFile(
                    'awa.jpg',
                    b'\xff\xd8\xff\xe0FAKEJPEGDATA',
                    content_type='image/jpeg',
                )
                self.admission_student.photo.save('awa.jpg', fake_img, save=True)

                response = export_photos_zip_response(
                    Student.objects.select_related('admission_student').all()
                )
                self.assertEqual(response.status_code, 200)
                with zipfile.ZipFile(io.BytesIO(response.content), 'r') as zf:
                    names = zf.namelist()
                    self.assertNotIn('LISEZMOI.txt', names)
                    self.assertEqual(len(names), 1)
                    self.assertTrue(names[0].startswith('MAT001_Koné Awa.'))
                    self.assertEqual(zf.read(names[0]), b'\xff\xd8\xff\xe0FAKEJPEGDATA')


# =============================================================================
# 2. TESTS DES MODÈLES DE SCHOOL_MODULES
# =============================================================================

class SchoolModulesModelTests(SchoolModulesFixtureMixin, TestCase):
    """Tests unitaires de tous les modèles de school_modules."""

    def setUp(self):
        self.create_base_fixtures()

    def test_fee_config_total_du_and_str(self):
        self.assertEqual(self.fee_config.total_du, Decimal('185000'))
        self.assertIn('SECONDAIRE GENERAL', str(self.fee_config))
        self.assertIn('Affecté', str(self.fee_config))

    def test_school_module_settings_get_solo_singleton(self):
        s1 = SchoolModuleSettings.get_solo()
        self.assertEqual(s1.pk, 1)
        self.assertEqual(s1.saisie_mode, 'moyennes')
        self.assertEqual(s1.bulletin_cycle, 'all')

        s1.saisie_mode = 'notes'
        s1.save()

        s2 = SchoolModuleSettings.get_solo()
        self.assertEqual(s2.pk, 1)
        self.assertEqual(s2.saisie_mode, 'notes')
        self.assertEqual(SchoolModuleSettings.objects.count(), 1)

    def test_tuition_payment_creation_and_soft_delete(self):
        self.assertFalse(self.payment.is_deleted)
        self.assertIn('REC-20250101-TEST1', str(self.payment))
        self.assertIn('50000 FCFA', str(self.payment))

        # Unicité du numéro de reçu
        with self.assertRaises(IntegrityError):
            TuitionPayment.objects.create(
                receipt_number='REC-20250101-TEST1',
                student=self.student,
                amount=Decimal('10000'),
            )

    def test_fee_reduction_model(self):
        reduction = FeeReduction.objects.create(
            student=self.student,
            reduction_type='scolarite',
            amount=Decimal('20000'),
            reason='Bourse sociale',
            granted_by=self.user,
        )
        self.assertTrue(reduction.is_active)
        self.assertIn('20000 FCFA', str(reduction))

    def test_sms_message_model(self):
        sms = SMSMessage.objects.create(
            direction='outbound',
            category='absence',
            status='sent',
            recipient_phone='0700000002',
            recipient_name='Koné Ibrahim',
            student=self.student,
            body='Votre enfant a été absent ce matin.',
            sms_count=1,
            sent_by=self.user,
        )
        self.assertEqual(sms.sms_count, 1)
        self.assertIn('0700000002', str(sms))

    def test_class_capacity_model(self):
        cap = ClassCapacity.objects.create(
            department=self.department,
            ac_session=self.session,
            max_students=45,
            note='Salle B12',
        )
        self.assertEqual(cap.max_students, 45)
        self.assertIn('45', str(cap))

    def test_login_audit_log_model(self):
        log = LoginAuditLog.objects.create(
            user=self.user,
            ip_address='127.0.0.1',
            user_agent='Mozilla/5.0 QA',
        )
        self.assertEqual(log.ip_address, '127.0.0.1')
        self.assertIn('admin_qa', str(log))

    def test_teacher_grade_deadline_model_and_uniqueness(self):
        deadline = TeacherGradeDeadline.objects.create(
            teacher=self.teacher,
            trimestre=1,
            deadline_date=date(2025, 12, 20),
            is_locked=False,
        )
        self.assertEqual(deadline.trimestre, 1)
        with self.assertRaises(IntegrityError):
            TeacherGradeDeadline.objects.create(
                teacher=self.teacher,
                trimestre=1,
                deadline_date=date(2025, 12, 25),
            )

    def test_auxiliary_models_creation(self):
        expense = SchoolExpense.objects.create(
            category='salaire',
            label='Salaire Janvier',
            beneficiary='Kouassi Jean',
            amount=Decimal('250000'),
            recorded_by=self.user,
        )
        self.assertIn('250000 FCFA', str(expense))

        inkind = InKindFee.objects.create(
            student=self.student,
            item_name='Rame de papier A4',
            quantity=2,
        )
        self.assertTrue(inkind.delivered)

        gd, _ = GradeDeadline.objects.update_or_create(
            trimestre=1,
            defaults=dict(start_date=date(2025, 9, 15), end_date=date(2025, 12, 18),
                          entry_deadline=date(2025, 12, 20)),
        )
        self.assertIn('1er Trimestre', str(gd))

        coeff = SubjectCoefficient.objects.create(
            department=self.department,
            subject=self.subject,
            coefficient=Decimal('4.0'),
        )
        self.assertIn('4.0', str(coeff))

        conduct = StudentConductAbsence.objects.create(
            student=self.student,
            trimestre=1,
            month_label='Novembre',
            absence_hours=3,
            conduct_score=Decimal('16.50'),
            recorded_by=self.user,
        )
        self.assertIn('3h', str(conduct))

        deleted_log = DeletedGradeLog.objects.create(
            student_name='Koné Awa',
            subject_name='Mathématiques',
            semester_label='1st',
            previous_marks='14',
            reason='Erreur de saisie',
            deleted_by=self.user,
        )
        self.assertEqual(deleted_log.previous_marks, '14')

        assignment = TeacherAssignment.objects.create(
            teacher=self.teacher,
            subject=self.subject,
            department=self.department,
            semester=self.semester,
            batch=self.batch,
            cycle='SECONDAIRE GENERAL',
        )
        self.assertIn('Kouassi Jean', str(assignment))

        attendance = StaffAttendance.objects.create(
            user=self.user,
            date=date(2025, 11, 10),
            arrival_time=time(7, 45),
            departure_time=time(17, 0),
        )
        self.assertEqual(attendance.user, self.user)

        reminder = AutoReminderSchedule.objects.create(
            title='Relance mensuelle',
            day_of_month=25,
            created_by=self.user,
        )
        self.assertTrue(reminder.is_active)


# =============================================================================
# 3. TESTS DES VUES WEB PROTÉGÉES (/modules/...)
# =============================================================================

class SchoolModulesViewsTests(SchoolModulesFixtureMixin, TestCase):
    """Tests d'intégration des vues GET protégées et des principaux POST de /modules/..."""

    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)

    def test_unauthenticated_user_is_redirected(self):
        self.client.logout()
        for url_name in (
            'school_modules:parametrage_hub',
            'school_modules:comptabilite_hub',
            'school_modules:sms_hub',
            'school_modules:exports_excel_hub',
        ):
            response = self.client.get(reverse(url_name))
            self.assertEqual(
                response.status_code,
                302,
                f'La vue {url_name} devrait rediriger un utilisateur anonyme.',
            )

    def test_all_protected_get_views_return_200(self):
        static_url_names = [
            'school_modules:parametrage_hub',
            'school_modules:user_access',
            'school_modules:grade_deadlines',
            'school_modules:teacher_deadlines',
            'school_modules:subject_coefficients',
            'school_modules:fee_config',
            'school_modules:institute_info',
            'school_modules:login_history',
            'school_modules:password_activation',
            'school_modules:inscription_hub',
            'school_modules:class_capacity',
            'school_modules:profs_hub',
            'school_modules:create_teacher_account',
            'school_modules:statistiques_hub',
            'school_modules:notes_hub',
            'school_modules:conduite_absences',
            'school_modules:impressions_hub',
            'school_modules:comptabilite_hub',
            'school_modules:autres_actions_hub',
            'school_modules:staff_attendance',
            'school_modules:espace_personnel',
            'school_modules:exports_excel_hub',
            'school_modules:sms_hub',
            'school_modules:photos_hub',
            'school_modules:archives_hub',
        ]
        for url_name in static_url_names:
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(
                    response.status_code,
                    200,
                    f'Échec GET {url_name} (status={response.status_code})',
                )

    def test_parameterized_get_views_return_200(self):
        # Reçu de paiement
        receipt_url = reverse('school_modules:print_receipt', kwargs={'pk': self.payment.pk})
        self.assertEqual(self.client.get(receipt_url).status_code, 200)

        # Documents imprimables
        for doc_type in ('bulletin', 'liste_classe', 'tableau_honneur', 'badges_personnel', 'certificat_scolarite'):
            with self.subTest(doc_type=doc_type):
                doc_url = reverse('school_modules:print_document', kwargs={'doc_type': doc_type})
                self.assertEqual(self.client.get(doc_url).status_code, 200)

        # Export ZIP des photos
        zip_resp = self.client.get(reverse('school_modules:photos_hub') + '?export=zip')
        self.assertEqual(zip_resp.status_code, 200)
        self.assertEqual(zip_resp['Content-Type'], 'application/zip')

    def test_post_create_fee_config(self):
        url = reverse('school_modules:fee_config')
        initial_count = FeeConfig.objects.count()
        response = self.client.post(url, {
            'cycle': 'PRIMAIRE',
            'statut': 'Non Affecté',
            'department': self.department.pk,
            'niveau_label': 'CM2',
            'droit_inscription': '15000',
            'scolarite_annuelle': '90000',
            'autres_frais': '5000',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(FeeConfig.objects.count(), initial_count + 1)
        created = FeeConfig.objects.get(niveau_label='CM2')
        self.assertEqual(created.total_du, Decimal('110000'))

    def test_post_send_sms(self):
        url = reverse('school_modules:sms_hub')
        response = self.client.post(url, {
            'action': 'send_sms',
            'category': 'info',
            'recipient_phone': '0709080706',
            'recipient_name': 'Parent Test',
            'body': 'Reunion des parents vendredi a 15h.',
        })
        self.assertEqual(response.status_code, 302)
        sms = SMSMessage.objects.get(recipient_phone='0709080706')
        self.assertEqual(sms.direction, 'outbound')
        self.assertEqual(sms.status, 'pending')
        self.assertEqual(sms.institute, self.institute)
        self.assertEqual(sms.sms_count, 1)
        self.assertEqual(sms.sent_by, self.user)

    def test_post_calculate_sms_size(self):
        url = reverse('school_modules:sms_hub')
        response = self.client.post(url, {
            'action': 'calculate_size',
            'sample_text': 'Élève admis : félicitations !',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('calc_result', response.context)
        calc = response.context['calc_result']
        self.assertEqual(calc['encoding'], 'Unicode (Accents / Spéciaux)')
        self.assertEqual(calc['segments'], 1)

    def test_post_export_excel(self):
        url = reverse('school_modules:exports_excel_hub')
        for export_type in ('eleves_classe', 'personnels', 'contacts_whatsapp', 'desps_moyennes'):
            with self.subTest(export_type=export_type):
                response = self.client.post(url, {
                    'export_type': export_type,
                    'department': self.department.pk,
                    'trimestre': '1',
                })
                self.assertEqual(response.status_code, 200)
                self.assertIn('attachment; filename=', response['Content-Disposition'])
                self.assertGreater(len(response.content), 0)

    def test_post_comptabilite_record_and_soft_delete_payment(self):
        url = reverse('school_modules:comptabilite_hub')
        resp_create = self.client.post(url, {
            'action': 'record_payment',
            'student': self.student.pk,
            'payment_type': 'inscription',
            'amount': '25000',
            'payment_method': 'mobile_money',
            'note': 'Paiement Wave',
        })
        self.assertEqual(resp_create.status_code, 302)
        new_payment = TuitionPayment.objects.filter(note='Paiement Wave').first()
        self.assertIsNotNone(new_payment)
        self.assertFalse(new_payment.is_deleted)

        resp_del = self.client.post(url, {
            'action': 'soft_delete_payment',
            'payment_id': new_payment.pk,
        })
        self.assertEqual(resp_del.status_code, 302)
        new_payment.refresh_from_db()
        self.assertTrue(new_payment.is_deleted)
        self.assertEqual(new_payment.deleted_by, self.user)


# =============================================================================
# 4. TESTS DE L'API REST (/api/v1/modules/...)
# =============================================================================

class SchoolModulesAPITests(SchoolModulesFixtureMixin, APITestCase):
    """Tests fonctionnels des endpoints REST API /api/v1/modules/..."""

    BASE_URL = '/api/v1/modules/'

    def setUp(self):
        self.create_base_fixtures()
        self.capacity = ClassCapacity.objects.create(
            department=self.department,
            ac_session=self.session,
            max_students=50,
            note='Effectif standard',
        )
        self.audit_log = LoginAuditLog.objects.create(
            user=self.user,
            ip_address='192.168.1.10',
            user_agent='pytest-agent',
        )

    @staticmethod
    def _extract_results(data):
        """Gère les réponses paginées (DRF PageNumberPagination) ou listes brutes."""
        if isinstance(data, dict) and 'results' in data:
            return data['results']
        return data

    def test_api_requires_authentication(self):
        endpoints = [
            f'{self.BASE_URL}fee-configs/',
            f'{self.BASE_URL}stats/students/',
            f'{self.BASE_URL}class-capacities/',
            f'{self.BASE_URL}login-history/',
        ]
        for url in endpoints:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertIn(resp.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))

    def test_fee_configs_crud_api(self):
        self.client.force_authenticate(user=self.user)
        url = f'{self.BASE_URL}fee-configs/'

        # GET list
        list_resp = self.client.get(url)
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        items = self._extract_results(list_resp.data)
        self.assertGreaterEqual(len(items), 1)
        self.assertEqual(Decimal(str(items[0]['total_du'])), Decimal('185000'))

        # POST create
        create_resp = self.client.post(url, {
            'cycle': '2ND CYCLE',
            'statut': 'Non Affecté',
            'department': self.department.pk,
            'niveau_label': 'Terminale D',
            'droit_inscription': '30000',
            'scolarite_annuelle': '200000',
            'autres_frais': '15000',
            'ac_session': self.session.pk,
        }, format='json')
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Decimal(str(create_resp.data['total_du'])), Decimal('245000'))

        # DELETE
        detail_url = f"{url}{create_resp.data['id']}/"
        del_resp = self.client.delete(detail_url)
        self.assertEqual(del_resp.status_code, status.HTTP_204_NO_CONTENT)

    def test_sms_calculate_size_and_create_api(self):
        self.client.force_authenticate(user=self.user)

        # POST calculate_size (GSM-7)
        calc_url = f'{self.BASE_URL}sms/calculate_size/'
        resp_gsm = self.client.post(calc_url, {'text': 'Bonjour ecole'}, format='json')
        self.assertEqual(resp_gsm.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_gsm.data['encoding'], 'GSM-7 (Standard)')
        self.assertEqual(resp_gsm.data['segments'], 1)

        # POST calculate_size (Unicode multi-segments)
        resp_uni = self.client.post(calc_url, {'text': 'é' * 75}, format='json')
        self.assertEqual(resp_uni.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_uni.data['encoding'], 'Unicode (Accents / Spéciaux)')
        self.assertEqual(resp_uni.data['segments'], 2)

        # POST création SMS + GET stats
        sms_resp = self.client.post(f'{self.BASE_URL}sms/', {
            'direction': 'outbound',
            'category': 'relance',
            'status': 'sent',
            'recipient_phone': '0701112233',
            'recipient_name': 'Koné Ibrahim',
            'body': 'é' * 75,
        }, format='json')
        self.assertEqual(sms_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(sms_resp.data['sms_count'], 2)

        self.assertEqual(sms_resp.data['status'], 'pending')
        self.assertEqual(self.client.get(f'{self.BASE_URL}sms/stats/').data['total_messages'], 0)
        SMSMessage.objects.filter(pk=sms_resp.data['id']).update(status='sent')
        stats_resp = self.client.get(f'{self.BASE_URL}sms/stats/')
        self.assertEqual(stats_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(stats_resp.data['total_messages'], 1)
        self.assertEqual(stats_resp.data['total_segments'], 2)

    def test_student_statistics_api(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.get(f'{self.BASE_URL}stats/students/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['total_students'], 1)
        self.assertEqual(resp.data['with_photo'], 0)
        self.assertEqual(resp.data['without_photo'], 1)
        self.assertIsInstance(resp.data['by_department'], list)
        self.assertIsInstance(resp.data['by_gender'], list)

    def test_class_capacities_api(self):
        self.client.force_authenticate(user=self.user)
        url = f'{self.BASE_URL}class-capacities/'

        list_resp = self.client.get(url)
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        items = self._extract_results(list_resp.data)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['max_students'], 50)
        self.assertEqual(items[0]['department_name'], '6ème A')

        post_resp = self.client.post(url, {
            'department': self.department.pk,
            'ac_session': self.session.pk,
            'max_students': 40,
            'note': 'Effectif réduit',
        }, format='json')
        self.assertEqual(post_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(post_resp.data['max_students'], 40)

    def test_login_history_readonly_api(self):
        self.client.force_authenticate(user=self.user)
        url = f'{self.BASE_URL}login-history/'

        list_resp = self.client.get(url)
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        items = self._extract_results(list_resp.data)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['username'], 'admin_qa')
        self.assertEqual(items[0]['ip_address'], '192.168.1.10')

        # ReadOnlyModelViewSet : POST doit être refusé (405)
        post_resp = self.client.post(url, {
            'user': self.user.pk,
            'ip_address': '10.0.0.1',
        }, format='json')
        self.assertEqual(post_resp.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_custom_actions_soft_delete_payment_and_cancel_reduction(self):
        self.client.force_authenticate(user=self.user)

        # soft_delete sur TuitionPayment
        del_resp = self.client.post(f'{self.BASE_URL}tuition-payments/{self.payment.pk}/soft_delete/')
        self.assertEqual(del_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(del_resp.data['status'], 'deleted')
        self.payment.refresh_from_db()
        self.assertTrue(self.payment.is_deleted)

        # cancel sur FeeReduction
        reduction = FeeReduction.objects.create(
            student=self.student,
            reduction_type='scolarite',
            amount=Decimal('15000'),
            reason='Fratrie',
            granted_by=self.user,
        )
        cancel_resp = self.client.post(f'{self.BASE_URL}fee-reductions/{reduction.pk}/cancel/')
        self.assertEqual(cancel_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(cancel_resp.data['status'], 'cancelled')
        reduction.refresh_from_db()
        self.assertFalse(reduction.is_active)


class MonEcoleNumeriqueAndScaleTests(SchoolModulesFixtureMixin, APITestCase):
    """
    Tests d'intégration des barèmes /10 /20 /40, Professeurs Principaux,
    indices 1..20 & A..M, Contrôle DESPS/DECO, Recherche 8 critères & Fiches Examens.
    """

    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)

    def test_class_indices_1_to_20_and_a_to_m_and_repartition_auto(self):
        from django_school_management.school_modules.models import (
            CLASS_INDICES,
            CLASS_INDICES_ALPHA,
            CLASS_INDICES_NUMERIC,
            StudentExtendedProfile,
        )

        self.assertEqual(len(CLASS_INDICES_NUMERIC), 20)
        self.assertEqual(CLASS_INDICES_NUMERIC[0], '1')
        self.assertEqual(CLASS_INDICES_NUMERIC[-1], '20')
        self.assertEqual(CLASS_INDICES_ALPHA, list('ABCDEFGHIJKLM'))
        self.assertEqual(len(CLASS_INDICES), 33)

        # Répartition automatique alphabétique jusqu'à M (13 classes)
        resp = self.client.post(reverse('school_modules:repartition_auto'), {
            'department': self.department.pk,
            'num_classes': 13,
            'naming_style': 'alpha',
        })
        self.assertEqual(resp.status_code, 302)
        ext = StudentExtendedProfile.objects.get(student=self.student)
        self.assertIn(ext.classe_indice, CLASS_INDICES_ALPHA)

        # Répartition numérique jusqu'à 20 classes
        resp_num = self.client.post(reverse('school_modules:repartition_auto'), {
            'department': self.department.pk,
            'num_classes': 20,
            'naming_style': 'numeric',
        })
        self.assertEqual(resp_num.status_code, 302)
        ext.refresh_from_db()
        self.assertIn(ext.classe_indice, CLASS_INDICES_NUMERIC)

    def test_grade_scales_10_20_40_validation_and_lock(self):
        from django_school_management.result.models import Result
        from django_school_management.school_modules.models import GradeScaleRecord

        notes_url = reverse('school_modules:notes_hub')

        # 1) Note sur /10 : 8/10 -> 16.00/20
        self.client.post(notes_url, {
            'action': 'save_single',
            'student': self.student.pk,
            'semester': self.semester.pk,
            'subject': self.subject.pk,
            'scale': '10',
            'raw_score': '8',
        })
        res = Result.objects.get(student=self.student, semester=self.semester, subject=self.subject)
        rec = GradeScaleRecord.objects.get(result=res)
        self.assertEqual(rec.scale, 10)
        self.assertEqual(rec.raw_score, Decimal('8.00'))
        self.assertEqual(rec.normalized_20, Decimal('16.00'))
        self.assertEqual(res.total_marks, 16)

        # 2) Hors barème sur /10 (12/10) -> rejeté, conserve 16.00/20
        self.client.post(notes_url, {
            'action': 'save_single',
            'student': self.student.pk,
            'semester': self.semester.pk,
            'subject': self.subject.pk,
            'scale': '10',
            'raw_score': '12',
        })
        rec.refresh_from_db()
        self.assertEqual(rec.normalized_20, Decimal('16.00'))

        # 3) Note sur /40 en saisie classe par classe : 30/40 -> 15.00/20
        self.client.post(notes_url, {
            'action': 'save_class_bulk',
            'semester': self.semester.pk,
            'subject': self.subject.pk,
            'scale': '40',
            f'mark_{self.student.pk}': '30',
        })
        rec.refresh_from_db()
        res.refresh_from_db()
        self.assertEqual(rec.scale, 40)
        self.assertEqual(rec.raw_score, Decimal('30.00'))
        self.assertEqual(rec.normalized_20, Decimal('15.00'))
        self.assertEqual(res.total_marks, 15)

        # 4) Verrouillage du trimestre -> bloque toute modification
        self.client.post(notes_url, {
            'action': 'toggle_lock_trimestre',
            'trimestre': self.semester.number,
        })
        self.client.post(notes_url, {
            'action': 'save_single',
            'student': self.student.pk,
            'semester': self.semester.pk,
            'subject': self.subject.pk,
            'scale': '20',
            'raw_score': '19',
        })
        rec.refresh_from_db()
        self.assertEqual(rec.normalized_20, Decimal('15.00'))

        # 5) Onglets Non classés & Vue annuelle accessibles
        get_resp = self.client.get(notes_url + f'?tab=annual&department={self.department.pk}')
        self.assertEqual(get_resp.status_code, 200)
        self.assertEqual(len(get_resp.context['annual_rows']), 1)
        self.assertEqual(get_resp.context['annual_rows'][0]['annual_avg'], 15.0)

    def test_notes_hub_renders_grade_deadline_date(self):
        # Régression : entry_deadline est un DateField, le format
        # « d/m/Y H:i » levait TypeError dans le template.
        from datetime import date

        from django_school_management.school_modules.models import GradeDeadline

        GradeDeadline.objects.update_or_create(
            trimestre=self.semester.number,
            defaults={'entry_deadline': date(2026, 12, 20)},
        )
        resp = self.client.get(reverse('school_modules:notes_hub'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '20/12/2026')

    def test_professeur_principal_assignment_and_bulletin_display(self):
        # Mode historique avec indice de classe indépendant du niveau.
        self.department.name = '6ème'
        self.department.save(update_fields=['name'])
        from django_school_management.school_modules.models import (
            ProfesseurPrincipal,
            StudentExtendedProfile,
        )

        StudentExtendedProfile.objects.update_or_create(
            student=self.student,
            defaults={'classe_indice': 'M'},
        )
        profs_url = reverse('school_modules:profs_hub')
        resp = self.client.post(profs_url, {
            'action': 'assign_pp',
            'department': self.department.pk,
            'classe_indice': 'M',
            'teacher': self.teacher.pk,
            'ac_session': self.session.pk,
        })
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(
            ProfesseurPrincipal.objects.filter(
                department=self.department, classe_indice='M', teacher=self.teacher
            ).exists()
        )

        # Vérifier l'affichage du PP sur le bulletin imprimable
        bulletin_resp = self.client.get(
            reverse('school_modules:print_document', args=['bulletin']) + f'?student={self.student.pk}'
        )
        self.assertEqual(bulletin_resp.status_code, 200)
        self.assertContains(bulletin_resp, 'Kouassi Jean')

    def test_controle_desps_cross_check_and_export(self):
        from django_school_management.result.models import Result
        from django_school_management.school_modules.models import DespsCrossCheckRun

        Result.objects.create(
            student=self.student,
            semester=self.semester,
            subject=self.subject,
            theory_marks=14,
            practical_marks=0,
        )
        csv_data = (
            'matricule;nom;classe;statut;moyenne\n'
            'MAT001;KONE AWA;6ème A;Non Affecté;12.00\n'
            'MAT999;INCONNU EXTERNE;3ème 1;Affecté;11.50\n'
        ).encode('utf-8')
        upload = SimpleUploadedFile('desps.csv', csv_data, content_type='text/csv')

        url = reverse('school_modules:controle_desps')
        resp = self.client.post(url, {
            'check_type': 'complet',
            'source_label': 'DESPS',
            'external_file': upload,
        })
        self.assertEqual(resp.status_code, 302)
        run = DespsCrossCheckRun.objects.first()
        self.assertIsNotNone(run)
        self.assertEqual(run.total_school, 1)
        self.assertEqual(run.total_external, 2)
        self.assertEqual(len(run.missing_in_school), 1)
        self.assertEqual(len(run.discrepancies), 1)

        exp_resp = self.client.get(f'{url}?export_run={run.pk}')
        self.assertEqual(exp_resp.status_code, 200)
        self.assertIn('text/csv', exp_resp['Content-Type'])

    def test_recherche_globale_all_8_criteria_and_staff(self):
        from django_school_management.school_modules.models import StudentExtendedProfile

        StudentExtendedProfile.objects.update_or_create(
            student=self.student,
            defaults={
                'nationalite': 'IVOIRIENNE',
                'statut_affecte': 'Affecté',
                'classe_indice': '20',
                'whatsapp_correspondant': '+2250700000002',
            },
        )
        url = reverse('school_modules:recherche_globale')
        criteria_queries = [
            {'criterion': 'nom', 'q_nom': 'Koné'},
            {'criterion': 'nationalite', 'nat_choice': 'IVOIRIENNE', 'statut': 'Affecté'},
            {'criterion': 'idee', 'q_idee': 'MAT001'},
            {'criterion': 'matricule', 'q_matricule': 'MAT001'},
            {'criterion': 'contact_parent', 'q_contact': '0700000002'},
            {'criterion': 'ordre', 'ordre_enseignement': 'SECONDAIRE GENERAL'},
            {'criterion': 'classe', 'department': self.department.pk, 'classe_indice': '20'},
            {'criterion': 'periode'},
        ]
        for params in criteria_queries:
            q_params = {'target': 'eleves', 'searched': '1', **params}
            r = self.client.get(url, q_params)
            self.assertEqual(r.status_code, 200)
            self.assertGreaterEqual(len(r.context['student_results']), 1, f"Échec sur {params}")

        staff_resp = self.client.get(url, {'target': 'personnels', 'searched': '1', 'q_staff': 'Kouassi'})
        self.assertEqual(staff_resp.status_code, 200)
        self.assertGreaterEqual(len(staff_resp.context['staff_results']), 1)

    def test_fiches_examens_centers_import_print_and_rest_apis(self):
        from django_school_management.school_modules.models import DecoExamCandidate, ExamCenter

        url = reverse('school_modules:fiches_examens')
        self.client.post(url, {
            'action': 'add_center',
            'name': 'LYCEE MODERNE COCODY',
            'exam_type': 'BEPC',
            'city': 'ABIDJAN',
        })
        center = ExamCenter.objects.get(exam_type='BEPC')

        deco_csv = (
            'matricule;nom;numero_table;date_naissance;lieu_naissance;sexe;serie\n'
            '25CI0001;KONE AWA;BEP-0001;14/03/2011;ABIDJAN;F;\n'
        ).encode('utf-8')
        self.client.post(url, {
            'action': 'import_deco_file',
            'exam_type': 'BEPC',
            'center': center.pk,
            'deco_file': SimpleUploadedFile('deco.csv', deco_csv, content_type='text/csv'),
        })
        self.assertEqual(DecoExamCandidate.objects.filter(exam_type='BEPC').count(), 1)

        bord_resp = self.client.get(reverse('school_modules:print_examen_doc', args=['bordereau', 'BEPC']))
        self.assertEqual(bord_resp.status_code, 200)
        self.assertContains(bord_resp, 'BEP-0001')

        etiq_resp = self.client.get(reverse('school_modules:print_examen_doc', args=['etiquettes', 'BEPC']))
        self.assertEqual(etiq_resp.status_code, 200)
        self.assertContains(etiq_resp, 'KONE AWA')

        # Vérifier les nouvelles APIs REST
        self.client.force_authenticate(user=self.user)
        for endpoint in (
            '/api/v1/modules/professeurs-principaux/',
            '/api/v1/modules/grade-scales/',
            '/api/v1/modules/exam-centers/',
            '/api/v1/modules/exam-candidates/',
            '/api/v1/modules/desps-checks/',
            '/api/v1/modules/search/?q=Koné',
        ):
            api_resp = self.client.get(endpoint)
            self.assertEqual(api_resp.status_code, status.HTTP_200_OK, f"Échec API {endpoint}")

    def test_weighted_bulletin_remontee_desps_bulk_lv2_archives_and_preparametrage(self):
        from django_school_management.result.models import Result
        from django_school_management.school_modules.models import StudentExtendedProfile

        subj2 = Subject.objects.create(
            name='Français',
            subject_code=102,
            instructor=self.teacher,
            theory_marks=20,
            practical_marks=0,
            created_by=self.user,
        )
        # Mathématiques (coef 4) = 16/20 ; Français (coef 2) = 10/20 -> Moyenne pondérée = (64+20)/6 = 14.00/20
        SubjectCoefficient.objects.create(department=self.department, subject=self.subject, coefficient=Decimal('4'))
        SubjectCoefficient.objects.create(department=self.department, subject=subj2, coefficient=Decimal('2'))
        Result.objects.create(student=self.student, semester=self.semester, subject=self.subject, theory_marks=16, practical_marks=0)
        Result.objects.create(student=self.student, semester=self.semester, subject=subj2, theory_marks=10, practical_marks=0)

        bul = self.client.get(
            reverse('school_modules:print_document', args=['bulletin']) + f'?student={self.student.pk}'
        )
        self.assertEqual(bul.status_code, 200)
        self.assertEqual(bul.context['student_cards'][0]['average'], 14.0)
        self.assertEqual(bul.context['student_cards'][0]['total_coeffs'], 6)

        # Remontée DESPS (aperçu + export)
        rem_url = reverse('school_modules:remontee_desps')
        rem_get = self.client.get(rem_url)
        self.assertEqual(rem_get.status_code, 200)
        self.assertEqual(len(rem_get.context['ready_rows']), 1)
        rem_exp = self.client.post(rem_url, {'action': 'export_desps', 'semester': self.semester.pk})
        self.assertEqual(rem_exp.status_code, 200)

        # Édition groupée Matricules, Indices (1..20 / A..M) & LV2
        bulk_url = reverse('school_modules:edition_rapide_lv2_matricules')
        self.client.post(bulk_url, {
            'action': 'save_bulk_profiles',
            'student_ids': [str(self.student.pk)],
            f'mat_{self.student.pk}': '25CI8888',
            f'ind_{self.student.pk}': '20',
            f'lv2_{self.student.pk}': 'Espagnol',
            f'stat_{self.student.pk}': 'Affecté',
        })
        self.student.refresh_from_db()
        ext = StudentExtendedProfile.objects.get(student=self.student)
        self.assertEqual(self.student.registration_number, '25CI8888')
        self.assertEqual(ext.classe_indice, '20')
        self.assertEqual(ext.lv2, 'Espagnol')

        # Diagnostic images PDF & Fiche digitalisée pré-paramétrage
        self.assertEqual(self.client.get(reverse('school_modules:diagnostic_images_pdf')).status_code, 200)
        self.assertEqual(self.client.get(reverse('school_modules:fiche_preparametrage')).status_code, 200)

        # Archives : ajout d'un nouveau login d'accès aux archives + relance SMS impayés
        arch_url = reverse('school_modules:archives_hub')
        self.client.post(arch_url, {
            'action': 'add_archive_login',
            'username': 'censeur_archives',
            'password': 'ArchivePass123!',
            'full_name': 'Censeur Archives',
        })
        self.assertTrue(User.objects.filter(username='censeur_archives').exists())

        self.client.post(reverse('school_modules:comptabilite_hub'), {'action': 'send_bulk_arrears_sms'})
        self.assertGreaterEqual(SMSMessage.objects.filter(category='relance').count(), 1)

    def test_granular_user_rights_droit_php_and_21_excel_csv_exports(self):
        from django_school_management.school_modules.models import UserModulePermission

        access_url = reverse('school_modules:user_access')
        # 1. Créer un compte agent
        self.client.post(access_url, {
            'action': 'create_user',
            'username': 'econome_test',
            'full_name': 'Kouadio Marc',
            'email': 'econome@ecole.ci',
            'password': 'Password123!',
            'user_type': 'econome',
        })
        agent = User.objects.get(username='econome_test')
        self.assertTrue(agent.is_active)

        # 2. Attribuer les droits granulaires + accès archives
        self.client.post(access_url, {
            'action': 'save_privileges',
            'user_id': agent.pk,
            'user_type': 'econome',
            'modules': ['comptabilite', 'exports_excel', 'recherche'],
            'can_create': 'on',
            'can_edit': 'on',
            'can_print': 'on',
            'can_export': 'on',
        })
        perm = UserModulePermission.objects.get(user=agent)
        self.assertEqual(set(perm.allowed_modules), {'comptabilite', 'exports_excel', 'recherche'})
        self.assertFalse(perm.can_delete)

        self.client.post(access_url, {
            'action': 'grant_archive_access',
            'user_id': agent.pk,
            'archive_year': '2024 - 2025',
        })
        perm.refresh_from_db()
        self.assertIn('2024 - 2025', perm.archive_sessions)

        # 3. Matrice voir_droits_privileges
        priv_resp = self.client.get(reverse('school_modules:user_privileges'))
        self.assertEqual(priv_resp.status_code, 200)
        self.assertContains(priv_resp, 'econome_test')

        # 4. Retrait des droits puis suppression totale
        self.client.post(access_url, {'action': 'revoke_rights', 'user_id': agent.pk})
        perm.refresh_from_db()
        self.assertEqual(perm.allowed_modules, [])

        self.client.post(access_url, {'action': 'delete_user', 'user_id': agent.pk})
        self.assertFalse(User.objects.filter(username='econome_test').exists())

        # 5. Exports Excel & CSV (DESPS, CIO Fin d'année, Boursiers, PP, Saisie Moyenne)
        exp_url = reverse('school_modules:exports_excel_hub')
        for exp_type in ('desps_moyennes', 'cio_fin_annee', 'boursiers_classe', 'personnels_pp', 'saisie_moyenne'):
            r_xlsx = self.client.post(exp_url, {'export_type': exp_type, 'file_format': 'xlsx', 'trimestre': '1'})
            self.assertEqual(r_xlsx.status_code, 200, f"Échec export xlsx {exp_type}")
            r_csv = self.client.post(exp_url, {'export_type': exp_type, 'file_format': 'csv', 'trimestre': '1'})
            self.assertEqual(r_csv.status_code, 200, f"Échec export csv {exp_type}")
            self.assertIn('text/csv', r_csv['Content-Type'])



