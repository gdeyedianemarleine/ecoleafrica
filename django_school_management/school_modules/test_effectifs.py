from django.test import TestCase
from django.urls import reverse

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from .models import StudentExtendedProfile, UserModulePermission
from .tests import SchoolModulesFixtureMixin


class EffectifsTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:statistiques_hub')
        self.second = Department.objects.create(
            name='6ème B', short_name='6B', code=602, institute=self.institute,
        )
        Department.objects.create(name='Tle D 1 · 345', short_name='TD1', code=901, institute=self.institute)
        other = InstituteProfile.objects.create(name='Autre école')
        Department.objects.create(name='6ème Z', short_name='6Z', code=699, institute=other)

    def test_roster_and_empty_scoped_classes(self):
        page = self.client.get(self.url, {'niveau': '6ème'})
        self.assertContains(page, 'Koné Awa')
        self.assertEqual(page.context['divisions'], [('6ème A', 1)])
        self.assertEqual(page.context['levels'], [
            '6ème', '5ème', '4ème', '3ème', '2nde A', '2nde C', '1ère A', '1ère C',
            '1ère D', 'Tle A', 'Tle C', 'Tle D',
        ])
        page = self.client.get(self.url, {'niveau': 'Tle D'})
        self.assertEqual(page.context['divisions'], [])
        self.assertNotContains(page, 'Koné Awa')
        for name in ['6ème B', '6ème Z']:
            self.assertNotContains(self.client.get(self.url, {'classe': name}), 'Koné Awa')

    def test_search_and_reports_share_status_and_division(self):
        StudentExtendedProfile.objects.create(student=self.student, niveau_label='6ème', classe_indice='A',
                                              statut_affecte='Affecté')
        for value in ['kone awa', 'mat001']:
            page = self.client.get(self.url, {'niveau': '6ème', 'classe': '6ème A', 'q': value})
            self.assertContains(page, 'Koné Awa')
            self.assertTrue(page.context['page'][0]['assigned'])
        self.assertNotContains(self.client.get(self.url, {'q': 'inconnu'}), 'MAT001')
        for tab in ('niveau_statut', 'classe_statut'):
            report = self.client.get(self.url, {'tab': tab, 'niveau': '6ème'})
            self.assertEqual(report.context['classe_totals']['a_f'], 1)
            self.assertEqual(report.context['niveau_rows'][0]['label'], '6ème')
            self.assertContains(report, 'Liste des élèves')

    def test_legacy_class_index_and_numeric_order(self):
        self.department.name = '6ème'
        self.department.save()
        StudentExtendedProfile.objects.create(student=self.student, niveau_label='6ème', classe_indice='10')
        self.second.name = '6ème 2'
        self.second.save()
        page = self.client.get(self.url, {'niveau': '6ème', 'classe': '6ème 10'})
        self.assertContains(page, 'MAT001')
        self.assertEqual(page.context['divisions'], [('6ème 10', 1)])

    def test_no_listing_for_denied_module_or_archived_student(self):
        self.student.is_dropped = True
        self.student.save()
        self.assertNotContains(self.client.get(self.url), 'Koné Awa')
        UserModulePermission.objects.create(user=self.user, allowed_modules=['notes'])
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_search_and_dossier_links_in_both_lists(self):
        directory = reverse('school_modules:student_directory')
        detail = reverse('school_modules:student_dossier', args=[self.student.pk])
        self.student.temporary_id = 'PROV-582'
        self.student.roll = 'R-753'
        self.student.save()
        for url in (self.url, directory):
            for query in ('awa kone', 'PROV-582', 'R-753', 'mat001'):
                with self.subTest(url=url, query=query):
                    response = self.client.get(url, {'q': query})
                    self.assertContains(response, detail)
                    self.assertContains(response, 'Réinitialiser')
            self.assertNotContains(self.client.get(url, {'q': 'inconnu'}), detail)
        self.assertNotContains(self.client.get(directory, {'department': self.second.pk}), detail)

    def test_enrollment_only_directory(self):
        UserModulePermission.objects.create(user=self.user, allowed_modules=['inscription'], can_create=False)
        response = self.client.get(reverse('school_modules:student_directory'))
        self.assertContains(response, reverse('school_modules:student_dossier', args=[self.student.pk]))
        self.assertNotContains(response, 'Inscrire un élève')
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_level_selection_and_lv2(self):
        profile = StudentExtendedProfile.objects.create(student=self.student, lv2='ESPAGNOL')
        page = self.client.post(self.url, {'libelleniveau': '6ème'})
        self.assertContains(page, 'Choix du niveau')
        self.assertContains(page, 'Niveau sélectionné · 6ème')
        self.assertEqual(page.context['classe_totals']['t_f'], 1)
        for language, column in [('ESPAGNOL', 'a_f'), ('Allemand', 'b_f'), ('Latin', None)]:
            profile.lv2 = language
            profile.save()
            page = self.client.get(self.url, {'tab': 'lv2'})
            self.assertEqual(page.context['lv2_excluded'], int(column is None))
            if column:
                self.assertEqual(page.context['lv2_totals'][column], 1)
                self.assertEqual(page.context['lv2_rows'][0]['label'], '6ème')

    def test_capacity_by_cycle(self):
        from .models import ClassCapacity
        url = reverse('school_modules:class_capacity')
        for name, cycle in [('CP1 A', 'Maternelle et Primaire'), ('BTS 1', 'Superieur')]:
            dept = Department.objects.create(name=name, short_name=name[:3], code=100, institute=self.institute)
            self.add_pupil(dept)
            page = self.client.post(url, {'cycle': cycle}, follow=True)
            self.assertEqual(list(page.context['departments']), [dept])
        self.add_pupil(self.second)
        page = self.client.get(url, {'cycle': '1er Cycle'})
        self.assertEqual(list(page.context['departments']), [self.department, self.second])
        data = {'action': 'set_capacity', 'cycle': '1er Cycle', 'max_students': 42}
        for name in ('6ème Z', 'Tle D 1 · 345'):
            self.client.post(url, {**data, 'department': Department.objects.get(name=name).pk})
        self.client.post(url, {**data, 'department': self.department.pk, 'max_students': -1})
        self.assertFalse(ClassCapacity.objects.exists())
        page = self.client.post(url, {**data, 'department': self.department.pk}, follow=True)
        self.assertContains(page, '42 places')
        self.assertEqual(page.context['cycle'], '1er Cycle')
        self.assertNotContains(self.client.get(url, {'cycle': '2nd Cycle'}), '42 places')

    def test_only_active_classes_follow_enrollment(self):
        catalogue = reverse('school_modules:classes')
        def visible(**filters):
            return [row['department'].pk for row in self.client.get(catalogue, filters).context['rows']]
        self.assertEqual(visible(), [self.department.pk])
        self.assertIn(self.second.pk, visible(etat='vides'))
        self.assertIn(self.second.pk, visible(etat='toutes'))
        report = self.client.get(self.url, {'tab': 'classe_statut', 'niveau': '6ème'})
        self.assertNotContains(report, '6ème B')
        for route, key in [('inscription_hub', 'student_departments'), ('student_directory', 'classes'),
                           ('notes_hub', 'departments')]:
            response = self.client.get(reverse('school_modules:' + route))
            self.assertEqual([d.pk for d in response.context[key]], [self.department.pk])
        from django_school_management.academics.models import Batch
        self.student.batch = Batch.objects.create(department=self.second, year=self.session, number=1)
        self.admission_student.choosen_department = self.second
        self.admission_student.save()
        self.student.admission_student = self.admission_student
        self.student.save()
        self.assertEqual(visible(), [self.second.pk])
        self.student.is_dropped = True
        self.student.save()
        self.assertEqual(visible(), [])
        self.assertEqual(self.client.get(self.url, {'niveau': '6ème'}).context['divisions'], [])
