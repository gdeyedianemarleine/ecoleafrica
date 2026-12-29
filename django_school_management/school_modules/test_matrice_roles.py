"""Qui ouvre quoi : toutes les adresses, tous les types de compte, deux écoles.

Une adresse ajoutée à l'application doit être rangée dans `ACCES`, sinon le test échoue : c'est voulu. Une page
ouverte à un rôle doit aussi être atteinte par un menu, un lien ou un bouton, ou être expliquée dans `HORS_MENU`.
"""
import json
import logging
import os
import re
from collections import defaultdict
from datetime import timedelta
from html.parser import HTMLParser
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.http import HttpResponse
from django.test.utils import CaptureQueriesContext
from django.urls import Resolver404, URLPattern, get_resolver, resolve, reverse
from django.utils import timezone

from django_school_management.financial_documents.models import IssuedFinancialDocument
from django_school_management.payroll.crypto import encrypt, encrypt_bytes
from django_school_management.payroll.models import PayrollImport, StaffDocument

from .ecole_peuplee import MARK, fill
from .access import module_of
from .droits_models import AccessRight, StaffAccess
from .models import FamilyLink, UserMenuPermission
from .role_policy import DIRECTION, STAFF_ROLES
from .school_setup import SchoolConfiguration
from .test_modules_ecole import SchoolCase

User = get_user_model()
OWN, FOREIGN = 555000, 777000
ROLES = ('admin director directeur_general fondateur academic_officer directeur_etudes educator educateur teacher '
         'accountant comptable econome caissiere secretaire informaticien student parent').split()
# Deux noms pour une même fonction : le second a les mêmes droits que le premier.
TWINS = {'directeur_general': 'director', 'educator': 'educateur', 'accountant': 'comptable'}
# Menus vérifiés à chaque fois ; parcours page par page, trop long, avec MATRICE_COMPLETE=1.
CLOSE = {'academic_officer', 'director', 'fondateur', 'directeur_etudes', 'econome', 'comptable'}
COMPLETE = os.environ.get('MATRICE_COMPLETE') == '1'
TEAMS = {'direction': set(DIRECTION), 'comptables': {'accountant', 'comptable'}, 'éducateurs': {'educator', 'educateur'}}

# Rôles qui ouvrent chaque adresse. « espace: » donne l'espace d'adresses des noms suivants, « -: » aucun.
# « tous » : pages publiques, compte personnel, anciennes adresses redirigées et appels signés par une clé.
ACCES = {
    'direction': '''
        announcement_detail archives_hub autorisation_piece autorisations autres_actions_hub class_capacity classes
        controle_desps create_teacher_account diagnostic_images_pdf enseignants excel_students exports_excel_hub
        family_links family_talk fiche_preparametrage fiches_examens filiere filieres grade_deadlines institute_info
        login_history matieres paiement_en_ligne_reglages parametrage_hub
        apercu_droits password_activation payment_refund_create permission_matrix roles_droits photo_batch photos_hub pilotage
        pointage_reglages preinscription_reglages preparer_annee print_examen_doc print_examen_etiquettes profs_hub
        programme_lycee recherche_globale remontee_desps
        sms_from_data statistiques_hub subject_coefficients suivi_evaluations teacher_deadlines
        toggle_conduite_moyenne user_access user_privileges volumes_horaires academics: batch_list create_batch
        create_department create_subject delete_batch delete_dept delete_subject import_subject_csv update_batch
        update_department update_subject account: approval_with_modification user_approval user_change user_requests
        -: api/modules/access-codes api/modules/access-codes/reactivate api/modules/access-codes/regenerate
        api/modules/access-codes/revoke api/modules/access-codes/suspend api/modules/annual-results
        api/modules/class-capacities api/modules/conduct-absences api/modules/deleted-grades
        api/modules/desps-checks api/modules/exam-candidates api/modules/exam-centers api/modules/grade-deadlines
        api/modules/grade-scales api/modules/invitations api/modules/login-history api/modules/memberships
        api/modules/professeurs-principaux api/modules/promotion-rules api/modules/quartiers
        api/modules/reenrollment-audits api/modules/reenrollment-derogations api/modules/reminders
        api/modules/search api/modules/settings api/modules/sms api/modules/sms/calculate_size api/modules/sms/stats
        api/modules/stats/students api/modules/student-profiles api/modules/subject-coefficients
        api/modules/teacher-assignments api/modules/teacher-deadlines api/students/analytics api/students/export
        api/teachers students: enrollment_admin_review teachers: add_teacher all_teacher create_designation
        delete_teacher designations teacher_details update_teacher''',
    'tous': '''
        cinetpay_notification espace_personnel my_payslip_pdf my_payslips portrait receive_sms retry_sms
        staff_attendance super_admin_hub account: accept_invitation add_user all_accounts dashboard groups login
        password_change password_change_done password_reset password_reset_complete password_reset_confirm
        password_reset_done permission_error profile_complete profile_picture_upload register school_auth_reset
        school_auth_select school_auth_switch super_admin_login verify_school_code_api -: account_change_password
        account_confirm_email account_email account_email_verification_sent account_inactive account_login
        account_reset_password account_reset_password_done account_reset_password_from_key
        account_reset_password_from_key_done account_set_password account_signup api/academics api/modules
        api/payments api/platform api/pointeuse/passages iclock_cdata iclock_heartbeat index_view logo_ecole password_reset
        password_reset_complete password_reset_confirm password_reset_done prometheus-django-metrics
        socialaccount_connections socialaccount_login_cancelled socialaccount_login_error socialaccount_signup
        super_admin_portal tinymce-compressor tinymce-filebrowser tinymce-linklist financial_documents:
        verify_document pages: landing parents: home invite login logout pay pay_return receipt switch payments:
        dashboard_ssl_payments_list preinscription: formulaire recue suivi students: add_student all_student
        paid_registrants rejected_registrants student_details student_list student_my_portal
        students_dashboard_index test_pdf unpaid_registrants''',
    'direction academic_officer directeur_etudes secretaire': '''
        actualisation_eleves cartes demande_famille demande_piece demandes_familles echeances
        edition_rapide_lv2_matricules import_assigned inscription_complete inscription_hub inscriptions_examens
        modif_inscription nouveaux_affectes print_cartes print_stage reinscription_admin reinscription_ancien
        reinscription_ancien_detail reinscription_collective repartition_auto stages transferts_eleves -:
        api/modules/access-cards api/modules/reinscription/collective-execute
        api/modules/reinscription/collective-preview api/modules/reinscription/evaluate
        api/modules/reinscription/execute api/students/applications api/students/applications/statistics
        api/students/bulk_action students: add_counseling_data admission_confirmation admit_student
        admitted_student_list all_applicants alumnus counsel_monthly_report counsel_monthly_report_typed
        counsel_report_monthly_with_date enrollment_add_guardian enrollment_calculate_fees
        enrollment_check_duplicate enrollment_create enrollment_dashboard enrollment_delete enrollment_detail
        enrollment_export enrollment_export_list enrollment_generate_matricule enrollment_import_excel
        enrollment_list enrollment_pdf enrollment_qr enrollment_remove_document enrollment_remove_guardian
        enrollment_step enrollment_upload_document get_json_batch_data mark_as_paid_or_unpaid reject_applicant
        students_by_dept update_online_registrant update_student yearly_graph_api''',
    'direction comptables econome caissiere': '''
        bulk_payment caisse_rattacher cash_movement_create cash_register_close cash_register_open
        cash_register_session_list comptabilite_hub droits_examen fee_config fee_invoice_create fee_invoice_list
        fee_schedule_create fee_schedule_issue fee_schedule_list fee_schedule_update finance_list finance_reports
        paiements_en_ligne payment_audit_trail payment_history payment_receipt_pdf print_receipt record_payment
        sms_bulk_send sms_hub sms_notification_list student_statement tableau_comptable -: api/modules/accounting
        api/modules/exam-fees api/modules/expenses api/modules/fee-configs api/modules/fee-reductions
        api/modules/fee-reductions/cancel api/modules/in-kind-fees api/modules/online-payments
        api/modules/student-dues api/modules/tuition-payments api/modules/tuition-payments/soft_delete
        api/payments/balances api/payments/invoices api/payments/receipts financial_documents: audit_log
        bulk_receipts_pdf cancel_document customizer hub issued_document_pdf preview_pdf receipt_pdf_from_payment
        receipts_list registry send_email share_whatsapp''',
    'direction informaticien': '''
        codes_inconnus configuration pointeuse pointeuses relais_script zktime academics: academic_sessions
        all_semester create_academic_session create_semester create_semesters_bulk delete_academic_session
        delete_semester set_academic_session_current update_academic_session update_semester -:
        api/modules/clock-devices api/modules/staff-attendance institute: institute_config institute_detail
        institute_profile_list onboarding_step1 onboarding_step2 onboarding_step3 onboarding_step4
        set_default_institute setup_school''',
    'comptables admin director directeur_general econome': '''
        payroll: collective collective_action collective_export collective_save deduction_add document_add grid_edit
        grid_new grids import_detail import_template imports initialize line_detail line_pdf monthly_run preferences
        rubric_add rubric_end rubrics run_action run_detail run_documents salary_add scales staff_detail staff_list''',
    'direction academic_officer directeur_etudes teacher': '''
        cahier_de_texte devoirs_notifications notes_hub primaire_annee primaire_cepe
        primaire_composition primaire_composition_pdf primaire_compositions primaire_livret_pdf
        seance seances seances_heures teacher_dashboard_ecolemedia -: api/modules/teacher-unavailability result:
        find_student result_entry subject_groups''',
    'admin director directeur_general': '''
        payroll: approvals audit contract_add contract_end deduction_stop document_open payment_authorize
        payment_cancel right_reset rights run_notify staff_edit staff_new staff_sync''',
    'direction academic_officer directeur_etudes': '''
        conseil_classe conseil_pv conseils_classe export_grades primaire_matieres rapports_cio rapports_officiels
        schedule_periods seances_conges teacher_schedule -: api/academics/report-cards result: create_subject_group
        result_detail_view students: student_sis''',
    'comptables admin econome': '''
        payroll: accounting declaration_action declaration_prepare declarations line_correct rubric_edit rubric_new
        run_start run_step scale_edit scale_new scale_validate state_export''',
    'direction comptables econome': '''
        payroll payslip payslip_pdf subvention subventions financial_documents: bulk_payslips_pdf payroll_list
        payroll_validate payslip_pdf payroll: home_export''',
    'direction academic_officer directeur_etudes informaticien': '''
        demarche_eleve desps fichiers_echange formulaire_officiel formulaire_vierge formulaires_officiels
        preinscriptions''',
    'admin director directeur_general econome caissiere': '''
        payroll: advance_paid payment_detail payment_export payment_prepare payments run_payments''',
    'direction teacher': '''
        eleves_suivis suivi_eleve academics: departments subject_list''',
    'direction éducateurs academic_officer directeur_etudes teacher': '''
        announcements attendance_report conduite_absences convocation_pdf daily_attendance -: api/academics/absences''',
    'direction éducateurs academic_officer directeur_etudes teacher secretaire': '''
        student_directory student_dossier -: api/students api/students/academic_history''',
    'direction éducateurs academic_officer directeur_etudes teacher student': '''
        schedule_grid timetable_hub timetable_pdf -: api/modules/timetable''',
    'direction éducateurs academic_officer directeur_etudes teacher informaticien': '''
        passages_jour pointage_mois -: api/modules/day-presence api/modules/passages''',
    'direction econome': '''
        patrimoine_batiments patrimoine_equipements patrimoine_salles''',
    'student': '''
        mark_read my_schooling student_inbox''',
    'comptables admin director directeur_general academic_officer directeur_etudes econome': '''
        payroll: monthly monthly_collect monthly_decide''',
    'direction superuser': '''
        -: /api/docs/ /api/redoc/ /api/swagger.json''',
    'admin econome caissiere': '''
        payroll: payment_confirm payment_statement''',
    'direction comptables éducateurs academic_officer directeur_etudes teacher econome caissiere secretaire': '''
        a_traiter demander''',
    'superuser': '''
        -: api/platform/* ckeditor_browse ckeditor_upload''',
    'direction academic_officer directeur_etudes teacher student': '''
        result: result_home''',
    'direction éducateurs': '''
        controle_entree''',
    'direction teacher informaticien': '''
        academics: setup_hub''',
    'teacher': '''
        teachers: teacher_my_portal''',
    'direction comptables academic_officer directeur_etudes teacher econome caissiere secretaire student': '''
        carte_personne''',
    'direction éducateurs academic_officer directeur_etudes teacher secretaire student': '''
        -: api/academics/classes''',
    'direction comptables academic_officer directeur_etudes econome caissiere': '''
        payroll: home''',
    'direction academic_officer directeur_etudes teacher secretaire': '''
        impressions_hub print_document''',
    'admin director': '''
        manage_school_invitations regenerate_school_access_code school_code_self_service''',
    'admin academic_officer': '''
        account: create_staff_account''',
    'direction éducateurs academic_officer directeur_etudes': '''
        excuse_absence''',
    'direction academic_officer': '''
        students: delete_student''',
}

# Pages ouvertes à un rôle sans lien visible dans une école ordinaire : chacune a sa raison.
HORS_MENU = {
    # Ouvertes depuis un état que l'école de test n'a pas.
    'account:user_change': 'demande d’accès en attente',
    'financial_documents:payslip_pdf': 'bulletin déjà émis',
    'payroll:run_payments': 'paie validée, prête à payer',
    'school_modules:payslip': 'liste des fiches de paie du mois',
    'school_modules:filiere': 'école d’enseignement technique',
    'school_modules:filieres': 'école d’enseignement technique',
    'school_modules:stages': 'école d’enseignement technique',
    'school_modules:print_stage': 'école d’enseignement technique',
    'school_modules:primaire_cepe': 'classe de CM2',
    'school_modules:primaire_matieres': 'classe du primaire',
    'school_modules:relais_script': 'pointeuse reliée par un relais',
    'school_modules:conseil_pv': 'conseil de classe signé',
    'students:admitted_student_list': 'onglet « Admises » des candidatures, ouvert depuis l’alerte de l’accueil',
    'school_modules:apercu_droits': 'choix d’une personne dans « Rôles et droits »',
    # Réponses lues par un script de la page, sans affichage propre.
    'students:get_json_batch_data': 'promotions d’une classe',
    'students:yearly_graph_api': 'données d’un graphique',
    # Ancienne adresse, conservée pour les favoris.
    'students:counsel_report_monthly_with_date': 'rapport du mois, daté dans l’adresse',
}
SKIP = re.compile(r'^/(static|media|platform|metrics|ckeditor|super-admin)|logout|deconnexion|/school-auth/')
JOURNAL = re.compile(r'"(django_session|school_modules_pagevisit)"')


def allowed():
    """Adresse → rôles, d'après `ACCES`."""
    result = {}
    for who, names in ACCES.items():
        roles = set(ROLES) | {'superuser'} if who == 'tous' else set().union(*(TEAMS.get(w, {w}) for w in who.split()))
        space = 'school_modules:'
        for word in names.split():
            if word.endswith(':') and word != ':':
                space = '' if word == '-:' else word
                continue
            assert space + word not in result, f'{space + word} est rangée deux fois'
            result[space + word] = None if who == 'tous' else roles
    return result


def walk(patterns, space='', prefix=''):
    """Toutes les adresses de l'application, hors administration Django et console de la plateforme."""
    for item in patterns:
        route = prefix + str(item.pattern)
        if isinstance(item, URLPattern):
            if 'format' not in route and 'path:' not in route and '(?P<path>' not in route and 'logout' not in route:
                yield space, item.name, route
        elif item.namespace not in ('admin', 'djdt', 'platform_admin'):
            yield from walk(item.url_patterns, space + (item.namespace + ':' if item.namespace else ''), route)


def fixed(route):
    """Adresse d'API sans son identifiant : `api/modules/sms/`."""
    route = re.sub(r'\(\?P<\w+>(?:[^()]|\([^()]*\))*\)|<[^>]*>', '', route)
    return re.sub(r'\\Z|[\\^$?]', '', route)


def address(route, pk):
    kinds = {'uuid': '11111111-1111-1111-1111-111111111111', 'date': '2026-01-01', 'str': 'x', 'slug': 'x'}
    route = re.sub(r'\(\?P<\w+>(?:[^()]|\([^()]*\))*\)', str(pk), route)
    route = re.sub(r'<(?:(\w+):)?\w+>', lambda m: kinds.get(m[1] or 'str', str(pk)), route)
    return '/' + re.sub(r'\\Z|/\?|[\\^$]', lambda m: '/' if m[0] == '/?' else '', route)


def methods(path, pk):
    if not path.startswith('/api/'):
        return 'get', 'post'
    return ('get', 'patch', 'delete') if path.endswith(f'/{pk}/') else ('get', 'post')


def routes():
    """(nom rangé dans `ACCES`, chemin type)."""
    for space, name, route in walk(get_resolver().url_patterns):
        if route.startswith('api/v1/'):
            parts = [part for part in fixed(route)[7:].split('/') if part]
            yield 'api/platform/*' if parts[:1] == ['platform'] and parts[1:] else 'api/' + '/'.join(parts), route
        elif route.startswith('api/'):
            yield '/' + fixed(route), route
        elif name:
            yield space + name, route


class Page(HTMLParser):
    """Liens, adresses de scripts et formulaires d'une page, comme le ferait un visiteur."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.links, self.forms, self.form, self.select = [], [], None, None
        self.feed(html)
        for script in re.findall(r'<script.*?</script>', html, flags=re.S):
            self.links += [link.split('$')[0] for link in re.findall(
                r'["\'`](/(?:modules|students|api|teachers|paie-rh|documents-financiers|account|result)/[^"\'`\s<>]*)["\'`]',
                script)]

    def handle_starttag(self, tag, attrs):
        attrs = {key: value or '' for key, value in attrs}
        if tag == 'a' and attrs.get('href'):
            self.links.append(attrs['href'].strip())
        self.links += [value for key, value in attrs.items()
                       if value.startswith('/') and (key.startswith(('data-', 'hx-')) or key == 'src')]
        if tag == 'form':
            self.form = {'method': (attrs.get('method') or 'get').lower(), 'action': attrs.get('action', ''),
                         'data': {}, 'buttons': []}
            self.forms.append(self.form)
        if self.form is None or 'disabled' in attrs:
            return
        name, data = attrs.get('name'), self.form['data']
        kind = (attrs.get('type') or ('submit' if tag == 'button' else 'text')).lower()
        if tag in ('input', 'button') and kind in ('submit', 'image'):
            self.form['buttons'].append((name, attrs.get('value', ''), attrs.get('formaction')))
        elif tag == 'input' and name and kind not in ('file', 'button', 'reset'):
            if kind not in ('checkbox', 'radio') or 'checked' in attrs or (kind == 'radio' and name not in data):
                data[name] = attrs.get('value', 'on' if kind in ('checkbox', 'radio') else '')
        elif tag == 'select':
            self.select = name
        elif tag == 'option' and self.select and ('selected' in attrs or not data.get(self.select)):
            data[self.select] = attrs.get('value', '')

    def handle_endtag(self, tag):
        if tag == 'form':
            self.form = None
        elif tag == 'select':
            self.select = None


class RoleCase(SchoolCase):
    def setUp(self):
        super().setUp()
        previous = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, previous)
        self.client.raise_request_exception = False
        calm = patch('rest_framework.throttling.SimpleRateThrottle.allow_request', return_value=True)
        calm.start()
        self.addCleanup(calm.stop)

    def populate(self, linked):
        """Un objet de chaque modèle dans les deux écoles. `linked` : autour de l'élève et de la classe existants."""
        common = {type(row): row.pk for row in (self.session, self.semester, self.designation)}
        own = {type(row): row.pk for row in (
            self.student, self.admission_student, self.department, self.batch, self.teacher, self.subject)}
        for school, pk, text, known in ((self.institute, OWN, 'Témoin', own if linked else {}),
                                        (self.other, FOREIGN, MARK, {})):
            person = User.objects.create(pk=pk, username=f'{text}{pk}', requested_role='teacher', institute=school,
                                         approval_status='p', password='x')
            known, failed = fill(school, {User: person.pk, **common, **known}, pk, text)
            failed.pop('TempSerialID', None)  # L'élève déjà présent a le sien.
            self.assertEqual(failed, {}, 'Modèles que `ecole_peuplee` ne sait pas remplir')
        if not linked:
            return
        # Pièces chiffrées et documents signés : un contenu inventé ne peut ni se déchiffrer ni se vérifier.
        StaffDocument.objects.filter(pk=OWN).update(content=encrypt_bytes(b'x'), content_type='application/pdf')
        PayrollImport.objects.filter(pk=OWN).update(payload_secret=encrypt('[]'))
        IssuedFinancialDocument.objects.filter(pk=OWN).delete()

    def login(self, role):
        if role == 'superuser':
            user = User.objects.create_superuser('operateur', 'operateur@plateforme.test', 'x')
        else:
            user = self.agent('r_' + role, role)
            user.employee_or_student_id = {
                'teacher': self.teacher.employee_id, 'student': self.student.registration_number}.get(role, '')
            user.save()
            if role == 'parent':
                FamilyLink.objects.filter(institute=self.institute).delete()
                FamilyLink.objects.create(parent=user, institute=self.institute, student=self.student)
        self.client.force_login(user)
        return user

    def plain_errors(self):
        """Les milliers de refus attendus ne dessinent pas chacun une page complète."""
        for name, status in (('handler403', 403), ('handler404', 404)):
            light = patch('config.urls.' + name, lambda request, exception, code=status: HttpResponse(status=code), create=True)
            light.start()
            self.addCleanup(light.stop)

    def send(self, method, path, data=None):
        """Réponse et écritures en base ; tout est annulé ensuite."""
        options = {'content_type': 'application/json'} if path.startswith('/api/') and method != 'get' else {}
        connection.queries_log.clear()
        with transaction.atomic(), CaptureQueriesContext(connection) as queries:
            response = getattr(self.client, method)(path, data or {}, **options)
            transaction.set_rollback(True)
        return response, [query['sql'][:120] for query in queries.captured_queries if re.match(
            'INSERT|UPDATE|DELETE', query['sql']) and not JOURNAL.search(query['sql'])]


class MatrixTests(RoleCase):
    maxDiff = None

    def test_every_address_is_classified(self):
        names, known = {name for name, _ in routes()}, allowed()
        self.assertEqual(sorted(names - set(known)), [], 'Adresses à ranger dans ACCES (test_matrice_roles.py)')
        self.assertEqual(sorted(set(known) - names), [], 'Adresses disparues à retirer de ACCES')

    def test_refusals(self):
        """Un rôle absent de `ACCES` n'ouvre pas la page et n'écrit rien ; l'opérateur ne voit aucune école."""
        self.populate(linked=False)
        self.plain_errors()
        known, wrong = allowed(), []
        for role in [role for role in [*ROLES, 'superuser'] if role not in TWINS]:
            self.login(role)
            for name, route in routes():
                if known.get(name) is None or role in known[name]:
                    continue
                path = address(route, OWN)
                for method in reversed(methods(path, OWN)):
                    if method == 'get' and response.status_code == 403 and not path.startswith('/api/'):
                        continue  # Le contrôle du rôle a déjà répondu à l'envoi : la lecture passe par le même.
                    response, writes = self.send(method, path)
                    if writes or response.status_code not in (302, 403, 404, 405):
                        wrong.append((role, method, name, response.status_code, writes[:1]))
        self.assertEqual(wrong, [])

    def test_another_school_is_not_found(self):
        """L'identifiant d'une autre école ne s'ouvre pas, ne s'écrit pas et n'apparaît nulle part."""
        self.populate(linked=False)
        self.plain_errors()
        # L'école A déclare l'enseignement technique : la fiche d'une filière s'ouvre vraiment.
        SchoolConfiguration.objects.update_or_create(
            institute=self.institute, defaults={'types_enseignement': ['secondaire', 'technique']})
        known, wrong = allowed(), []
        known.pop('students:get_json_batch_data')  # Reçoit un code de classe, pas un identifiant : liste vide.
        for role in ('admin', 'teacher', 'student'):
            self.login(role)
            for name, route in routes():
                path = address(route, FOREIGN)
                if known.get(name) is None or role not in known[name] or (role == 'teacher' and 'admin' not in known[name]):
                    continue
                for method in methods(path, FOREIGN):
                    if str(FOREIGN) not in path and method != 'get':
                        continue
                    response, writes = self.send(method, path)
                    if response.status_code >= 500 or (str(FOREIGN) in path and (
                            writes or response.status_code not in (302, 403, 404, 405, 410))):
                        wrong.append((role, method, name, response.status_code, writes[:1]))
                    if not response.streaming and MARK in response.content.decode('utf-8', 'ignore'):
                        wrong.append((role, method, name, 'nom d’une autre école affiché'))
        self.assertEqual(wrong, [])


class SettingsMatrixTests(RoleCase):
    """Après un réglage de l'école, l'écran, le menu et l'API donnent la même réponse."""
    maxDiff = None

    def setUp(self):
        super().setUp()
        self.populate(linked=True)
        self.plain_errors()
        # Aucun réglage ni refus inventé : seuls ceux du test comptent.
        for model in (AccessRight, StaffAccess, UserMenuPermission):
            model.objects.all().delete()
        self.lists = defaultdict(list)
        for name, route in routes():
            path = address(route, OWN)
            if not name.startswith(('api/', 'school_modules:')) or str(OWN) in path or SKIP.search(path):
                continue
            if '/x/' in path or '2026-01' in path or 'post' not in getattr(
                    resolve(path).func, 'actions', {'get': '', 'post': ''}) and name.count('/') > 2:
                continue
            module = module_of(resolve(path))
            if module:
                self.lists[module].append(path)

    def grant(self, module, actions='view', granted=True, **who):
        for action in actions.split():
            AccessRight.objects.create(institute=self.institute, module=module, action=action, granted=granted, **who)

    def seen(self, module):
        """Pages et listes du module qui s'ouvrent, et liens du menu qui y mènent."""
        opened = {path for path in self.lists[module] if self.client.get(path).status_code == 200}
        home = self.client.get('/dashboard/', follow=True)
        menu = (getattr(home, 'context', None) or {}).get('school_menu') or {'modules': []}
        links = [link['url'].partition('?')[0] for entry in menu['modules'] for link in entry['links']]
        links = {link for link in links if module_of(resolve(link)) == module}
        self.assertEqual([link for link in links if self.client.get(link).status_code != 200], [], 'lien de menu refusé')
        return opened, links

    def test_a_module_closed_for_a_role_is_closed_everywhere(self):
        for role, module in (('comptable', 'comptabilite'), ('secretaire', 'inscription'), ('academic_officer', 'controle_desps'),
                             ('teacher', 'communication'), ('informaticien', 'staff_time'), ('caissiere', 'sms')):
            user = self.login(role)
            opened, links = self.seen(module)
            self.assertTrue(opened and links, (role, module))
            self.grant(module, granted=False, role=role)
            self.assertEqual(self.seen(module), (set(), set()), (role, module))
            # L'exception d'une personne ne lève pas un refus fait au rôle.
            self.grant(module, user=user)
            self.assertEqual(self.seen(module), (set(), set()), (role, module))

    def test_a_module_opened_to_one_person(self):
        mate = User.objects.get(pk=self.agent('collegue', 'secretaire').pk)
        user = self.login('secretaire')
        leader = self.agent('chef', 'director')
        for module in ('photos', 'profs', 'statistiques', 'recherche', 'fiches_examens', 'trimestres', 'coefficients',
                       'exports_excel'):
            self.client.force_login(leader)
            reference, _ = self.seen(module)
            self.client.force_login(user)
            self.assertEqual(self.seen(module), (set(), set()), module)
            self.grant(module, user=user)
            opened, links = self.seen(module)
            # Mêmes adresses que la direction, sauf la création de comptes et l'import de photos, qui écrit ; les liens du menu s'ouvrent tous.
            self.assertEqual(reference - opened - {reverse('school_modules:create_teacher_account'),
                                                   reverse('school_modules:photo_batch')}, set(), module)
            self.assertTrue(links, module)
            # Le module est ouvert en lecture seule : aucune écriture par l'API.
            for path in self.lists[module]:
                if path.startswith('/api/'):
                    response, writes = self.send('post', path)
                    self.assertIn(response.status_code, (403, 405), path)
                    self.assertEqual(writes, [], path)
            self.client.force_login(mate)
            self.assertEqual(self.seen(module), (set(), set()), module)

    def test_an_added_action_is_the_only_one_added(self):
        user = self.login('directeur_etudes')
        paths = [path for path in self.lists['coefficients'] if path.startswith('/api/')]
        self.assertTrue(paths)
        self.grant('coefficients', 'view create', user=user)
        response, _ = self.send('post', paths[0])
        self.assertEqual(response.status_code, 400)  # Droit accepté : il ne manque que les valeurs.
        row = f'{paths[0]}{OWN}/'
        for method in ('patch', 'delete'):
            response, writes = self.send(method, row)
            self.assertEqual((response.status_code, writes), (403, []), method)

    def test_an_expired_access_closes_the_school(self):
        user = self.login('comptable')
        self.assertTrue(self.seen('comptabilite')[0])
        access = StaffAccess.objects.create(institute=self.institute, user=user, ends_on=timezone.localdate())
        self.assertTrue(self.seen('comptabilite')[0])
        StaffAccess.objects.filter(pk=access.pk).update(ends_on=timezone.localdate() - timedelta(days=1))
        for module in self.lists:
            self.assertEqual(self.seen(module), (set(), set()), module)
        # Un droit accordé à la personne s'éteint aussi seul, le lendemain.
        user = self.login('caissiere')
        self.grant('photos', user=user)
        self.assertTrue(self.seen('photos')[0])
        AccessRight.objects.filter(user=user).update(ends_on=timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.seen('photos'), (set(), set()))

    def test_followed_classes_limit_screens_and_api(self):
        user = self.login('secretaire')
        empty = type(self.department).objects.create(name='6ème vide', short_name='6V', code=98741, institute=self.institute)
        self.grant('fiches_examens', user=user)
        directory, dossier = reverse('school_modules:student_directory'), reverse(
            'school_modules:student_dossier', args=[self.student.pk])
        self.assertEqual(self.client.get('/api/v1/students/').json()['count'], 1)
        name = self.student.admission_student.name
        self.assertContains(self.client.get(directory), name)
        StaffAccess.objects.create(institute=self.institute, user=user).departments.add(empty)
        self.assertNotContains(self.client.get(directory), name)
        self.assertEqual(self.client.get('/api/v1/students/').json()['count'], 0)
        self.assertEqual(self.client.get(f'/api/v1/students/{self.student.pk}/').status_code, 404)
        self.assertEqual(self.client.get(dossier).status_code, 404)
        # Aucune liste de l'API ne laisse passer l'élève ou sa classe.
        for paths in self.lists.values():
            for path in paths:
                if path.startswith('/api/'):
                    response = self.client.get(path)
                    if response.status_code == 200:
                        self.assertNotIn(name, response.content.decode(), path)

    def test_the_api_never_gives_a_direction_role(self):
        self.login('director')
        invite = {'email': 'agent@example.test', 'role': ''}
        path = '/api/v1/modules/invitations/'
        self.assertIn(path, self.lists['droits'])
        for role in STAFF_ROLES:
            response, writes = self.send('post', path, json.dumps({**invite, 'role': role}))
            self.assertEqual(response.status_code, 201, (role, response.content))
        for role in DIRECTION:
            response, writes = self.send('post', path, json.dumps({**invite, 'role': role}))
            self.assertEqual((response.status_code, writes), (400, []), role)
        # Un agent ne reçoit jamais la gestion des droits, même par un réglage forcé en base.
        user = self.login('secretaire')
        self.grant('droits', 'view create edit', user=user)
        self.assertEqual(self.seen('droits'), (set(), set()))


class NavigationMatrixTests(RoleCase):
    maxDiff = None

    def crawl(self, role):
        """Suit une adresse de chaque sorte depuis l'accueil et envoie chaque formulaire tel qu'il est affiché."""
        todo, seen, sent, problems = [('/dashboard/', 'connexion')], {}, set(), []
        while todo:
            link, source = todo.pop(0)
            parts = urlsplit(link)
            if parts.netloc not in ('', 'testserver') or SKIP.search(parts.path):
                continue
            try:
                match = resolve(parts.path)
            except Resolver404:
                problems.append((role, source, link, 'lien mort'))
                continue
            key = match.view_name, tuple(v for v in match.kwargs.values() if not isinstance(v, int))
            if key in seen:
                continue
            path = parts.path + ('?' + parts.query if parts.query else '')
            response = self.client.get(path)
            seen[key] = response.status_code
            # Une adresse d'envoi citée par un script n'accepte pas la lecture (405) : son droit est vu dans `test_refusals`.
            if response.status_code >= 400 and response.status_code != 405:
                problems.append((role, source, path, response.status_code))
            if response.status_code in (301, 302):
                todo.append((urljoin(path, response['Location']), source))
            if response.status_code != 200 or response.streaming or 'html' not in response.get('Content-Type', ''):
                continue
            page = Page(response.content.decode())
            todo += [(urljoin('http://testserver' + path, href), match.view_name) for href in page.links
                     if not href.startswith(('#', 'mailto:', 'tel:', 'javascript:', 'data:', 'blob:', 'sms:', 'https:'))]
            for form in page.forms:
                for name, value, action in form['buttons'] or [(None, '', None)] * (form['method'] == 'get'):
                    problems += self.press(role, match.view_name, path, form, name, value, action, sent)
        return {name for (name, _), status in seen.items() if status == 200}, problems

    def press(self, role, source, path, form, name, value, action, sent):
        target = urlsplit(urljoin('http://testserver' + path, action or form['action']))
        if form['method'] == 'dialog' or target.netloc != 'testserver' or SKIP.search(target.path):
            return []
        try:
            view = resolve(target.path).view_name
        except Resolver404:
            return [(role, source, target.path, 'bouton mort')]
        data = {**form['data'], **({name: value} if name else {})}
        key = form['method'], view, name, value if not value.isdigit() else '', data.get('action')
        if key in sent:
            return []
        sent.add(key)
        response, _ = self.send(form['method'], target.path + ('?' + target.query if target.query else ''), data)
        if response.status_code in (403, 404) or response.status_code >= 500:
            return [(role, source, target.path, data.get('action') or name, response.status_code)]
        return []

    def test_menus_links_and_buttons(self):
        self.populate(linked=True)
        known, problems, hidden, menus = allowed(), [], defaultdict(set), {}
        paths = {name: address(route, OWN) for name, route in routes()}
        for role in ROLES:
            self.login(role)
            home = self.client.get('/dashboard/', follow=True)
            links = [link for module in (home.context.get('school_menu') or {'modules': []})['modules']
                     for link in module['links']]
            menus[role] = {link['url'] for link in links}
            if role in TWINS:
                continue
            if role in CLOSE and not COMPLETE:
                # Sans parcours, au moins chaque rubrique du menu s'ouvre. Le parcours ouvre aussi le menu.
                problems += [(role, 'menu', link['label'], status) for link in links
                             if (status := self.client.get(link['url']).status_code) != 200]
                continue
            opened, found = self.crawl(role)
            problems += found
            for name in set(known) - opened - set(HORS_MENU):
                if known[name] and role in known[name] and not name.startswith(('api/', '/')):
                    response = self.client.get(paths[name])
                    if response.status_code == 200:
                        hidden[name].add(role)
        for twin, role in TWINS.items():
            self.assertEqual(menus[twin], menus[role], twin)
        self.assertEqual(problems, [])
        self.assertEqual({name: sorted(roles) for name, roles in hidden.items()}, {},
                         'Pages ouvertes sans aucun lien : ajoutez un lien, ou expliquez-les dans HORS_MENU')

    @skipUnless(COMPLETE, 'Parcours long : MATRICE_COMPLETE=1')
    def test_links_and_buttons_after_settings(self):
        """Un agent à qui l'école ouvre des modules en lecture, ou retire l'écriture, ne voit aucun bouton refusé."""
        self.populate(linked=True)
        for model in (AccessRight, StaffAccess, UserMenuPermission):
            model.objects.all().delete()
        problems = []
        for role, given, refused in (
                ('secretaire', 'photos profs statistiques recherche fiches_examens trimestres coefficients exports_excel', ''),
                ('directeur_etudes', 'sms etablissement', 'inscription notes'), ('comptable', '', 'comptabilite')):
            user = self.login(role)
            for module in given.split():
                AccessRight.objects.create(institute=self.institute, user=user, module=module, action='view', granted=True)
            for module in refused.split():
                for action in ('create', 'edit', 'delete', 'print', 'export', 'validate'):
                    AccessRight.objects.create(institute=self.institute, user=user, module=module, action=action, granted=False)
            problems += self.crawl(role)[1]
        self.assertEqual(problems, [])
