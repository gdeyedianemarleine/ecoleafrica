"""Transferts entre écoles, dérogations, caisse et cloisonnement des dossiers d'élèves."""
from datetime import date

from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Department
from django_school_management.students.models import AdmissionStudent, Student

from .models import (
    CashRegisterSession, ReenrollmentDerogation, StudentTransferRequest, TuitionPayment, UserSchoolMembership,
)
from .test_logique_scolarite import ScolariteCase
from .test_modules_ecole import url
from .transfers import departed

CLASSROOM = dict(niveau_label='6ème', classe_indice='A', statut_affecte='Affecté')


class TwoSchools(ScolariteCase):
    def setUp(self):
        super().setUp()
        self.head = self.other_user
        self.head.institute, self.head.requested_role = self.other, 'admin'
        self.head.save()
        UserSchoolMembership.objects.get_or_create(user=self.head, institute=self.other, defaults=dict(role='admin'))
        for school in (self.institute, self.other):
            school.current_session = self.session
            school.save()
        self.student.registration_number = 'MAT-77'
        self.student.save()
        self.person = self.student.admission_student
        self.person.date_of_birth = date(2013, 5, 4)
        self.person.save()
        self.page = url('transferts_eleves')


class TransferTests(TwoSchools):
    def ask(self, student=None, by=None, to=None):
        self.client.force_login(by or self.user)
        self.client.post(self.page, dict(
            action='create_transfer', student_id=(student or self.student).pk, to_institute=(to or self.other).pk))
        return StudentTransferRequest.objects.order_by('-pk').first()

    def decide(self, transfer, by=None, action='approve', **data):
        self.client.force_login(by or self.head)
        return self.client.post(self.page, {**CLASSROOM, 'action': action, 'transfer_id': transfer.pk, **data})

    def test_pupil_leaves_one_school_and_joins_the_other(self):
        payment = TuitionPayment.objects.create(
            student=self.student, amount=5000, receipt_number='R-T', payment_type='inscription')
        transfer = self.ask()
        self.assertContains(self.client.get(self.page), self.person.name)
        self.decide(transfer)
        transfer.refresh_from_db()
        old, new = Student._base_manager.get(pk=self.student.pk), transfer.new_student
        self.assertEqual((old.is_dropped, old.registration_number, transfer.matricule), (True, None, 'MAT-77'))
        self.assertEqual((new.registration_number, new.is_dropped, new.ac_session), ('MAT-77', False, self.session))
        self.assertEqual(new.admission_student.choosen_department.institute, self.other)
        self.assertEqual(new.admission_student.name, self.person.name)
        self.assertEqual((new.extended_profile.niveau_label, new.extended_profile.statut_affecte), ('6ème', 'Affecté'))
        self.assertEqual(new.extended_profile.etablissement_anterieur, self.institute.name)
        payment.refresh_from_db()
        self.assertEqual(payment.student_id, old.pk)
        self.assertFalse(new.tuition_payments.exists())
        self.client.force_login(self.user)
        self.assertContains(self.client.get(url('finance_list', 'abandons')), 'Transféré')
        self.assertEqual(self.client.get(self.page).status_code, 200)

    def test_class_is_required_and_refusal_changes_nothing(self):
        transfer = self.ask()
        for bad in (dict(niveau_label=''), dict(classe_indice='ZZZ'), dict(statut_affecte='')):
            self.assertIn('Choisissez', self.texts(self.decide(transfer, **bad)))
        self.decide(transfer, action='reject')
        transfer.refresh_from_db()
        self.student.refresh_from_db()
        self.assertEqual((transfer.status, self.student.is_dropped, self.student.registration_number),
                         ('rejected', False, 'MAT-77'))
        self.assertEqual(self.decide(transfer).status_code, 404)

    def test_origin_cannot_take_the_pupil_back_alone(self):
        self.decide(self.ask())
        self.client.force_login(self.user)
        self.client.post(url('comptabilite_hub'), dict(action='reinstate', student_id=self.student.pk))
        self.client.post(reverse('students:update_student', args=[self.student.pk]),
                         dict(semester=self.semester.pk, roll='1'))
        self.assertTrue(Student._base_manager.get(pk=self.student.pk).is_dropped)

    def test_return_reopens_the_first_record(self):
        first = self.ask()
        self.decide(first)
        first.refresh_from_db()
        back = self.ask(first.new_student, by=self.head, to=self.institute)
        self.decide(back, by=self.user)
        back.refresh_from_db()
        self.assertEqual(back.new_student, self.student)
        mine = Student._base_manager.get(pk=self.student.pk)
        self.assertEqual((mine.is_dropped, mine.registration_number), (False, 'MAT-77'))
        self.assertFalse(departed(Student._base_manager.filter(pk=mine.pk)).exists())
        self.assertTrue(departed(Student._base_manager.filter(pk=first.new_student_id)).exists())
        again = self.ask()
        self.decide(again)
        again.refresh_from_db()
        self.assertEqual(again.new_student_id, first.new_student_id)

    def test_transfer_accepted_before_this_version_can_be_completed(self):
        transfer = StudentTransferRequest.objects.create(
            student=self.student, from_institute=self.institute, to_institute=self.other, status='approved',
            processed_at=timezone.now())
        self.client.force_login(self.head)
        self.assertContains(self.client.get(self.page), 'dossier à terminer')
        self.decide(transfer)
        transfer.refresh_from_db()
        self.assertEqual(transfer.new_student.registration_number, 'MAT-77')

    def test_pupil_already_enrolled_by_hand_is_not_duplicated(self):
        room = Department.objects.create(name='6ème B', short_name='6B', code=877, institute=self.other)
        there = self.pupil(self.person.name, department=room)
        AdmissionStudent.objects.filter(pk=there.admission_student_id).update(date_of_birth=self.person.date_of_birth)
        transfer = self.ask()
        self.decide(transfer)
        transfer.refresh_from_db()
        self.assertEqual(transfer.new_student, there)
        there.refresh_from_db()
        self.assertEqual((there.registration_number, there.batch.department), ('MAT-77', room))


class DerogationTests(TwoSchools):
    def test_author_cannot_approve(self):
        year = AcademicSession.objects.create(year=2026, created_by=self.user)
        row = ReenrollmentDerogation.objects.create(
            institute=self.institute, student=self.student, from_session=self.session, to_session=year,
            from_level='6ème', requested_level='5ème', reason='R', official_reference='PV', requested_by=self.user)
        page, data = url('reinscription_admin'), dict(action='approve_derogation', derogation_id=row.pk)
        self.assertNotContains(self.client.get(page), 'value="approve_derogation"')
        self.assertIn('autre personne', self.texts(self.client.post(page, data)))
        row.refresh_from_db()
        self.assertEqual(row.status, 'pending')
        self.head.institute = self.institute
        self.head.save()
        UserSchoolMembership.objects.filter(user=self.head).update(institute=self.institute)
        self.client.force_login(self.head)
        self.client.post(page, data)
        row.refresh_from_db()
        self.assertEqual((row.status, row.approved_by), ('approved', self.head))

    def test_decided_request_is_frozen_and_editor_becomes_author(self):
        from rest_framework.test import APIClient
        year = AcademicSession.objects.create(year=2026, created_by=self.user)
        row = ReenrollmentDerogation.objects.create(
            institute=self.institute, student=self.student, from_session=self.session, to_session=year,
            from_level='6ème', requested_level='5ème', reason='R', official_reference='PV', requested_by=self.head)
        client = APIClient()
        client.force_authenticate(self.user)
        path = f'/api/v1/modules/reenrollment-derogations/{row.pk}/'
        self.assertEqual(client.patch(path, dict(requested_level='4ème')).status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.requested_by, self.user)
        ReenrollmentDerogation.objects.filter(pk=row.pk).update(status='approved')
        self.assertEqual(client.patch(path, dict(requested_level='3ème')).status_code, 400)
        self.assertEqual(client.delete(path).status_code, 400)


class CashTests(TwoSchools):
    def test_register_never_goes_below_zero(self):
        cash = CashRegisterSession.objects.create(
            institute=self.institute, opened_by=self.user, session_date=timezone.localdate(), starting_balance=1000)
        path = url('cash_movement_create', cash.pk)
        send = lambda kind, amount: self.client.post(path, dict(movement_type=kind, amount=amount, description='X'))
        self.assertContains(send('outflow', 1001), 'La caisse contient 1000 FCFA')
        self.assertEqual(send('outflow', 1000).status_code, 302)
        self.assertEqual(send('outflow', 1).status_code, 200)
        send('inflow', 300)
        send('outflow', 200)
        self.assertEqual(cash.current_balance, 100)


class PupilIsolationTests(TwoSchools):
    def test_other_school_cannot_open_or_change_a_record(self):
        self.client.force_login(self.head)
        pupil, person = self.student.pk, self.person.pk
        for name, pk in (('update_student', pupil), ('student_details', pupil), ('delete_student', pupil),
                         ('admit_student', person), ('update_online_registrant', person),
                         ('reject_applicant', person), ('add_counseling_data', person)):
            for method in (self.client.get, self.client.post):
                reply = method(reverse('students:' + name, args=[pk]), dict(roll='X', semester=self.semester.pk))
                self.assertNotContains(reply, self.person.name, status_code=reply.status_code)
                self.assertIn(reply.status_code, (302, 404, 405) if name == 'student_details' else (404,), name)
        self.assertEqual(self.client.post(
            reverse('students:mark_as_paid_or_unpaid'), dict(registrant_id=person)).status_code, 404)
        self.student.refresh_from_db()
        self.person.refresh_from_db()
        self.assertNotEqual(self.student.roll, 'X')
        self.assertFalse(self.person.rejected)

    def test_own_school_keeps_access_and_removal_is_reversible(self):
        edit = reverse('students:update_student', args=[self.student.pk])
        self.assertEqual(self.client.get(edit).status_code, 200)
        self.assertEqual(self.client.post(edit, dict(roll='12', semester='')).status_code, 200)
        self.assertEqual(self.client.post(edit, dict(roll='12', semester=self.semester.pk)).status_code, 302)
        remove = reverse('students:delete_student', args=[self.student.pk])
        self.assertContains(self.client.get(remove), 'conservés')
        self.student.refresh_from_db()
        self.assertEqual((self.student.roll, self.student.is_dropped), ('12', False))
        self.client.post(remove)
        self.assertTrue(Student._base_manager.get(pk=self.student.pk).is_dropped)
        for name in ('students_dashboard_index', 'all_applicants', 'paid_registrants', 'unpaid_registrants',
                     'rejected_registrants', 'admission_confirmation', 'yearly_graph_api', 'add_student'):
            self.assertEqual(self.client.get(reverse('students:' + name), follow=True).status_code, 200, name)
