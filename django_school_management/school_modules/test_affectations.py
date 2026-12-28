"""Parcours du responsable pédagogique, de l'aperçu au contrôle du registre."""
from datetime import time

from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import SubjectGroup
from django_school_management.teachers.models import Teacher
from .models import TeacherAssignment, TimetableSlot, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class AffectationsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:profs_hub')
        self.other = Teacher.objects.create(
            employee_id='EMP-002', name='Marie Touré', designation=self.designation,
            institute=self.institute,
        )
        self.data = dict(
            action='assign_bulk', ecole=self.institute.pk, teacher=self.teacher.pk,
            department=[self.department.pk], subjects=[self.subject.pk],
        )

    def assign(self):
        self.assertRedirects(self.client.post(self.url, self.data), self.url)
        return TeacherAssignment.objects.get()

    def transfer(self, item):
        return self.client.post(self.url, dict(
            action='replace_teacher', ecole=self.institute.pk, assignment_id=item.pk,
            ancien=self.teacher.pk, teacher=self.other.pk,
        ))

    def test_preview_does_not_write_and_distinguishes_duplicate(self):
        preview = dict(self.data, action='preview_bulk')
        response = self.client.post(self.url, preview)
        self.assertEqual(response.context['preview'], [(self.department, self.subject, False)])
        self.assertFalse(TeacherAssignment.objects.exists())
        self.assign()
        response = self.client.post(self.url, preview)
        self.assertEqual(response.context['preview'], [(self.department, self.subject, True)])
        self.assign()
        self.assertEqual(TeacherAssignment.objects.count(), 1)

    def test_conflict_prevents_partial_batch(self):
        other_class = Department.objects.create(
            name='6ème B', short_name='6B', code=602, institute=self.institute,
        )
        TeacherAssignment.objects.create(teacher=self.other, subject=self.subject, department=other_class)
        data = dict(self.data, department=[self.department.pk, other_class.pk])
        for action in ['preview_bulk', 'assign_bulk']:
            self.assertContains(self.client.post(self.url, dict(data, action=action)),
                                'Aucune affectation du lot enregistrée')
            self.assertFalse(TeacherAssignment.objects.filter(teacher=self.teacher).exists())

    def test_transfer_rejects_stale_submission(self):
        item = self.assign()
        self.assertRedirects(self.transfer(item), self.url)
        item.refresh_from_db()
        self.assertEqual(item.teacher, self.other)
        self.assertContains(self.transfer(item), 'Cette affectation a changé')
        self.assertEqual(TeacherAssignment.objects.get().teacher, self.other)

    def test_planned_lesson_prevents_transfer(self):
        item = self.assign()
        TimetableSlot.objects.create(
            teacher=self.teacher, department=self.department, subject=self.subject,
            day_of_week=1, start_time=time(8), end_time=time(9),
        )
        self.assertContains(self.transfer(item), 'Des cours sont planifiés')
        self.assertEqual(TeacherAssignment.objects.get().teacher, self.teacher)

    def test_create_permission_does_not_grant_edit_or_delete(self):
        UserModulePermission.objects.create(
            user=self.user, allowed_modules=['profs'], can_create=True, can_edit=False, can_delete=False,
        )
        item = self.assign()
        page = self.client.get(self.url)
        self.assertNotContains(page, 'Réattribuer')
        self.assertNotContains(page, 'value="delete_assignment"')
        self.assertEqual(self.transfer(item).status_code, 403)
        self.assertEqual(self.client.post(self.url, {
            'action': 'delete_assignment', 'assignment_id': item.pk,
        }).status_code, 403)
        self.assertEqual(TeacherAssignment.objects.get().teacher, self.teacher)

    def test_filter_and_stale_school_boundary(self):
        school = InstituteProfile.objects.create(name='Autre école', school_code='EX001')
        self.other.institute = school
        self.other.save()
        self.assertEqual(self.client.get(self.url, {'teacher': self.other.pk}).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(self.data, ecole=school.pk)).status_code, 403)
        self.assertFalse(TeacherAssignment.objects.exists())

    def test_programme_and_counters_are_school_wide_even_when_filtered(self):
        group = SubjectGroup.objects.create(department=self.department, semester=self.semester)
        group.subjects.add(self.subject)
        page = self.client.get(self.url)
        self.assertEqual(len(page.context['gaps']), 1)
        self.assertIn(self.teacher, page.context['unused'])
        self.assign()
        page = self.client.get(self.url, {'teacher': self.other.pk})
        self.assertEqual(page.context['assignments'].paginator.count, 0)
        self.assertEqual(page.context['service_count'], 1)
        self.assertEqual(page.context['gaps'], [])
        self.assertEqual(page.context['unused'], [self.other])

    def test_programme_reports_only_uncovered_terms(self):
        from django_school_management.academics.models import Semester

        second, _ = Semester.objects.get_or_create(number=2)
        for term in (self.semester, second):
            group = SubjectGroup.objects.create(department=self.department, semester=term)
            group.subjects.add(self.subject)
        self.data['semester'] = self.semester.pk
        self.assign()
        response = self.client.get(self.url)
        self.assertEqual([row[-1] for row in response.context['gaps']], [2])
        self.assertContains(response, f'&amp;semester={second.pk}#affectations')
        self.client.post(self.url, dict(self.data, semester=second.pk))
        response = self.client.get(self.url)
        self.assertEqual(response.context['gaps'], [])
        self.assertEqual(response.context['service_count'], 1)

    def test_full_school_workflow(self):
        from django_school_management.academics.models import Subject
        from .models import SchoolConfiguration, LevelCoefficient, ProfesseurPrincipal

        self.institute.current_session = self.session
        self.institute.save()
        SchoolConfiguration.objects.create(
            institute=self.institute, enseignement='general', nommage='lettres', plan={'6ème': 1},
        )

        def submit(page, action, **kwargs):
            url = reverse('school_modules:' + page)
            response = self.client.post(url, dict(ecole=self.institute.pk, action=action, **kwargs))
            self.assertEqual(response.status_code, 302, action)

        self.client.post(reverse('school_modules:inscription_complete'), dict(
            nom='TEST', prenoms='Awa', niveau_label='6ème', classe_indice='B', idsexe='F', matricule='25CI0012A',
            date_naissance='2013-05-14', telephonewh='0707080910'))
        dept = self.institute.departments.get(name='6ème B')
        submit('matieres', 'create_subject', nom='Allemand', theorie=15, pratique=5)
        subject = Subject.objects.get(name='Allemand')
        submit('matieres', 'add_programme', matiere=subject.pk, classes=[dept.pk],
               trimestres=[1, 2, 3])
        submit('subject_coefficients', 'save_grid', level='6ème', **{f'coef_{subject.pk}': '2,5'})
        self.assertEqual(LevelCoefficient.objects.get(subject=subject, institute=self.institute, level='6ème').coefficient, 2.5)
        submit('enseignants', 'create_teacher', employee_id='ENS-6B', name='Awa Test',
               designation_title='Professeur', mobile='0700000000')
        teacher = self.institute.teachers.get(employee_id='ENS-6B')
        self.assertEqual(len(self.client.get(self.url).context['gaps']), 3)
        submit('profs_hub', 'assign_bulk', teacher=teacher.pk, department=[dept.pk], subjects=[subject.pk])
        submit('profs_hub', 'assign_pp', ac_session=self.session.pk, teacher=teacher.pk, department=dept.pk)
        self.assertEqual(ProfesseurPrincipal.objects.get(department=dept).teacher, teacher)
        self.assertEqual(TeacherAssignment.objects.get(department=dept, subject=subject).teacher, teacher)
        context = self.client.get(self.url).context
        self.assertEqual(context['gaps'], [])
        self.assertNotIn(teacher, context['unused'])
        self.assertNotIn(dept, context['missing_pp'])

    def service(self):
        from django_school_management.academics.models import Semester

        self.data['semester'] = self.semester.pk
        item = self.assign()
        second, _ = Semester.objects.get_or_create(number=2)
        self.client.post(self.url, dict(self.data, semester=second.pk))
        page = self.client.get(self.url)
        self.assertContains(page, 'Les 2 affectations')
        return dict(action='replace_teacher', assignment_id=item.pk, ancien=self.teacher.pk,
                    teacher=self.other.pk, revision=page.context['assignments'][0].revision)

    def test_transfer_all_terms_preserves_grades_and_revokes_previous_access(self):
        from django_school_management.result.models import Result

        post = self.service()
        notes = reverse('school_modules:notes_hub')
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        data = dict(action='save_single', semester=self.semester.pk, student=self.student.pk,
                    subject=self.subject.pk, raw_score='15')
        self.client.post(notes, data)
        grade = Result.objects.get(student=self.student)
        self.client.force_login(self.user)
        self.assertRedirects(self.client.post(self.url, post), self.url)
        self.assertEqual(TeacherAssignment.objects.filter(teacher=self.other).count(), 2)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.post(notes, dict(data, raw_score='4')).status_code, 403)
        grade.refresh_from_db()
        self.assertEqual(grade.total_marks, 15)

    def test_changed_service_or_planned_slots_block_full_transfer(self):
        post = self.service()
        self.assertContains(self.client.post(self.url, dict(post, revision='ancien')), 'ont changé')
        TimetableSlot.objects.create(teacher=self.teacher, department=self.department, subject=self.subject,
                                     day_of_week=1, start_time=time(8), end_time=time(9))
        self.assertContains(self.client.post(self.url, post), 'Des cours sont planifiés')
        self.assertEqual(TeacherAssignment.objects.filter(teacher=self.teacher).count(), 2)

    def test_transfer_rollback_if_new_teacher_already_has_three_subjects(self):
        from django_school_management.academics.models import Subject

        post = self.service()
        for code, name in enumerate(('Allemand', 'Espagnol', 'Anglais'), 901):
            subject = Subject.objects.create(name=name, subject_code=code, theory_marks=20,
                                             practical_marks=0, created_by=self.user)
            TeacherAssignment.objects.create(teacher=self.other, subject=subject)
        self.assertContains(self.client.post(self.url, post), '3 matières distinctes')
        self.assertEqual(TeacherAssignment.objects.filter(teacher=self.teacher).count(), 2)

    def test_stale_delete_cannot_remove_new_service(self):
        item = self.assign()
        data = dict(action='delete_assignment', assignment_id=item.pk, version=item.modified.isoformat())
        self.assertContains(self.client.get(self.url), f'value="{data["version"]}"')
        self.assertRedirects(self.transfer(item), self.url)
        self.assertContains(self.client.post(self.url, data), 'Cette affectation a changé')
        item.refresh_from_db()
        self.assertEqual(item.teacher, self.other)
        self.assertRedirects(self.client.post(self.url, dict(data, version=item.modified.isoformat())), self.url)
        self.assertFalse(TeacherAssignment.objects.exists())

    def test_specialties_for_several_teachers_and_three_subjects_per_teacher(self):
        from django_school_management.academics.models import Subject

        url = self.url + '?specialites=1'
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        page = self.client.get(url + '&q=prof_qa')
        self.assertContains(page, self.teacher.name)
        self.assertNotContains(page, self.other.name)
        subjects = [self.subject.pk] + [
            Subject.objects.create(name=name, subject_code=code, theory_marks=20,
                                   practical_marks=0, created_by=self.user).pk
            for code, name in enumerate(('Allemand', 'Anglais'), 901)
        ]
        payload = {'action': 'add_specialties', 'ecole': self.institute.pk,
                   f'subjects_{self.teacher.pk}': subjects, f'subjects_{self.other.pk}': self.subject.pk}
        self.assertRedirects(self.client.post(url, payload), url)
        self.assertEqual(TeacherAssignment.objects.filter(department=None).count(), 4)
        self.assertRedirects(self.client.post(self.url, dict(self.data, subjects=subjects)), self.url)
        self.assertEqual(self.teacher.class_assignments.filter(department=self.department).count(), 3)
        self.assertNotContains(self.client.get(url), f'name="subjects_{self.teacher.pk}"')
        self.assertContains(self.client.post(url, payload), 'Aucun ajout enregistré')
        self.assertEqual(TeacherAssignment.objects.count(), 7)

    def test_specialty_errors_cancel_the_page_and_check_permissions(self):
        url = self.url + '?specialites=1'
        payload = {'action': 'add_specialties', 'ecole': self.institute.pk,
                   f'subjects_{self.teacher.pk}': self.subject.pk,
                   f'subjects_{self.other.pk}': [self.subject.pk, self.subject.pk]}
        self.assertContains(self.client.post(url, payload), 'même discipline')
        self.assertFalse(TeacherAssignment.objects.exists())
        self.other.institute = InstituteProfile.objects.create(name='Autre école', school_code='EX002')
        self.other.save()
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        payload.pop(f'subjects_{self.other.pk}')
        UserModulePermission.objects.create(user=self.user, allowed_modules=['profs'], can_create=False)
        self.assertNotContains(self.client.get(url), 'Enregistrer les spécialités')
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        self.assertFalse(TeacherAssignment.objects.exists())
