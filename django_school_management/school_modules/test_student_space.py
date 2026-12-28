"""Dossier élève, espace de l'élève, candidatures et droits des anciennes adresses."""
from datetime import time

from django.urls import reverse

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester, Subject
from django_school_management.financial_documents.models import IssuedFinancialDocument
from django_school_management.result.models import Result
from django_school_management.students.models import AdmissionStudent, Student
from .models import ClassCapacity, TeacherAssignment, TimetableSlot, TuitionPayment
from .test_modules_ecole import SchoolCase, url


class StudentSpaceTests(SchoolCase):
    def setUp(self):
        super().setUp()
        self.institute.current_session = self.session
        self.institute.save()
        self.second = Subject.objects.create(name='Musique', subject_code=222, theory_marks=20, practical_marks=0,
                                             created_by=self.user)
        for subject, mark in ((self.subject, 12), (self.second, 16)):
            Result.objects.create(student=self.student, semester=self.semester, subject=subject, theory_marks=mark,
                                  practical_marks=0)
        TimetableSlot.objects.create(department=self.department, subject=self.subject, teacher=self.teacher,
                                     day_of_week=1, start_time=time(8), end_time=time(9))
        self.pupil = self.agent('eleve', 'student')
        self.pupil.employee_or_student_id = self.student.registration_number
        self.pupil.save()
        self.dossier = url('student_dossier', self.student.pk)

    def test_dossier_shows_marks_and_timetable(self):
        page = self.client.get(self.dossier)
        self.assertContains(page, self.subject.name)
        self.assertContains(page, 'Moyenne 14,00/20')
        self.assertContains(page, '08:00 – 09:00')
        self.assertRedirects(self.client.get(reverse('students:student_sis', args=[self.student.pk])), self.dossier)

    def test_teacher_only_reads_own_subjects(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        TeacherAssignment.objects.create(teacher=self.teacher, department=self.department, subject=self.subject)
        self.client.force_login(self.other_user)
        page = self.client.get(self.dossier)
        self.assertContains(page, self.subject.name)
        self.assertNotContains(page, 'Musique')
        self.assertNotContains(page, 'Moyenne')

    def test_educator_and_secretary_read_no_marks(self):
        for role in ('educateur', 'secretaire'):
            self.client.force_login(self.agent(role, role))
            page = self.client.get(self.dossier)
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, 'Musique')
            self.assertNotContains(page, 'id="notes"')

    def test_student_reads_only_own_file(self):
        self.client.force_login(self.pupil)
        old = reverse('students:student_my_portal', args=[self.student.registration_number])
        self.assertRedirects(self.client.get(old), url('my_schooling'))
        self.assertEqual(self.client.get(reverse('students:student_my_portal', args=['EXT099'])).status_code, 404)
        self.assertContains(self.client.get(url('my_schooling')), 'Musique')
        for tab, text in (('absences', 'Appels quotidiens'), ('devoirs', 'Travail de la classe'),
                          ('planning', '08:00 – 09:00'), ('paiements', 'Solde des factures')):
            self.assertContains(self.client.get(url('my_schooling'), {'onglet': tab}), text)
        self.assertEqual(self.client.get(self.dossier).status_code, 403)
        self.assertEqual(self.client.get(url('my_schooling'), {'onglet': 'autre'}).status_code, 403)

    def test_portal_is_for_students(self):
        self.assertEqual(self.client.get(url('my_schooling')).status_code, 403)
        self.pupil.employee_or_student_id = 'INCONNU'
        self.pupil.save()
        self.client.force_login(self.pupil)
        self.assertContains(self.client.get(url('my_schooling')), 'relié à aucun élève')

    def test_cancelled_receipt_has_no_dead_link(self):
        payment = TuitionPayment.objects.create(student=self.student, amount=5000, receipt_number='ANN-1',
                                                ac_session=self.session)
        pdf = reverse('financial_documents:receipt_pdf_from_payment', args=[payment.pk])
        self.assertEqual(self.client.get(pdf).status_code, 200)
        pages = [reverse('financial_documents:receipts_list'), url('print_receipt', payment.pk),
                 url('comptabilite_hub'), url('student_statement', self.student.pk)]
        for page in pages:
            self.assertContains(self.client.get(page), pdf)
        IssuedFinancialDocument.objects.update(status=IssuedFinancialDocument.STATUS_CANCELLED)
        for page in pages:
            reply = self.client.get(page)
            self.assertNotContains(reply, pdf)
            self.assertContains(reply, 'annulé')


class ApplicantTests(SchoolCase):
    def applicant(self, name, department, **extra):
        return AdmissionStudent.objects.create(
            name=name, fathers_name='P', mothers_name='M', email='c@y.test', current_address='A',
            permanent_address='A', mobile_number='0700000001', guardian_mobile_number='0700000002',
            department_choice=department, choosen_department=department,
            **{'admitted': True, 'paid': True, **extra})

    def enrol(self, *people):
        return self.client.post(reverse('students:admission_confirmation'),
                                {'registrant_choice': [p.pk for p in people]}, follow=True)

    def test_lists_and_enrolment_stay_in_the_school(self):
        own = self.applicant('Traoré Issa', self.department)
        other = self.applicant('Autre Candidat', self.foreign_department)
        waiting = self.applicant('Yao Marie', self.department, admitted=False)
        page = self.client.get(reverse('students:admitted_student_list'))
        self.assertContains(page, 'Traoré Issa')
        self.assertNotContains(page, 'Autre Candidat')
        self.assertNotContains(page, 'Yao Marie')
        self.enrol(own, other, waiting)
        student = Student.objects.get(admission_student=own)
        self.assertEqual((student.ac_session, student.batch.department), (self.session, self.department))
        self.assertFalse(Student.objects.filter(admission_student__in=[other, waiting]).exists())
        self.enrol(own)
        self.assertEqual(Student.objects.filter(admission_student=own).count(), 1)

    def test_class_limit(self):
        ClassCapacity.objects.create(department=self.department, ac_session=self.session, max_students=1)
        own = self.applicant('Traoré Issa', self.department)
        self.assertContains(self.enrol(own), 'effectif maximum')
        self.assertFalse(Student.objects.filter(admission_student=own).exists())

    def test_payment_mark_and_old_filters(self):
        person = self.applicant('Traoré Issa', self.department, admitted=False, paid=False)
        mark = reverse('students:mark_as_paid_or_unpaid')
        self.assertRedirects(self.client.get(mark), reverse('students:all_applicants'))
        self.assertContains(self.client.get(reverse('students:unpaid_registrants'), follow=True), 'Traoré Issa')
        self.client.post(mark, {'registrant_id': person.pk}, follow=True)
        person.refresh_from_db()
        self.assertTrue(person.paid)
        self.assertNotContains(self.client.get(reverse('students:unpaid_registrants'), follow=True), 'Traoré Issa')

    def test_monthly_report(self):
        self.applicant('Traoré Issa', self.department)
        report = reverse('students:counsel_monthly_report')
        self.assertContains(self.client.get(report), self.department.name)
        self.assertNotContains(self.client.get(report), self.foreign_department.name)
        self.assertContains(self.client.get(report, {'mois': '2020-02'}), 'février 2020')
        pdf = self.client.get(reverse('students:counsel_monthly_report_typed', args=['pdf']))
        self.assertTrue(pdf.content.startswith(b'%PDF'))

    def test_batches_are_private(self):
        path = lambda code: reverse('students:get_json_batch_data', args=[code])
        self.assertEqual(self.client.get(path(self.foreign_department.code)).json(), {'data': []})
        self.assertEqual(len(self.client.get(path(self.department.code)).json()['data']), 1)
        self.client.logout()
        self.assertEqual(self.client.get(path(self.department.code)).status_code, 302)


class LegacyWriteTests(SchoolCase):
    """Un administrateur de l'école A ne modifie rien dans l'école B par une ancienne adresse."""

    def state(self):
        return [list(model.objects.order_by('pk').values()) for model in
                (Department, Batch, Semester, AcademicSession, Subject)]

    def test_academics(self):
        foreign_batch = Batch.objects.get(department=self.foreign_department)
        targets = {'dept': self.foreign_department, 'department': self.foreign_department, 'batch': foreign_batch,
                   'semester': self.semester, 'academic_session': self.session, 'subject': self.subject,
                   'academic_session_current': self.session}
        data = dict(name='PIRATE', short_name='PIR', code=999, number=8, year=self.session.pk,
                    department=self.foreign_department.pk, subject_code=999, theory_marks=20, practical_marks=0,
                    institute=self.institute.pk)
        before = self.state()
        for action in ('create', 'update', 'delete', 'set'):
            for kind, target in targets.items():
                name = f'academics:{action}_{kind}'
                try:
                    path = reverse(name) if action == 'create' else reverse(name, args=[target.pk])
                except Exception:
                    continue
                reply = self.client.post(path, data)
                self.assertIn(reply.status_code, (200, 302, 403, 404, 405), name)
                self.assertEqual(self.state(), before, name)

    def test_accounts(self):
        waiting = self.agent('candidat', 'secretaire', self.other)
        waiting.approval_status = 'p'
        waiting.save()
        self.assertNotContains(self.client.get(reverse('account:user_requests')), 'candidat')
        self.assertEqual(self.client.post(
            reverse('account:user_approval', kwargs={'pk': waiting.pk, 'approved': 1})).status_code, 404)
        waiting.institute = self.institute
        waiting.save()
        self.assertContains(self.client.get(reverse('account:user_requests')), 'candidat')
        self.client.force_login(self.agent('sec', 'secretaire'))
        self.assertEqual(self.client.get(reverse('account:user_requests')).status_code, 403)
