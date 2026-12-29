"""Droits fins : rôle, école, personne, durée et classes suivies."""
from datetime import timedelta

from django.db.models import QuerySet
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Batch, Department
from django_school_management.students.models import AdmissionStudent, Student

from .droits import person_space, role_space
from .models import (
    AccessRight, AccessRightLog, ProfesseurPrincipal, StaffAccess, UserMenuPermission, UserModulePermission,
    UserSchoolMembership,
)
from .role_policy import (
    ACTIONS, BASE, DIRECTION, MENUS, NEVER, NEVER_FOR, STAFF_ROLES, VIEW_ONLY, actions_of, canonical, extensible, in_profile, validates,
)
from .test_modules_ecole import SchoolCase, url
from .test_primaire import PrimaryCase


class RightsCase(SchoolCase):
    def grant(self, module, *actions, role='', user=None, granted=True, school=None, **extra):
        for action in actions or ('view',):
            AccessRight.objects.create(institute=school or self.institute, role=role, user=user, module=module,
                                       action=action, granted=granted, **extra)

    def refuse(self, module, *actions, **extra):
        self.grant(module, *actions, granted=False, **extra)

    def space(self, user, school=None):
        return person_space(school or self.institute, user)

    def status(self, user, name, *args, **data):
        self.client.force_login(user)
        return self.client.get(url(name, *args), data).status_code

    def boxes(self, page):
        """Cases cochées telles que le navigateur les renverrait (les cases grisées ne partent pas)."""
        return {cell['name'] for _, rows in page.context['table'] for row in rows for cell in row['cells']
                if cell['shown'] and cell['checked'] and not cell['locked']}

    def save_person(self, user, add=(), remove=(), **data):
        self.client.force_login(self.user)
        page = self.client.get(url('roles_droits'), {'personne': user.pk})
        self.assertEqual(page.status_code, 200)
        return self.client.post(url('roles_droits'), dict(
            action='save_person', ecole=self.institute.pk, user_id=user.pk, role=page.context['role'], fin='oui',
            droits=sorted((self.boxes(page) | set(add)) - set(remove)), **data), follow=True)

    def save_role(self, role, /, add=(), remove=(), **data):
        self.client.force_login(self.user)
        page = self.client.get(url('roles_droits'), {'role': role})
        return self.client.post(url('roles_droits'), dict(dict(
            action='save_role', ecole=self.institute.pk, role=role, fin='oui',
            droits=sorted((self.boxes(page) | set(add)) - set(remove))), **data), follow=True)


class PolicyTests(RightsCase):
    def test_matrix_without_setting(self):
        """Rôle × module × action : sans réglage, seul le profil habituel compte."""
        for role in STAFF_ROLES:
            space = self.space(self.agent('m_' + role, role))
            for module in MENUS:
                usual = role in BASE.get(module, ())
                self.assertEqual(space.can(module), usual, (role, module))
                for action, _ in ACTIONS[1:]:
                    want = usual and (action != 'validate' or validates(role, module) and action in actions_of(module, role))
                    if module in VIEW_ONLY and action != 'validate':
                        want = usual
                    if action == 'export':
                        want = want and 'exports_excel' not in space.denied
                    self.assertEqual(space.can(module, action), want, (role, module, action))
                self.assertFalse(space.opened(module))
        for module in MENUS:
            self.assertTrue(self.space(self.user).can(module, 'edit'), module)

    def test_matrix_every_grant(self):
        """Tout ouvrir à chaque rôle ne franchit aucun interdit."""
        for role in STAFF_ROLES:
            user = self.agent('g_' + role, role)
            for module in MENUS:
                self.grant(module, *dict(ACTIONS), user=user)
            space = self.space(user)
            for module in MENUS:
                self.assertEqual(space.can(module, 'edit'), in_profile(role, module) or extensible(role, module), (role, module))
            self.assertFalse(space.can('droits') or space.can('mots_passe') or space.can('archives'))
            self.assertEqual(space.payroll, bool(role in ('comptable', 'econome')), role)
            self.assertEqual(space.can_grade and role == 'educateur', False)
            self.assertFalse(space.management)

    def test_hard_limits_on_pages(self):
        for role in ('educateur', 'informaticien', 'secretaire'):
            user = self.agent('h_' + role, role)
            for module in NEVER | NEVER_FOR.get(role, set()):
                self.grant(module, *dict(ACTIONS), user=user)
            for name in ('payroll', 'user_access', 'roles_droits', 'permission_matrix', 'password_activation', 'archives_hub'):
                self.assertEqual(self.status(user, name), 403, (role, name))
        self.assertEqual(self.status(self.agent('info2', 'informaticien'), 'comptabilite_hub'), 403)
        user = self.agent('edu2', 'educateur')
        self.grant('notes', 'validate', user=user)
        self.assertFalse(self.space(user).can('notes', 'validate'))
        for name in ('conseils_classe', 'rapports_officiels', 'impressions_hub', 'subject_coefficients'):
            self.assertEqual(self.status(user, name), 403, name)

    def test_old_role_names_share_settings(self):
        self.refuse('communication', role='educateur')
        self.refuse('caisse', role='comptable')
        self.assertFalse(self.space(self.agent('old1', 'educator')).can('communication'))
        self.assertFalse(self.space(self.agent('old2', 'accountant')).can('caisse'))

    def test_grant_opens_page_and_menu(self):
        clerk = self.agent('clerk', 'secretaire')
        self.assertEqual(self.status(clerk, 'photos_hub'), 403)
        self.grant('photos', user=clerk)
        self.assertEqual(self.status(clerk, 'photos_hub'), 200)
        # « Voir » seul n'autorise pas l'envoi de photos.
        self.assertEqual(self.client.post(url('photo_batch'), {}).status_code, 403)
        self.assertEqual(self.status(clerk, 'statistiques_hub'), 403)
        self.assertEqual(self.status(self.agent('clerk2', 'secretaire'), 'photos_hub'), 403)

    def test_opened_modules_render(self):
        """Chaque page ouverte à un rôle hors profil répond : ouverte ou refusée, jamais en erreur."""
        pages = dict(photos='photos_hub', statistiques='statistiques_hub', recherche='recherche_globale', profs='profs_hub',
                     fiches_examens='fiches_examens', exports_excel='exports_excel_hub', autres_actions='autres_actions_hub',
                     parametrage='configuration', etablissement='patrimoine_salles', trimestres='grade_deadlines',
                     coefficients='subject_coefficients', dates_profs='teacher_deadlines', staff_time='zktime',
                     historique_connexions='login_history', comptabilite='comptabilite_hub', sms='sms_hub',
                     inscription='inscription_hub', impressions='impressions_hub', communication='announcements',
                     controle_desps='desps', emploi_du_temps='timetable_hub', notes='notes_hub')
        for role in ('secretaire', 'caissiere', 'educateur', 'informaticien', 'teacher'):
            for module, name in pages.items():
                if in_profile(role, module) or not extensible(role, module):
                    continue
                user = self.agent(f'{role}_{module}', role)
                self.grant(module, user=user)
                with self.subTest(role=role, module=module):
                    self.assertEqual(self.status(user, name), 200)
                    self.assertNotContains(self.client.get(url(name)), 'Étranger')

    def test_refusal_wins(self):
        clerk = self.agent('clerk', 'secretaire')
        self.refuse('inscription', 'edit', role='secretaire')
        self.grant('inscription', 'edit', user=clerk)
        self.assertTrue(self.space(clerk).can('inscription'))
        self.assertFalse(self.space(clerk).can('inscription', 'edit'))
        self.refuse('inscription', role='secretaire')
        self.grant('inscription', user=clerk)
        self.assertEqual(self.status(clerk, 'inscription_hub'), 403)
        # Un refus personnel l'emporte sur un droit ajouté au rôle.
        self.grant('photos', role='secretaire')
        self.assertEqual(self.status(clerk, 'photos_hub'), 200)
        self.refuse('photos', user=clerk)
        self.assertEqual(self.status(clerk, 'photos_hub'), 403)

    def test_platform_refusal_wins(self):
        clerk = self.agent('clerk', 'secretaire')
        UserMenuPermission.objects.create(user=clerk, menu_item='photos', granted=False, institute=None)
        self.grant('photos', user=clerk)
        self.assertEqual(self.status(clerk, 'photos_hub'), 403)

    def test_old_records_still_apply(self):
        limited = self.agent('limited', 'academic_officer', allowed_modules=['notes'], can_edit=False)
        space = self.space(limited)
        self.assertTrue(space.can('notes') and not space.can('inscription') and not space.can('notes', 'edit'))
        self.assertIsInstance(space.permissions, UserModulePermission)
        # Un réglage du rôle ne rouvre pas ce que l'ancien profil fermait ; une exception personnelle, si.
        self.grant('inscription', role='academic_officer')
        self.assertFalse(self.space(limited).can('inscription'))
        self.grant('inscription', user=limited)
        self.assertTrue(self.space(limited).can('inscription'))
        self.assertFalse(self.space(limited).can('inscription', 'edit'))

    def test_actions_per_module(self):
        """L'ancien profil valait pour toute l'école : le refus vaut maintenant pour un seul module."""
        officer = self.agent('officer', 'academic_officer')
        self.refuse('communication', 'create', user=officer)
        self.client.force_login(officer)
        self.assertEqual(self.client.post(url('announcements'), {'title': 'A', 'content': 'B'}).status_code, 403)
        self.assertNotEqual(self.client.post(url('conduite_absences'), {}).status_code, 403)
        self.assertEqual(self.client.get(url('announcements')).status_code, 200)

    def test_other_school(self):
        clerk = self.agent('clerk', 'secretaire')
        UserSchoolMembership.objects.create(user=clerk, institute=self.institute, role='secretaire', is_active=True)
        UserSchoolMembership.objects.create(user=clerk, institute=self.other, role='secretaire', is_active=True)
        self.grant('photos', user=clerk, school=self.other)
        self.refuse('inscription', role='secretaire', school=self.other)
        here, there = self.space(clerk), self.space(clerk, self.other)
        self.assertTrue(here.can('inscription') and not here.can('photos'))
        self.assertTrue(there.can('photos') and not there.can('inscription'))
        self.assertEqual(there.school, self.other)

    def test_expiry(self):
        today = timezone.localdate()
        clerk = self.agent('clerk', 'secretaire')
        self.grant('photos', user=clerk, ends_on=today)
        self.assertEqual(self.status(clerk, 'photos_hub'), 200)
        AccessRight.objects.update(ends_on=today - timedelta(days=1))
        self.assertEqual(self.status(clerk, 'photos_hub'), 403)
        access = StaffAccess.objects.create(institute=self.institute, user=clerk, ends_on=today)
        self.assertEqual(self.status(clerk, 'inscription_hub'), 200)
        StaffAccess.objects.filter(pk=access.pk).update(ends_on=today - timedelta(days=1))
        self.client.force_login(clerk)
        page = self.client.get(url('inscription_hub'))
        self.assertContains(page, 'accès temporaire', status_code=403)
        self.assertEqual(self.client.get('/api/v1/students/').status_code, 403)

    def test_refusal_page(self):
        self.client.force_login(self.agent('clerk', 'secretaire'))
        page = self.client.get(url('photos_hub'))
        self.assertContains(page, 'Photos', status_code=403)
        self.assertContains(page, 'Rôles et droits', status_code=403)
        self.assertContains(page, 'Admin QA', status_code=403)

    def test_office_prints_papers_without_marks(self):
        clerk = self.agent('clerk', 'secretaire')
        self.client.force_login(clerk)
        page = self.client.get(url('impressions_hub'))
        kinds = dict(page.context['documents'])
        self.assertIn('certificat_scolarite', kinds)
        for kind in ('certificat_scolarite', 'attestation_frequentation'):
            page = self.client.get(url('print_document', kind), {'student': self.student.pk})
            self.assertContains(page, 'Koné Awa')
            self.assertNotContains(page, 'oyenne')
            page = self.client.get(url('print_document', kind), {'student': self.foreign.pk})
            self.assertNotIn('Étranger', page.content.decode())
        for kind in ('bulletin', 'resultats_trimestriels', 'tableau_honneur', 'badges_personnel'):
            self.assertNotIn(kind, kinds)
            self.assertEqual(self.client.get(url('print_document', kind), {'student': self.student.pk}).status_code, 403)
        self.refuse('impressions', user=clerk)
        self.assertEqual(self.client.get(url('impressions_hub')).status_code, 403)

    def test_new_accounts_can_work(self):
        """Un compte créé par l'école a tout le profil habituel de son rôle."""
        from django.contrib.auth import get_user_model
        for role in STAFF_ROLES:
            self.client.force_login(self.user)
            self.client.post(url('user_access'), dict(
                action='create_user', username='n_' + role, password='Zk8!pomme-verte', first_name='A', last_name='B',
                email=role + '@y.test', requested_role=role))
            user = get_user_model().objects.get(username='n_' + role)
            space, model = self.space(user), role_space(self.institute, role)
            for module in MENUS:
                self.assertEqual(space.can(module), model.can(module), (role, module))
            self.assertEqual(self.status(user, 'inscription_hub'), 200 if in_profile(role, 'inscription') else 403)

    def test_account_creation_unchanged(self):
        for role in STAFF_ROLES:
            self.assertEqual(bool(self.space(self.agent('c_' + role, role)).can_add_staff), role == 'academic_officer')

    def test_validation(self):
        clerk = self.agent('clerk', 'secretaire')
        self.assertFalse(self.space(clerk).can('inscription', 'validate'))
        self.grant('inscription', 'validate', user=clerk)
        self.assertTrue(self.space(clerk).can('inscription', 'validate'))
        self.assertTrue(self.space(self.agent('de', 'directeur_etudes')).can('notes', 'validate'))
        self.assertFalse(self.space(self.agent('ao')).can('notes', 'validate'))

    def test_queries_do_not_grow(self):
        clerk = self.agent('clerk', 'secretaire')
        space = self.space(clerk)
        space.can('photos')
        with self.assertNumQueries(0):
            for module in MENUS:
                for action, _ in ACTIONS:
                    space.can(module, action)
        with self.assertNumQueries(0):
            role = role_space(self.institute, 'secretaire')
            self.assertTrue(role.can('inscription') and not role.can('photos'))


class ScopeTests(RightsCase):
    def setUp(self):
        super().setUp()
        self.second = Department.objects.create(name='3ème B', short_name='3B', code=302, institute=self.institute,
                                                created_by=self.user)
        self.batch3 = Batch.objects.create(year=self.session, number=1, department=self.second)
        person = AdmissionStudent.objects.create(
            name='Zadi Troisième', fathers_name='P', mothers_name='M', email='z@y.test', current_address='A',
            permanent_address='A', mobile_number='0700000019', guardian_mobile_number='0700000018',
            department_choice=self.second, choosen_department=self.second, gender='M', admitted=True, paid=True)
        self.pupil3 = Student.objects.create(
            admission_student=person, roll='301', registration_number='ZAD301', semester=self.semester,
            ac_session=self.session, batch=self.batch3, guardian_mobile='0700000018', admitted_by=self.user)

    def scoped(self, role, levels=('6ème',)):
        user = self.agent('s_' + role, role)
        StaffAccess.objects.create(institute=self.institute, user=user, levels=list(levels))
        return user

    def test_lists(self):
        for role in ('educateur', 'academic_officer', 'secretaire', 'directeur_etudes'):
            space = self.space(self.scoped(role))
            self.assertEqual(list(space.departments), [self.department], role)
            self.assertNotIn(self.pupil3, space.students)
            self.assertIn(self.student, space.students)
            self.assertNotIn(self.second, space.populated_departments())
        user = self.agent('one', 'educateur')
        StaffAccess.objects.create(institute=self.institute, user=user).departments.add(self.second)
        self.assertEqual(list(self.space(user).departments), [self.second])
        # Un niveau sans classe ne rend jamais toute l'école visible.
        empty = self.agent('empty', 'educateur')
        StaffAccess.objects.create(institute=self.institute, user=empty, levels=['CP1'])
        self.assertFalse(self.space(empty).students.exists())

    def test_ignored_for_other_roles(self):
        self.assertIsNone(self.space(self.scoped('comptable')).scope)

    def test_no_page_shows_another_class(self):
        from .urls import urlpatterns
        names = [p.name for p in urlpatterns if getattr(p, 'name', '') and '<' not in str(p.pattern)]
        for role in ('educateur', 'academic_officer', 'secretaire'):
            user = self.scoped(role)
            for module in MENUS:
                self.grant(module, user=user)
            self.client.force_login(user)
            for name in names:
                for query in ({}, {'classe': self.second.pk}, {'department': self.second.pk}, {'q': 'Zadi'}):
                    with self.subTest(role=role, page=name, query=query):
                        page = self.client.get(url(name), query)
                        if page.status_code == 200 and not page.streaming:
                            text = page.content.decode(errors='ignore')
                            self.assertNotIn('Zadi Trois', text)
                            self.assertNotIn('ZAD301', text)

    def test_api(self):
        self.client.force_login(self.scoped('academic_officer'))
        for path in ('students', 'enrollments', 'attendance', 'departments', 'classes'):
            page = self.client.get(f'/api/v1/{path}/')
            if page.status_code == 200:
                self.assertNotIn('ZAD301', page.content.decode())
                self.assertNotIn('Zadi', page.content.decode())
                self.assertNotIn('3ème B', page.content.decode())
        self.assertEqual(self.client.get('/api/v1/students/').status_code, 200)
        self.assertEqual(self.client.get(f'/api/v1/students/{self.pupil3.pk}/').status_code, 404)
        self.assertEqual(self.client.get(f'/api/v1/students/{self.student.pk}/').status_code, 200)


class ScreenTests(RightsCase):
    def test_role_page_saves_only_changes(self):
        for role in STAFF_ROLES:
            self.assertContains(self.save_role(role), 'Aucun changement')
        self.assertFalse(AccessRight.objects.exists() or AccessRightLog.objects.exists())
        clerk = self.agent('clerk', 'secretaire')
        page = self.save_role('secretaire', add=['photos:view', 'photos:edit'], remove=['inscription:delete'])
        self.assertContains(page, '3 changement')
        self.assertEqual(AccessRight.objects.count(), 3)
        space = self.space(clerk)
        self.assertTrue(space.can('photos', 'edit') and not space.can('photos', 'create'))
        self.assertFalse(space.can('inscription', 'delete'))
        log = AccessRightLog.objects.get()
        self.assertEqual((log.author, log.role, log.institute), (self.user, 'secretaire', self.institute))
        self.assertContains(page, log.summary.split(' ; ')[0])
        self.assertContains(self.save_role('secretaire'), 'Aucun changement')
        self.save_role('secretaire', remove=['photos:view', 'photos:edit'])
        self.assertEqual(AccessRight.objects.count(), 1)
        self.client.post(url('roles_droits'), dict(action='reset_role', ecole=self.institute.pk, role='secretaire'))
        self.assertFalse(AccessRight.objects.exists())

    def test_forged_boxes(self):
        self.save_role('educateur', add=['payroll:view', 'droits:view', 'fiches_examens:view', 'notes:validate', 'x:y'])
        self.assertFalse(AccessRight.objects.exists())
        user = self.agent('info', 'informaticien')
        self.save_person(user, add=['comptabilite:view', 'payroll:view', 'archives:view'])
        self.assertFalse(AccessRight.objects.exists())

    def test_incomplete_form(self):
        for data in ({'fin': ''}, {'ecole': self.other.pk}, {'role': 'admin'}, {'action': 'x'}):
            self.assertEqual(self.save_role('secretaire', **data).status_code, 403, data)
        self.assertFalse(AccessRight.objects.exists())

    def test_person_page(self):
        clerk = self.agent('clerk', 'secretaire')
        until = timezone.localdate() + timedelta(days=5)
        page = self.save_person(clerk, add=['photos:view'], remove=['inscription:print'], until=until.isoformat())
        self.assertEqual(len(page.context['differences']), 2)
        self.assertEqual(AccessRight.objects.get(module='photos').ends_on, until)
        self.assertIsNone(AccessRight.objects.get(module='inscription').ends_on)
        self.assertEqual(AccessRightLog.objects.get().user, clerk)
        self.save_person(clerk, until=(timezone.localdate() - timedelta(days=1)).isoformat())
        self.assertEqual(AccessRight.objects.get(module='photos').ends_on, until)
        self.client.post(url('roles_droits'), dict(
            action='reset_person', ecole=self.institute.pk, user_id=clerk.pk, role='secretaire'))
        self.assertFalse(AccessRight.objects.exists())
        self.assertEqual(AccessRightLog.objects.count(), 2)

    def test_reset_lifts_old_limits_without_deleting(self):
        user = self.agent('limited', 'academic_officer', allowed_modules=['notes'], can_edit=False)
        UserMenuPermission.objects.create(user=user, menu_item='notes', granted=False, institute=self.institute)
        self.assertFalse(self.space(user).can('notes'))
        self.client.post(url('roles_droits'), dict(
            action='reset_person', ecole=self.institute.pk, user_id=user.pk, role='academic_officer'))
        self.assertTrue(self.space(user).can('notes', 'edit') and self.space(user).can('inscription'))
        self.assertEqual(UserModulePermission.objects.filter(user=user).count(), 1)
        self.assertEqual(UserMenuPermission.objects.filter(user=user).count(), 1)
        # L'ancien écran reste utilisable ensuite, sans faire revenir les autres limites.
        self.client.post(url('permission_matrix'), dict(
            action='toggle_permission', user_id=user.pk, menu_item='communication', granted='false', role='academic_officer'))
        self.assertFalse(self.space(user).can('communication'))
        self.assertTrue(self.space(user).can('inscription', 'edit'))

    def test_align_role(self):
        user = self.agent('limited', 'academic_officer', allowed_modules=['notes'])
        self.assertEqual(self.client.get(url('roles_droits'), {'role': 'academic_officer'}).context['limited'], [user])
        self.client.post(url('roles_droits'), dict(action='align_role', ecole=self.institute.pk, role='academic_officer'))
        self.assertTrue(self.space(user).can('inscription'))

    def test_access_form(self):
        user = self.agent('edu', 'educateur')
        data = dict(action='save_access', ecole=self.institute.pk, user_id=user.pk, role='educateur')
        self.client.post(url('roles_droits'), dict(data, levels=['6ème'], departments=[self.foreign_department.pk]))
        self.assertFalse(StaffAccess.objects.exists())
        self.client.post(url('roles_droits'), dict(data, ends_on='2020-01-01'))
        self.assertFalse(StaffAccess.objects.exists())
        self.client.post(url('roles_droits'), dict(data, levels=['6ème'], ends_on=timezone.localdate().isoformat()))
        self.assertEqual(StaffAccess.objects.get().levels, ['6ème'])
        self.assertContains(self.client.get(url('apercu_droits', user.pk)), 'Classes suivies')

    def test_nobody_raises_own_rights(self):
        chief = self.agent('chief', 'director')
        founder = self.agent('founder', 'fondateur')
        stranger = self.agent('stranger', 'secretaire', school=self.other)
        pupil = self.agent('pupil', 'student')
        for target, code in ((self.user, 403), (chief, 403), (founder, 403), (pupil, 403), (stranger, 404)):
            self.client.force_login(self.user)
            self.assertEqual(self.client.get(url('roles_droits'), {'personne': target.pk}).status_code, code)
            for action in ('save_person', 'reset_person', 'save_access'):
                page = self.client.post(url('roles_droits'), dict(
                    action=action, ecole=self.institute.pk, user_id=target.pk, role=target.requested_role, fin='oui'))
                self.assertEqual(page.status_code, code, (target, action))
        self.assertEqual(self.status(self.user, 'apercu_droits', stranger.pk), 404)
        for role in STAFF_ROLES:
            user = self.agent('x_' + role, role)
            self.assertEqual(self.status(user, 'roles_droits'), 403)
            self.assertEqual(self.client.post(url('roles_droits'), dict(
                action='save_role', ecole=self.institute.pk, role=role, fin='oui')).status_code, 403)
        self.assertFalse(AccessRight.objects.exists() or StaffAccess.objects.exists())

    def test_direction_rows_have_no_effect(self):
        """Même écrite en base, une ligne ne peut pas retirer ses droits au dernier administrateur."""
        self.refuse('droits', user=self.user)
        StaffAccess.objects.create(institute=self.institute, user=self.user,
                                   ends_on=timezone.localdate() - timedelta(days=9))
        self.assertEqual(self.status(self.user, 'roles_droits'), 200)

    def test_preview_matches_real_access(self):
        clerk = self.agent('clerk', 'secretaire')
        self.save_person(clerk, add=['photos:view'])
        page = self.client.get(url('apercu_droits', clerk.pk))
        self.assertContains(page, 'Photos')
        self.assertNotContains(page, 'Supprimer</li>')
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)
        self.client.force_login(clerk)
        real = self.client.get(url('inscription_hub')).wsgi_request
        from .navigation import menu
        labels = lambda sections: [[m['label'] for m in s['modules']] for s in sections]  # noqa: E731
        self.assertEqual(labels(page.context['sections']), labels(menu(real)['sections']))

    def test_every_staff_role_opens(self):
        for role in STAFF_ROLES:
            page = self.client.get(url('roles_droits'), {'role': role})
            self.assertContains(page, 'Revenir aux droits' if page.context['custom'] else 'Enregistrer les droits du rôle')
            self.assertEqual(canonical(role), role)
        self.assertNotIn('admin', [key for key, _ in page.context['roles']])
        self.assertFalse(DIRECTION & {key for key, _ in page.context['roles']})


class HomeroomTests(PrimaryCase):
    """Un maître désigné suit sa classe du primaire, sans affectation par matière."""

    def setUp(self):
        super().setUp()
        self.teacher_user = self.agent('maitre', 'teacher')
        self.teacher_user.employee_or_student_id = self.teacher.employee_id
        self.teacher_user.save()
        self.teacher.class_assignments.all().delete()

    def appoint(self, department, year=None, index='', teacher=None):
        return ProfesseurPrincipal.objects.create(department=department, teacher=teacher or self.teacher, classe_indice=index,
                                                  ac_session=year or self.session)

    def space(self):
        return person_space(self.institute, self.teacher_user)

    def test_own_class_only(self):
        ce1 = self.classroom('CE1 A', 502)
        other = self.pupil(ce1, 'Dede')
        self.assertFalse(self.space().students.exists() or self.space().departments.exists())
        chosen = self.appoint(self.cm2)
        space = self.space()
        self.assertEqual(set(space.students), {self.anna, self.bintou, self.carl})
        self.assertEqual(list(space.departments), [self.cm2])
        self.client.force_login(self.teacher_user)
        page = self.client.get(url('daily_attendance'), {
            'department': self.cm2.pk, 'day': timezone.localdate().isoformat()})
        self.assertContains(page, 'Anna')
        self.assertEqual(self.client.get(url('announcements')).status_code, 200)
        self.assertEqual(self.client.get(url('student_dossier', self.anna.pk)).status_code, 200)
        self.assertEqual(self.client.get(url('student_dossier', other.pk)).status_code, 404)
        chosen.delete()
        self.assertFalse(self.space().students.exists() or self.space().departments.exists())
        self.assertEqual(self.client.get(url('student_dossier', self.anna.pk)).status_code, 404)

    def test_other_year(self):
        self.appoint(self.cm2, AcademicSession.objects.create(year=2023, created_by=self.user))
        self.assertFalse(self.space().students.exists() or self.space().departments.exists())

    def test_secondary_unchanged(self):
        self.appoint(self.department)
        self.assertFalse(self.space().students.exists() or self.space().departments.exists())

    def test_shared_level(self):
        cp1 = self.classroom('CP1', 503)
        a, b = self.pupil(cp1, 'Elie', 'A'), self.pupil(cp1, 'Fatou', 'B')
        first = self.appoint(cp1, index='A')
        self.assertEqual(list(self.space().students), [a])
        first.delete()
        from .models import Teacher
        colleague = Teacher.objects.create(employee_id='EMP-9', name='Collègue', designation=self.designation,
                                           mobile='0701020309', email='c@y.test', institute=self.institute, created_by=self.user)
        self.appoint(cp1)
        self.assertEqual(set(self.space().students), {a, b})
        # Ancienne donnée : la division B a déjà son maître (la saisie actuelle refuse ce doublon).
        QuerySet(ProfesseurPrincipal).bulk_create([ProfesseurPrincipal(
            department=cp1, classe_indice='B', teacher=colleague, ac_session=self.session)])
        self.assertEqual(list(self.space().students), [a])
