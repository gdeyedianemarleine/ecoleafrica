from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import SubjectGroup
from .models import LevelCoefficient, TeacherAssignment, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class CatalogueMatieresTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:matieres')
        self.create = dict(ecole=self.institute.pk, action='create_subject', nom='Allemand', theorie=15, pratique=5)
        self.programme = dict(ecole=self.institute.pk, action='add_programme', matiere=self.subject.pk,
                              classes=[self.department.pk], trimestres=[1, 2], coefficient='2,5')

    def test_catalogue_first_search_and_class_filter(self):
        self.client.post(self.url, self.create)
        self.client.post(self.url, self.programme)
        page = self.client.get(self.url)
        html = page.content.decode()
        self.assertLess(html.index('id="catalogue"'), html.index('id="edition"'))
        self.assertEqual([s.name for s in page.context['subjects']], ['Allemand', self.subject.name])
        page = self.client.get(self.url, {'q': 'mathematiques', 'classe': self.department.pk})
        self.assertEqual(page.context['subjects'], [self.subject])
        self.assertContains(page, 'T2')
        self.assertContains(page, f'&amp;department={self.department.pk}#registre')
        self.assertContains(self.client.get(self.url, {'q': 'inconnue'}), 'Aucune matière trouvée')

    def test_catalogue_rejects_foreign_class(self):
        other = InstituteProfile.objects.create(name='Autre école')
        dept = Department.objects.create(name='6ème Z', short_name='6Z', code=629, institute=other)
        self.assertEqual(self.client.get(self.url, {'classe': dept.pk}).status_code, 404)

    def test_local_create_edit_and_duplicate(self):
        self.assertRedirects(self.client.post(self.url, self.create), self.url)
        subject = Subject.objects.get(name='Allemand')
        self.assertEqual(subject.created_by, self.user)
        self.assertContains(self.client.get(self.url, {'modifier':subject.pk}), 'Modifier la matière')
        post = dict(self.create, action='edit_subject', modifier=subject.pk, nom='Anglais')
        self.assertRedirects(self.client.post(self.url, post), self.url)
        self.assertContains(self.client.post(self.url, dict(self.create, nom='ANGLAIS ')), 'existe déjà')
        self.assertEqual(Subject.objects.count(), 2)
        self.assertContains(self.client.post(self.url, dict(post, theorie=0, pratique=0)), 'somme des deux')
        self.assertContains(self.client.get(self.url, {'q': subject.subject_code}), 'Anglais')

    def test_locked_subjects(self):
        shared = Subject.objects.create(name='Espagnol', subject_code=700, theory_marks=20, practical_marks=0)
        TeacherAssignment.objects.create(subject=self.subject, teacher=self.teacher, department=self.department)
        for subject in (shared, self.subject):
            r = self.client.post(self.url, dict(self.create, action='edit_subject', modifier=subject.pk))
            self.assertEqual(r.status_code, 403)
        self.assertContains(self.client.get(self.url), self.teacher.name)

    def test_programme_annual_coefficient_and_repeated_submissions(self):
        for post in [self.programme, dict(self.programme, coefficient='')]:
            self.assertRedirects(self.client.post(self.url, post), self.url)
        groups = SubjectGroup.objects.filter(subjects=self.subject, department=self.department)
        self.assertEqual(set(groups.values_list('semester__number', flat=True)), {1, 2})
        self.assertEqual(LevelCoefficient.objects.get(subject=self.subject, institute=self.institute, level="6ème").coefficient, 2.5)
        self.assertContains(self.client.get(self.url), 'T2')

    def test_multiple_classes_and_coefficient_update(self):
        dept = Department.objects.create(name='6ème C', short_name='6C', code=620, institute=self.institute)
        self.add_pupil(dept)
        data = dict(self.programme, classes=[self.department.pk, dept.pk], trimestres=[1, 2, 3])
        self.assertRedirects(self.client.post(self.url, data), self.url)
        self.assertRedirects(self.client.post(self.url, dict(data, coefficient='3')), self.url)
        self.assertEqual(SubjectGroup.objects.filter(subjects=self.subject).count(), 6)
        self.assertEqual(LevelCoefficient.objects.filter(subject=self.subject, coefficient=3).count(), 1)

    def test_scope_and_rejected_programme(self):
        other = InstituteProfile.objects.create(name='Autre', active=True)
        dept = Department.objects.create(name='Test Z', short_name='TZ', code=880, institute=other)
        self.other_user.institute = other
        self.other_user.save()
        hidden = Subject.objects.create(name='Inaccessible', subject_code=790, theory_marks=20,
                                        practical_marks=0, created_by=self.other_user)
        self.assertNotContains(self.client.get(self.url), hidden.name)
        for values in [dict(classes=[dept.pk, self.department.pk]), dict(matiere=hidden.pk),
                       dict(trimestres=[1, 8]), dict(coefficient='-1')]:
            self.assertEqual(self.client.post(self.url, dict(self.programme, **values)).status_code, 200)
        self.assertFalse(SubjectGroup.objects.exists())
        self.assertFalse(LevelCoefficient.objects.exists())
        self.assertEqual(self.client.post(self.url, dict(self.create, ecole=other.pk)).status_code, 403)

    def test_programme_rolls_back_if_duplicate_discipline_later_in_batch(self):
        from django_school_management.academics.models import Semester
        second = Semester.objects.create(number=2)
        group = SubjectGroup.objects.create(semester=second, department=self.department)
        alias = Subject.objects.create(name='MATHÉMATIQUES', subject_code=790, theory_marks=20,
                                       practical_marks=0, created_by=self.user)
        group.subjects.add(alias)
        self.assertContains(self.client.post(self.url, self.programme), 'de même nom')
        self.assertFalse(SubjectGroup.objects.filter(subjects=self.subject).exists())
        self.assertFalse(LevelCoefficient.objects.exists())

    def test_rights(self):
        perms = UserModulePermission.objects.create(user=self.user, allowed_modules=['profs'], can_create=False)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, self.create).status_code, 403)
        perms.allowed_modules = []
        perms.save()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def preview(self, text):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return self.client.post(self.url, {'ecole': self.institute.pk, 'action': 'create_csv_preview',
                                           'fichier': SimpleUploadedFile('matieres.csv', text.encode('utf-8'))})

    def confirm(self, token):
        return self.client.post(self.url, {'ecole': self.institute.pk, 'action': 'create_csv_confirm', 'token': token})

    def test_csv_signed_preview_and_replay(self):
        sample = self.client.get(self.url, {'modele':'csv'})
        page = self.preview(sample.content.decode() + 'Chorale;0;20\n')
        self.assertContains(page, 'Confirmer l’import')
        self.assertEqual(Subject.objects.count(), 1)
        token = page.context['token']
        self.assertContains(self.confirm('fake'), 'invalide')
        self.assertEqual(Subject.objects.count(), 1)
        self.assertRedirects(self.confirm(token), self.url)
        self.assertEqual(Subject.objects.filter(created_by=self.user).count(), 3)
        self.assertContains(self.confirm(token), 'existe déjà')
        self.assertEqual(Subject.objects.count(), 3)

    def test_csv_line_errors_no_partial_creation(self):
        response = self.preview('nom,theorie,pratique\nFrançais,20,0\nFrançais,20,0\nEPS,-1,20\n'
                                'Mathématiques,20,0\n=FORMULE,20,0\nSVT,20\n')
        for number in range(3,8):
            self.assertContains(response, f'Ligne {number} ·')
        self.assertNotContains(response, 'Confirmer l’import')
        self.assertEqual(Subject.objects.count(), 1)

    def test_csv_rechecked_after_preview(self):
        token = self.preview('nom;theorie;pratique\nEPS;0;20\nAllemand;20;0').context['token']
        self.client.post(self.url, self.create)
        self.assertContains(self.confirm(token), 'existe déjà')
        self.assertFalse(Subject.objects.filter(name='EPS').exists())
        UserModulePermission.objects.create(user=self.user, allowed_modules=['profs'], can_create=False)
        self.assertEqual(self.confirm(token).status_code, 403)
        self.assertEqual(self.preview('nom;theorie;pratique\nEPS;0;20').status_code, 403)
