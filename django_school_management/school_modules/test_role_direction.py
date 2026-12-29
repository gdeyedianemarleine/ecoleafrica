"""L'année d'une école privée vue par sa direction : comptes, rôles, trimestres, clôture et année suivante."""
import os
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.academics.models import Semester, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher
from .conseil_models import ClassCouncil
from .models import (
    AnnualAcademicResult, FeeInvoice, FeeSchedule, GradeDeadline, ReenrollmentDerogation, SchoolAccessCode,
    StudentTransferRequest, UserModulePermission, UserSchoolMembership,
)
from .role_policy import module_names
from .test_annee_complete import PASSWORD, SMS, url

User = get_user_model()
DIRECTION = ('admin', 'director', 'directeur_general', 'fondateur')


class DirectionCase(TestCase):
    """École ouverte par la console, puis tout par les écrans."""
    types = ['secondaire']

    def setUp(self):
        env = patch.dict(os.environ, dict.fromkeys(SMS, ''))
        env.start()
        self.addCleanup(env.stop)
        self.school = self.open('Collège Direction', 'd')
        self.session = self.school.current_session

    def open(self, name, prefix):
        root = User.objects.filter(username='racine').first() or User.objects.create_superuser(
            'racine', 'racine@test.ci', PASSWORD)
        self.client.force_login(root)
        console = reverse('platform_admin:console')
        self.client.post(console, dict(action='create_tenant', name=name))
        school = InstituteProfile.objects.get(name=name)
        for role in DIRECTION:
            self.client.post(console, dict(
                action='create_school_admin', institute_id=school.pk, username=f'{prefix}_{role}',
                email=f'{prefix}_{role}@test.ci', password=PASSWORD, role=role))
        self.login(f'{prefix}_admin')
        self.configure(school, 2025)
        school.refresh_from_db()
        return school

    def configure(self, school, year):
        return self.send('configuration', nom=school.name, secteur='prive', type_etablissement='school',
                         types_enseignement=self.types, pays='CI', annee=year, nommage='lettres', exercice='open',
                         ecole=school.pk)

    def login(self, username):
        self.client.logout()
        self.client.force_login(User.objects.get(username=username))

    def send(self, name, *args, **data):
        """Envoyer un formulaire et rendre les messages lus par l'utilisateur."""
        response = self.client.post(name if name.startswith('/') else url(name, *args), data)
        self.assertEqual(response.status_code, 302, (name, data))
        text = ' | '.join(str(m) for m in get_messages(response.wsgi_request))
        self.client.get(response.url)
        return text

    def status(self, name, *args, **query):
        return self.client.get(name if name.startswith('/') else url(name, *args), query).status_code

    def enroll(self, name, level, index='A', born='2013-05-04', sex='M'):
        last, first = name.split(' ', 1)
        self.send('inscription_complete', nom=last, prenoms=first, niveau_label=level, classe_indice=index,
                  statut_affecte='Non Affecté', idsexe=sex, date_naissance=born, telephonewh='07 01 02 03 04',
                  nom_pere='PERE', nom_mere='MERE')
        return Student.objects.get(admission_student__name=name)

    def agent(self, username, role):
        self.send('user_access', action='create_user', username=username, full_name='Aya ' + username,
                  requested_role=role, password=PASSWORD)
        return User.objects.get(username=username)

    def modules(self, user):
        user = User.objects.get(pk=user.pk)
        return set(user.module_permission.allowed_modules)


class AccountTests(DirectionCase):
    def test_new_account_opens_the_pages_of_its_role(self):
        pages = {'secretaire': ('inscription_hub', 200), 'comptable': ('comptabilite_hub', 200),
                 'caissiere': ('record_payment', 200), 'academic_officer': ('notes_hub', 200),
                 'educateur': ('daily_attendance', 200)}
        for role in pages:
            self.agent('agent_' + role, role)
        for role, (page, code) in pages.items():
            self.login('agent_' + role)
            self.assertEqual(self.status(page), code, role)
        # Aucun rôle n'est élargi.
        for role, page in (('educateur', 'comptabilite_hub'), ('secretaire', 'user_access'), ('comptable', 'user_access'),
                           ('caissiere', 'user_access'), ('academic_officer', 'user_access')):
            self.login('agent_' + role)
            self.assertEqual(self.status(page), 403, role)

    def test_changing_role_changes_access(self):
        agent = self.agent('mobile', 'educateur')
        self.assertIn('accès', self.send('user_access', action='update_role', user_id=agent.pk, requested_role='comptable'))
        self.assertIn('comptabilite', self.modules(agent))
        self.login('mobile')
        self.assertEqual(self.status('comptabilite_hub'), 200)
        self.login('d_admin')
        self.send('user_access', action='update_role', user_id=agent.pk, requested_role='educateur')
        self.assertNotIn('comptabilite', self.modules(agent))
        self.login('mobile')
        self.assertEqual(self.status('comptabilite_hub'), 403)
        # Un compte dont tous les droits sont retirés n'en regagne pas en changeant de rôle.
        self.login('d_admin')
        self.send('user_access', action='revoke_rights', user_id=agent.pk)
        self.send('user_access', action='update_role', user_id=agent.pk, requested_role='secretaire')
        self.assertEqual(self.modules(agent), set())

    def test_password_reset_says_when_it_reopens_an_account(self):
        agent = self.agent('parti', 'secretaire')
        new = dict(user_id=agent.pk, new_password='Zk8!pomme-rouge', confirm_password='Zk8!pomme-rouge')
        self.assertNotIn('révoqué', self.send('password_activation', **new))
        self.send('user_access', action='toggle_active', user_id=agent.pk)
        self.assertIn('Ce compte était révoqué', self.send('password_activation', **new))

    def edit(self, user, **data):
        user.refresh_from_db()
        data = {'username': user.username, 'email': user.email, 'requested_role': user.requested_role,
                'approval_status': user.approval_status, **data}
        response = self.client.post(reverse('account:user_change', args=[user.pk]), data)
        user.refresh_from_db()
        return response.status_code

    def test_direction_accounts_never_lose_access_from_the_user_page(self):
        users = {role: User.objects.get(username='d_' + role) for role in DIRECTION}
        for actor in ('admin', 'director', 'fondateur'):
            self.login('d_' + actor)
            for role, user in users.items():
                # Droits fins : la fiche d'un membre de la direction ne s'ouvre plus du tout par cette page.
                self.assertEqual(self.edit(user, requested_role='student', approval_status='d', first_name='Aya'), 404)
                self.assertEqual((user.requested_role, user.approval_status), (role, 'a'))
        # Un agent change de rôle avec ses accès, sans jamais devenir membre de la direction.
        self.login('d_admin')
        agent = self.agent('simple', 'educateur')
        self.assertEqual(self.edit(agent, requested_role='fondateur'), 200)
        self.assertEqual(self.edit(agent, requested_role='comptable'), 302)
        self.assertIn('comptabilite', self.modules(agent))
        # Une autre école ne trouve pas le compte.
        self.open('Collège Voisin', 'v')
        self.assertEqual(self.edit(agent, requested_role='secretaire'), 404)

    def test_account_of_two_schools(self):
        agent = self.agent('partage', 'comptable')
        other = self.open('Collège Voisin', 'v')
        UserSchoolMembership.objects.create(user=agent, institute=other, role='accountant')
        self.login('d_admin')
        for data in (dict(action='toggle_active'), dict(action='update_role', requested_role='teacher'),
                     dict(action='delete_user')):
            self.assertEqual(self.client.post(url('user_access'), dict(data, user_id=agent.pk)).status_code, 404)
        self.edit(agent, requested_role='teacher', approval_status='d')
        self.assertEqual((agent.requested_role, agent.approval_status, agent.is_active), ('comptable', 'a', True))

    def request_access(self, login, fonction, **extra):
        self.client.logout()
        code = SchoolAccessCode.objects.get(institute=self.school).access_code
        self.client.post('/account/api/verify-school-code/', dict(school_code=code))
        mail = login + '@test.ci'
        return self.send('/account/register/', **{**dict(
            nom='OUATTARA', prenoms='LEA', jour=1, mois=1, annee=1990, date_naissance='1990-01-01',
            lieu_naissance='Abidjan', sexe='F', civilite='madame', nationalite='IVOIRIENNE', telephone='0701020304',
            telephone_confirmation='0701020304', quartier='ABOBO BELLEVILLE', password=PASSWORD,
            password_confirmation=PASSWORD, fonctionnaire='NON FONCTIONNAIRE', type_personnel='PERMANENT',
            fonction=fonction, login=login, email=mail, email_confirmation=mail, matricule=login.upper()), **extra})

    def test_access_request(self):
        for login, role in (('dem1', 'secretaire'), ('dem2', 'secretaire'), ('dem3', 'comptable')):
            self.assertIn('en attente de validation', self.request_access(login, role))
        first, second, third = (User.objects.get(username=f'dem{n}') for n in (1, 2, 3))
        self.login('dem1')
        self.assertEqual(self.status('inscription_hub'), 403)
        self.login('d_fondateur')
        self.send(reverse('account:user_approval', args=[first.pk, 1]))
        self.send(reverse('account:approval_with_modification', args=[second.pk]), requested_role='comptable')
        self.send(reverse('account:user_approval', args=[third.pk, 0]))
        for user, page, code in ((first, 'inscription_hub', 200), (second, 'comptabilite_hub', 200),
                                 (third, 'comptabilite_hub', 403)):
            self.login(user.username)
            self.assertEqual(self.status(page), code, user)
        # Une demande refusée n'est pas présentée comme un compte actif et peut être acceptée ensuite.
        self.login('d_director')
        page = self.client.get(url('user_access'))
        self.assertContains(page, 'Demande refusée')
        self.assertContains(page, reverse('account:user_change', args=[third.pk]))
        self.assertEqual(self.edit(third, approval_status='a'), 302)
        self.login('dem3')
        self.assertEqual(self.status('comptabilite_hub'), 200)


class YearTests(DirectionCase):
    def setUp(self):
        super().setUp()
        self.awa = self.enroll('KONE AWA', '6ème', sex='F')
        self.marc = self.enroll('YAO MARC', '6ème')
        self.room = self.awa.admission_student.choosen_department
        self.send('matieres', ecole=self.school.pk, action='create_subject', nom='Mathématiques', theorie=20, pratique=0)
        self.math = Subject.objects.get(name='Mathématiques', created_by=User.objects.get(username='d_admin'))
        self.send('subject_coefficients', action='save_one', level='6ème', subject=self.math.pk, coefficient=3)
        self.send('create_teacher_account', ecole=self.school.pk, nom='KOFFI', prenoms='JEAN', telephone='0701020304',
                  idmatiere=self.math.pk, department=self.room.pk, login='koffi', mp=PASSWORD, mp2=PASSWORD,
                  libelletypeenseignant='SECONDAIRE GENERAL')
        self.teacher = Teacher.objects.get(institute=self.school)
        self.send('grade_deadlines', action='split', rentree='2025-09-08', arret_1='2025-12-05', arret_2='2026-03-13',
                  arret_3='2026-06-05', delai=60)

    def mark(self, term, day, values=(15, 8)):
        query = dict(tab='evaluations', department=self.room.pk, semester=Semester.objects.get(number=term).pk,
                     subject=self.math.pk, date=day, scale=20)
        sheet = self.client.get(url('notes_hub'), query).context.get('sheet') or {}
        response = self.client.post(url('notes_hub'), dict(
            query, action='save_evaluation', revision=sheet.get('revision', ''),
            **{f'mark_{s.pk}': v for s, v in zip((self.awa, self.marc), values)}), follow=True)
        return ' | '.join(str(m) for m in response.context['messages']) if response.context else response.status_code

    def grade_year(self):
        for term, day in ((1, '2025-11-10'), (2, '2026-02-09'), (3, '2026-05-11')):
            self.assertIn('2 note(s)', self.mark(term, day))

    def council(self, term, **query):
        return dict(classe=f'{self.room.pk}:A', trimestre=term, **query)

    def test_whole_direction_closes_the_year(self):
        self.grade_year()
        for role in ('director', 'directeur_general', 'fondateur', 'admin'):
            self.login('d_' + role)
            self.assertIn('annuel(s) synchronisé(s)', self.send(
                'reinscription_admin', action='sync_results', session_id=self.session.pk, auto_publish='on'))

    def test_only_the_role_in_this_school_decides(self):
        """Ni `is_staff`, ni une permission globale, ni la direction d'une autre école ne suffisent."""
        self.grade_year()
        self.send('reinscription_admin', action='sync_results', session_id=self.session.pk, auto_publish='on')
        self.configure(self.school, 2026)
        for name, role in (('censeur', 'academic_officer'), ('secret', 'secretaire')):
            self.agent(name, role)
        granted = Permission.objects.filter(codename__in=('change_reenrollmentderogation', 'change_promotionruleconfig'))
        for user in User.objects.filter(username__in=('censeur', 'secret')):
            user.is_staff = True
            user.save()
            user.user_permissions.set(granted)
        director = User.objects.get(username='d_director')
        derogation = ReenrollmentDerogation.objects.create(
            institute=self.school, student=self.marc, from_session=self.session, requested_level='5ème',
            to_session=InstituteProfile.objects.get(pk=self.school.pk).current_session, reason='Dossier',
            requested_by=director)
        approve = dict(action='approve_derogation', derogation_id=derogation.pk)
        posts = (approve, dict(action='sync_results', session_id=self.session.pk),
                 dict(action='save_config', passing_threshold='5'), dict(action='decide_result'))
        for name in ('censeur', 'secret'):
            self.login(name)
            for data in posts:
                self.assertEqual(self.client.post(url('reinscription_admin'), data).status_code, 403, (name, data))
        # Un membre de la direction privé du module ou de la modification ne décide pas non plus.
        founder = User.objects.get(username='d_fondateur')
        rights = UserModulePermission.objects.create(user=founder, can_edit=False, allowed_modules=list(
            module_names('fondateur', core=True)))
        for change in (dict(can_edit=False), dict(can_edit=True, allowed_modules=['recherche', 'personnel'])):
            UserModulePermission.objects.filter(pk=rights.pk).update(**change)
            self.login('d_fondateur')
            for data in posts:
                self.assertEqual(self.client.post(url('reinscription_admin'), data).status_code, 403, (change, data))
        rights.delete()
        self.open('Collège Voisin', 'v')
        self.assertEqual(self.client.post(url('reinscription_admin'), approve).status_code, 404)
        # Le demandeur n'approuve jamais sa demande, même avec un compte technique.
        User.objects.filter(pk=director.pk).update(is_staff=True)
        self.login('d_director')
        self.assertIn('Une autre personne', self.send('reinscription_admin', **approve))
        derogation.refresh_from_db()
        self.assertEqual(derogation.status, 'pending')
        self.login('d_fondateur')
        self.assertFalse(founder.is_staff)
        self.assertIn('Approuvée', self.send('reinscription_admin', **approve))

    def test_next_year_opens_and_the_past_stays_closed(self):
        self.grade_year()
        self.send('teacher_deadlines', action='single', teacher=self.teacher.pk, trimestre=1, deadline_date='2025-12-20')
        address = url('conseil_classe') + f'?classe={self.room.pk}:A&trimestre=3&year={self.session.pk}'
        self.client.post(address, dict(action='sign', held_on='2026-06-10', president='Direction', secretary='Aya',
                                       present='KOFFI JEAN'))
        council = ClassCouncil.objects.get()
        self.assertTrue(council.signed_at)
        for term in (1, 2, 3):
            self.send('notes_hub', action='toggle_lock_trimestre', trimestre=term)
        self.send('reinscription_admin', action='sync_results', session_id=self.session.pk, auto_publish='on')
        self.assertIn('rouverts', self.configure(self.school, 2026))
        # Les trimestres de la nouvelle année sont ouverts et leurs dates sont à fixer.
        steps = {s['key']: s for s in self.client.get(url('preparer_annee')).context['steps']}
        self.assertEqual(steps['calendrier']['done'], 0)
        self.assertFalse(any(row.is_locked for row in GradeDeadline.calendar(self.school).values()))
        new = self.enroll('TRA LINA', '6ème', born='2014-01-01')
        self.awa, self.marc = new, new
        self.login('koffi')
        today = timezone.localdate()
        self.assertIn('note(s) enregistrée', self.mark(1, today.isoformat(), (12,)))
        # Le conseil de l'année passée se lit, sans réouverture ni nouvelle saisie.
        self.login('d_fondateur')
        page = self.client.get(url('conseil_pv', council.pk), dict(year=self.session.pk))
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context['may_reopen'])
        self.assertIn('terminée', self.send('conseil_pv', council.pk, reason='Erreur'))
        council.refresh_from_db()
        self.assertTrue(council.signed_at)
        self.client.post(url('conseil_classe') + f'?classe={self.room.pk}:A&trimestre=1&year={self.session.pk}',
                         dict(action='save', president='X'))
        self.assertEqual(ClassCouncil.objects.count(), 1)
        self.assertEqual(self.status('conseils_classe', year=self.session.pk), 200)
        # Revenir à l'année clôturée ne la rouvre pas.
        self.assertIn('fermés', self.configure(self.school, 2025))
        self.assertTrue(all(row.is_locked for row in GradeDeadline.calendar(self.school).values()))

    def steps(self):
        return {s['key']: s['state'] for s in self.client.get(url('preparer_annee')).context['steps']}

    def test_every_preparation_step_can_be_completed(self):
        self.login('d_fondateur')
        self.assertEqual(self.steps()['matieres'], 'faire')
        self.send('matieres', ecole=self.school.pk, action='add_programme', matiere=self.math.pk, classes=[self.room.pk],
                  trimestres=[1, 2, 3], coefficient='3')
        self.send('profs_hub', ecole=self.school.pk, action='assign_bulk', teacher=self.teacher.pk,
                  department=[self.room.pk], subjects=[self.math.pk])
        self.send('fee_schedule_create', academic_session=self.session.pk, level='6eme', assignment_status='unassigned',
                  status='active', valid_from='2025-09-01', registration_fee=40000, tuition_fee=120000)
        self.assertEqual(set(self.steps().values()), {'fait'}, self.steps())

    def test_clash_is_explained_once(self):
        slot = dict(action='add_slot', day_of_week=1, start_time='08:00', end_time='09:00', department=self.room.pk,
                    teacher=self.teacher.pk, subject=self.math.pk, room='A1')
        self.send('timetable_hub', **slot)
        page = self.client.post(url('timetable_hub'), slot)
        self.assertContains(page, 'La classe est déjà occupée', 1)
        pp = dict(ecole=self.school.pk, action='assign_pp', teacher=self.teacher.pk, department=self.room.pk)
        self.send('profs_hub', **pp)
        page = self.client.post(url('profs_hub'), pp)
        self.assertContains(page, 'déjà un professeur principal', 1)
        self.assertNotContains(page, 'Classe indice')

    def headcounts(self):
        page = lambda name: self.client.get(url(name)).context  # noqa: E731
        return {page('inscription_hub')['total_enrolled'], page('statistiques_hub')['total_students'],
                page('student_directory')['page'].paginator.count, page('fiche_preparametrage')['total_students'],
                page('photos_hub')['total_count'], page('actualisation_eleves')['stats']['total'],
                self.client.get(reverse('index_view'), follow=True).context['total_students']}

    def test_transferred_pupil_leaves_every_count_and_bill(self):
        self.send('fee_schedule_create', academic_session=self.session.pk, level='6eme', assignment_status='unassigned',
                  status='active', valid_from='2025-09-01', registration_fee=40000, tuition_fee=120000)
        self.assertEqual(self.headcounts(), {2})
        other = self.open('Collège Voisin', 'v')
        self.login('d_director')
        self.send('transferts_eleves', action='create_transfer', student_id=self.marc.pk,
                  from_institute=self.school.pk, to_institute=other.pk, reason='Déménagement')
        accept = dict(action='approve', transfer_id=StudentTransferRequest.objects.get().pk, niveau_label='6ème',
                      classe_indice='A', statut_affecte='Non Affecté')
        # L'école d'origine n'accepte pas à la place de l'école d'accueil.
        self.assertEqual(self.client.post(url('transferts_eleves'), accept).status_code, 404)
        self.assertEqual(self.headcounts(), {2})
        self.login('v_fondateur')
        self.assertIn('rejoint votre école', self.send('transferts_eleves', **accept))
        self.assertEqual(self.headcounts(), {1})
        self.login('d_director')
        self.assertEqual(self.headcounts(), {1})
        rate = FeeSchedule.objects.get(institute=self.school)
        preview = self.client.get(url('fee_schedule_issue', rate.pk)).context['preview']
        self.send('fee_schedule_issue', rate.pk, preview=preview, due_date=timezone.localdate() + timedelta(days=9))
        self.assertEqual(set(FeeInvoice.objects.values_list('student', flat=True)), {self.awa.pk})

    def reenroll(self, pupil, level):
        response = self.client.post(url('reinscription_ancien_detail', pupil.pk), dict(
            action='reenroll', niveau_label=level, classe_indice='A'))
        return ' | '.join(str(m) for m in get_messages(response.wsgi_request)).split(' | ')[-1]

    def test_derogation_needs_two_people_and_archives_keep_the_result(self):
        self.grade_year()
        self.send('reinscription_admin', action='save_config', passing_threshold='10', allow_derogations='on',
                  annual_weighting='122')
        self.send('reinscription_admin', action='sync_results', session_id=self.session.pk, auto_publish='on')
        low = AnnualAcademicResult.objects.get(student=self.marc)
        self.assertEqual((low.classe_label, low.council_closed), ('6ème A', False))
        self.login('d_director')
        self.send('reinscription_admin', action='decide_result', result_id=low.pk, decision='redoublant', reason='Conseil')
        self.configure(self.school, 2026)
        refused = self.reenroll(self.marc, '5ème')
        self.assertEqual(refused.count('Réinscription refusée'), 1)
        self.assertNotIn('INCOMPATIBLE', refused)
        self.send('reinscription_ancien_detail', self.marc.pk, action='request_derogation', derogation_level='5ème',
                  derogation_reason='Dossier médical')
        derogation = ReenrollmentDerogation.objects.get()
        decide = dict(action='approve_derogation', derogation_id=derogation.pk)
        self.assertIn('Une autre personne', self.send('reinscription_admin', **decide))
        self.login('d_directeur_general')
        self.assertIn('Approuvée', self.send('reinscription_admin', **decide))
        done = self.reenroll(self.marc, '5ème')
        self.assertIn('Dérogation officielle', done)
        self.assertNotIn('()', done)
        self.assertIn('5ème A', self.reenroll(self.awa, '5ème'))
        self.assertIn('déjà une inscription', self.reenroll(self.awa, '5ème'))
        self.assertEqual(self.headcounts(), {2})
        rows = self.client.get(url('archives_hub'), dict(session=self.session.pk, vue='resultats')).context['page']
        self.assertEqual([(r['name'], r['classroom'], r['result'].mga) for r in rows],
                         [('KONE AWA', '6ème A', 15), ('YAO MARC', '6ème A', 8)])
        # Un ancien libellé enregistré en double se lit correctement.
        AnnualAcademicResult.objects.update(classe_label='6ème A A')
        page = self.client.get(url('archives_hub'), dict(session=self.session.pk, vue='resultats'))
        self.assertNotContains(page, '6ème A A')


class PrimaryTests(DirectionCase):
    types = ['prescolaire', 'primaire']

    def hire(self, login, room, **extra):
        return self.client.post(url('create_teacher_account'), dict(
            ecole=self.school.pk, nom='KOFFI', prenoms=login, telephone='0701020304', department=room.pk, login=login,
            mp=PASSWORD, mp2=PASSWORD, libelletypeenseignant='PRIMAIRE', **extra))

    def test_master_is_named_with_the_account(self):
        room = self.enroll('KONE AWA', 'CM2', born='2014-01-01').admission_student.choosen_department
        self.enroll('YAO MARC', 'CP1', born='2019-01-01')
        self.assertEqual(self.hire('maitre', room).status_code, 302)
        steps = {s['key']: s for s in self.client.get(url('preparer_annee')).context['steps']}
        self.assertEqual((steps['maitres']['done'], steps['maitres']['total']), (1, 2))
        self.assertContains(self.hire('second', room), 'a déjà un maître')
        self.assertFalse(User.objects.filter(username='second').exists())
        self.login('maitre')
        self.assertEqual(self.status('primaire_compositions'), 200)

    def test_preschool_moves_up_without_a_mark(self):
        pupil = self.enroll('BA LEA', 'GS', born='2020-01-01')
        self.configure(self.school, 2026)
        text = self.send('reinscription_ancien_detail', pupil.pk, action='reenroll', niveau_label='CP1', classe_indice='A')
        self.assertIn('CP1 A', text)
        self.assertNotIn('None', text)
