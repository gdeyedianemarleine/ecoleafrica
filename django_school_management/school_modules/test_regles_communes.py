"""Une même règle dans tous les modules : primaire hors des trimestres, moyenne annuelle, rang, effectif maximum."""
from decimal import Decimal

from django.urls import reverse

from django_school_management.academics.models import Batch, Semester
from django_school_management.result.models import Result
from django_school_management.students.models import AdmissionStudent, Student
from .bulletins import annual_cards, pupils
from .models import AnnualAcademicResult, ClassCapacity
from .services_reinscription import compute_and_sync_annual_results
from .test_modules_ecole import url
from .test_primaire import PrimaryCase
from .workspace import workspace


class CommonRuleTests(PrimaryCase):
    def setUp(self):
        super().setUp()
        self.terms = [Semester.objects.get_or_create(number=n, defaults={'created_by': self.user})[0] for n in (1, 2, 3)]

    def marks(self, student, *values):
        for term, value in zip(self.terms, values):
            Result.objects.update_or_create(student=student, subject=self.subject, semester=term,
                                            defaults={'theory_marks': value})

    def cards(self, department):
        space = workspace(self.client.get(url('notes_hub')).wsgi_request)
        return annual_cards(space, list(pupils(space).filter(admission_student__choosen_department=department)))

    def result(self, student, **options):
        compute_and_sync_annual_results(self.institute, self.session, self.user, **options)
        return AnnualAcademicResult.objects.filter(student=student).first()

    def test_primary_never_gets_term_marks(self):
        pupil = self.pupil(self.cm2, 'Élève CM2')
        self.client.post(url('notes_hub'), dict(
            action='save_single', student=pupil.pk, semester=self.terms[0].pk, subject=self.subject.pk,
            theory_marks='14', scale='20'))
        self.assertFalse(Result.objects.filter(student=pupil).exists())
        page = self.client.get(url('notes_hub'))
        self.assertNotIn(pupil.pk, [row['student'].pk for row in page.context['annual_rows']])
        self.assertContains(page, url('primaire_compositions'))
        # D'anciennes notes sur 20 ne publient plus de décision.
        self.marks(pupil, 14, 14, 14)
        self.assertIsNone(self.result(pupil, publish=True))

    def test_validated_average_without_terms_reaches_every_document(self):
        pupil = self.pupil(self.cm2, 'Élève CM2')
        AnnualAcademicResult.objects.create(
            institute=self.institute, student=pupil, academic_session=self.session, level_code='CM2', mga=16,
            council_decision='admis', council_closed=True, validation_status='validated')
        card, = [c for c in self.cards(self.cm2) if c['student'].pk == pupil.pk]
        self.assertEqual((card['average'], card['rank']), (Decimal(16), 1))

    def test_no_annual_average_without_three_terms(self):
        self.marks(self.student, 16)
        result = self.result(self.student)
        self.assertEqual((result.avg_t1, result.mga), (16, None))
        data = dict(action='upsert_result', student_id=self.student.pk, session_id=self.session.pk, level_code='6ème',
                    avg_t1='12', avg_t2='12', mga='15', council_decision='admis', council_closed='on',
                    validation_status='validated')
        page = self.client.post(url('reinscription_admin'), data, follow=True)
        self.assertContains(page, 'Un trimestre manque')
        result.refresh_from_db()
        self.assertFalse(result.is_published)

    def test_annual_rank_is_the_rank_of_the_class(self):
        other = self.pupil(self.classroom('6e Y', 990), 'Autre classe')
        self.marks(self.student, 10, 10, 10)
        self.marks(other, 15, 15, 15)
        result = self.result(self.student)
        self.assertEqual((result.annual_rank, result.class_size), (1, 1))

    def test_applicant_respects_capacity_and_existing_group(self):
        room = self.classroom('5e Q', 991)
        group = Batch.objects.create(department=room, year=self.session, number=2)

        def applicant(name):
            return AdmissionStudent.objects.create(
                name=name, department_choice=room, choosen_department=room, admitted=True, paid=True,
                fathers_name='P', mothers_name='M', current_address='A', mobile_number='0700000000',
                guardian_mobile_number='0700000000', email=f'{name}@x.ci')
        first, second = applicant('un'), applicant('deux')
        ClassCapacity.objects.create(department=room, max_students=1)
        self.client.post(reverse('students:admission_confirmation'), {'registrant_choice': [first.pk, second.pk]})
        self.assertEqual(Student.objects.filter(admission_student__choosen_department=room).count(), 1)
        self.assertEqual(list(Batch.objects.filter(department=room)), [group])
