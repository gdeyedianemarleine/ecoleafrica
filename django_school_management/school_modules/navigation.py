"""Menu unique de l'école : rubriques, ordre et conditions d'affichage.

Le menu latéral, la barre d'onglets de chaque rubrique et les accès rapides lisent cette liste.
Une entrée masquée n'est pas une protection : chaque vue contrôle elle-même les droits.
"""
from dataclasses import dataclass, field
from typing import Callable

from django.urls import reverse

from .role_policy import DIRECTION
from .school_setup import CYCLES


@dataclass(frozen=True)
class Item:
    label: str
    route: str
    show: Callable
    also: str = ''  # autres pages rattachées au même onglet
    query: str = ''  # réglage d'ouverture de la page


@dataclass(frozen=True)
class Module:
    key: str
    label: str
    icon: str
    section: str
    items: list = field(default_factory=list)
    space: str = ''  # espace d'adresses d'une rubrique qui a déjà ses propres onglets


def on(*menus):
    return lambda s: not s.denied.intersection(menus)


def direction(*menus):
    return lambda s: s.management and not s.denied.intersection(menus)


def both(*tests):
    return lambda s: all(test(s) for test in tests)


def has(*names):
    return lambda s: all(getattr(s, name) for name in names)


def role(*names):
    return lambda s: s.role in names


def pay(*caps):
    return lambda s: bool(s.payroll_caps.intersection(caps)) if caps else bool(s.payroll_caps)


def archives(s):
    return 'archives' not in s.denied and (s.management or bool(
        s.permissions and 'archives' in (s.permissions.allowed_modules or []) and s.permissions.archive_sessions))


def primary(*levels):
    """Rubrique du primaire : visible seulement avec une classe concernée ayant des élèves."""
    def show(s):
        from .primaire import classes
        return any(not levels or item.level in levels for item in classes(s).values())
    return show


ENROLL = has('enrollment')
CREATE = has('enrollment', 'can_create')
GRADES = has('can_grade')
MONEY = has('finance')
REPORTS = both(GRADES, role(*DIRECTION, 'directeur_etudes', 'academic_officer'))
DAILY = 'Au quotidien'
SCHOOL = 'Scolarité'
TEACH = 'Pédagogie'
PAPERS = 'Documents officiels'
STAFF = 'Personnel'
FINANCE = 'Finances'
TALK = 'Communication'
ADMIN = 'Administration'

MODULES = [
    Module('assistant', 'À traiter', 'fa-tasks', DAILY, [
        Item('Points à traiter', 'a_traiter', lambda s: s.academic or s.finance or s.enrollment),
    ]),
    Module('recherche', 'Recherche', 'fa-search', DAILY, [
        Item('Élèves et personnel', 'recherche_globale', direction('recherche')),
    ]),
    Module('statistiques', 'Statistiques élèves', 'fa-chart-pie', DAILY, [
        Item('Effectifs', 'statistiques_hub', has('statistics')),
    ]),
    Module('inscription', 'Inscriptions', 'fa-user-graduate', SCHOOL, [
        Item('Inscrire', 'inscription_complete', CREATE),
        Item('Réinscrire', 'reinscription_ancien', CREATE, 'reinscription_ancien_detail'),
        Item('Réinscription collective', 'reinscription_collective', CREATE),
        Item('Nouveaux affectés', 'nouveaux_affectes', CREATE, 'import_assigned'),
        Item('Candidatures', 'students:all_applicants',
             both(ENROLL, lambda s: s.user.requested_role in ('admin', 'academic_officer')),
             'students:admitted_student_list students:update_online_registrant students:admit_student'),
        Item('Transferts', 'transferts_eleves', ENROLL),
        Item('Suivi des inscriptions', 'inscription_hub', ENROLL),
        Item('Règles de passage', 'reinscription_admin', CREATE),
    ]),
    Module('eleves', 'Élèves et classes', 'fa-address-book', SCHOOL, [
        Item('Dossiers élèves', 'student_directory', lambda s: s.academic or s.enrollment, 'student_dossier'),
        Item('Classes', 'classes', direction('profs')),
        Item('Effectifs des classes', 'class_capacity', direction('inscription')),
        Item('Répartition automatique', 'repartition_auto', ENROLL),
        Item('Modifier une inscription', 'modif_inscription', CREATE),
        Item('Matricules et LV2', 'edition_rapide_lv2_matricules', CREATE),
        Item('Actualiser les élèves', 'actualisation_eleves', CREATE),
        Item('Anciens élèves', 'students:alumnus', ENROLL),
    ]),
    Module('vie', 'Absences et conduite', 'fa-user-clock', SCHOOL, [
        Item('Faire l’appel', 'daily_attendance', has('academic')),
        Item('Bilan des appels', 'attendance_report', has('academic'), 'excuse_absence'),
        Item('Heures d’absence et conduite', 'conduite_absences', has('academic')),
    ]),
    Module('photos', 'Prise de vue', 'fa-camera', SCHOOL, [
        Item('Photos des élèves', 'photos_hub', direction('photos')),
        Item('Import de photos', 'photo_batch', direction('photos')),
        Item('Diagnostic des images', 'diagnostic_images_pdf', direction('photos')),
    ]),
    Module('profs', 'Matières et profs', 'fa-chalkboard-teacher', TEACH, [
        Item('Matières', 'matieres', direction('profs'), 'programme_lycee'),
        Item('Enseignants', 'enseignants', direction('profs')),
        Item('Affectations', 'profs_hub', direction('profs')),
        Item('Créer un compte professeur', 'create_teacher_account', both(direction('profs', 'droits'), has('can_create'))),
    ]),
    Module('cours', 'Cours et planning', 'fa-calendar-week', TEACH, [
        Item('Ma scolarité', 'my_schooling', role('student')),
        Item('Mes cours', 'teacher_dashboard_ecolemedia', both(role('teacher'), has('academic'))),
        Item('Suivi des cours', 'teacher_dashboard_ecolemedia', both(role(*DIRECTION), has('academic'))),
        Item('Emploi du temps', 'schedule_grid', has('can_plan')),
        Item('Semaine et planification', 'timetable_hub', has('can_plan'), 'teacher_schedule'),
        Item('Plages horaires', 'schedule_periods', has('can_create_schedule')),
        Item('Cahier de textes', 'cahier_de_texte', GRADES),
        Item('Devoirs', 'devoirs_notifications', GRADES),
    ]),
    Module('notes', 'Notes et moyennes', 'fa-pen-alt', TEACH, [
        Item('Saisie et résultats', 'notes_hub', GRADES),
        Item('Suivi des évaluations', 'suivi_evaluations', both(direction('notes'), GRADES)),
        Item('Trimestres et arrêt des notes', 'grade_deadlines', direction('trimestres')),
        Item('Dates limites des professeurs', 'teacher_deadlines', direction('dates_profs')),
        Item('Coefficients', 'subject_coefficients', direction('coefficients')),
    ]),
    Module('primaire', 'Primaire et préscolaire', 'fa-child', TEACH, [
        Item('Compositions et bilans', 'primaire_compositions', primary(), 'primaire_composition'),
        Item('Résultats de l’année', 'primaire_annee', primary(*CYCLES['Primaire'])),
        Item('Dossiers CEPE', 'primaire_cepe', primary('CM2')),
        Item('Matières et barèmes', 'primaire_matieres', both(primary(), lambda s: s.role != 'teacher')),
    ]),
    # Rubrique absente des écoles qui n’ont déclaré ni enseignement technique ni professionnel.
    Module('technique', 'Technique et professionnel', 'fa-tools', TEACH, [
        Item('Filières', 'filieres', both(direction('profs'), has('technical')), 'filiere'),
        Item('Stages en entreprise', 'stages', both(ENROLL, has('technical')), 'print_stage'),
    ]),
    Module('impressions', 'Impressions', 'fa-print', PAPERS, [
        Item('Bulletins et documents', 'impressions_hub', has('impressions')),
    ]),
    Module('examens', 'Fiches pour examens', 'fa-tags', PAPERS, [
        Item('Candidats et fiches', 'fiches_examens', direction('fiches_examens')),
    ]),
    Module('desps', 'DESPS et DECO', 'fa-balance-scale', PAPERS, [
        Item('Importer et exporter', 'fichiers_echange', has('desps')),
        Item('Listes et moyennes', 'controle_desps', direction('controle_desps')),
        Item('Vérifier un fichier DESPS', 'desps', has('desps')),
        Item('Préinscriptions', 'preinscriptions', has('desps')),
        Item('Remontée des moyennes', 'remontee_desps', direction('controle_desps')),
        Item('Formulaires officiels', 'formulaires_officiels', has('desps'), 'formulaire_officiel'),
    ]),
    Module('rapports', 'Rapports de l’établissement', 'fa-file-word', PAPERS, [
        Item('Rapports de l’établissement', 'rapports_officiels', REPORTS),
        Item('Conseils de classe', 'conseils_classe', REPORTS, 'conseil_classe conseil_pv'),
        Item('États pour le CIO', 'rapports_cio', REPORTS),
    ]),
    Module('excel', 'Génération en Excel', 'fa-file-excel', PAPERS, [
        Item('Élèves', 'excel_students', both(direction(), has('can_export'))),
        Item('Personnel et autres états', 'exports_excel_hub', both(direction(), has('can_export')), query='?autres=1'),
        Item('Moyennes', 'export_grades', has('desps', 'can_grade', 'can_export')),
    ]),
    Module('archives', 'Archives', 'fa-archive', PAPERS, [
        Item('Années antérieures', 'archives_hub', archives),
    ]),
    Module('personnel', 'Espace du personnel', 'fa-id-badge', STAFF, [
        Item('Personnel et profil', 'espace_personnel', has('profile')),
        Item('Arrivées et sorties', 'staff_attendance', has('pointage')),
        Item('Pointeuse ZKTime', 'zktime', has('staff_time')),
        Item('Mes bulletins de paie', 'my_payslips', has('pointage'), 'my_payslip_pdf'),
        Item('Créer un compte personnel', 'account:create_staff_account', has('can_add_staff')),
    ]),
    Module('paie', 'Paie du personnel', 'fa-wallet', STAFF, [
        Item('Tableau de bord', 'payroll:home', pay()),
        Item('Dossiers', 'payroll:staff_list', pay('staff', 'salary', 'salary_approve', 'compute', 'approve')),
        Item('Configuration collective', 'payroll:collective', pay('salary', 'salary_approve', 'compute', 'approve')),
        Item('Heures et absences', 'payroll:monthly', pay('hours', 'staff', 'compute')),
        Item('Paie mensuelle', 'payroll:monthly_run', pay('compute', 'approve')),
        Item('Paiement des salaires', 'payroll:payments', pay('pay_authorize', 'pay_execute')),
        Item('Écritures de paie', 'payroll:accounting', pay('accounting')),
        Item('Déclarations', 'payroll:declarations', pay('accounting')),
    ], space='payroll:'),
    Module('comptabilite', 'Comptabilité', 'fa-coins', FINANCE, [
        Item('Encaisser', 'record_payment', has('can_collect')),
        Item('Paiement groupé', 'bulk_payment', has('can_collect')),
        Item('Factures', 'fee_invoice_list', MONEY, 'fee_invoice_create student_statement'),
        Item('Journal des paiements', 'payment_history', MONEY, 'payment_audit_trail payment_refund_create'),
        Item('Versements et dépenses', 'comptabilite_hub', MONEY, 'print_receipt'),
        Item('Recouvrement', 'finance_reports', MONEY),
        Item('États et recherche', 'finance_list', MONEY),
        Item('Caisse', 'cash_register_session_list', both(MONEY, on('caisse')),
             'cash_register_open cash_register_close cash_movement_create'),
        Item('Tarifs', 'fee_schedule_list', MONEY, 'fee_schedule_create fee_schedule_update fee_schedule_issue'),
        Item('Droits et scolarité', 'fee_config', MONEY),
        Item('Fiche de renseignements', 'fiche_preparametrage', direction('comptabilite', 'autres_actions')),
    ]),
    Module('documents', 'Documents financiers', 'fa-file-invoice-dollar', FINANCE, [
        Item('Vue d’ensemble', 'financial_documents:hub', MONEY),
        Item('Reçus', 'financial_documents:receipts_list', MONEY),
        Item('Bulletins de paie', 'financial_documents:payroll_list', has('payroll')),
        Item('Fiches de paie simples', 'payroll', has('payroll'), 'payslip'),
        Item('Modèles', 'financial_documents:customizer', MONEY),
        Item('Registre et duplicatas', 'financial_documents:registry', MONEY),
        Item('Journal d’audit', 'financial_documents:audit_log', MONEY),
    ]),
    Module('messages', 'Messages', 'fa-comments', TALK, [
        Item('SMS', 'sms_hub', both(on('sms'), lambda s: s.management or s.finance)),
        Item('SMS absences, notes, moyennes', 'sms_from_data', direction('sms', 'notes')),
        Item('Notifications de paiement', 'sms_notification_list', both(on('sms'), MONEY)),
        Item('Messages aux classes', 'announcements', both(has('academic'), on('communication')), 'announcement_detail'),
        Item('Mes messages', 'student_inbox', both(role('student'), on('communication'))),
    ]),
    Module('familles', 'Familles', 'fa-users', TALK, [
        Item('Accès des parents', 'family_links', direction('droits', 'inscription')),
        Item('Échanges', 'family_talk', direction('communication')),
    ]),
    Module('parametrage', 'Paramétrage', 'fa-sliders-h', ADMIN, [
        Item('Vue d’ensemble', 'parametrage_hub', direction('parametrage')),
        Item('Configuration', 'configuration', has('configure')),
        Item('Établissement', 'institute_info', direction('parametrage', 'etablissement')),
        Item('Utilisateurs', 'user_access', direction('droits')),
        Item('Demandes d’accès', 'account:user_requests', direction('droits'), 'account:approval_with_modification'),
        Item('Privilèges', 'user_privileges', direction('droits')),
        Item('Droits par menu', 'permission_matrix', direction('droits')),
        Item('Mots de passe', 'password_activation', direction('mots_passe')),
        Item('Connexions', 'login_history', direction('historique_connexions')),
    ]),
    Module('patrimoine', 'Patrimoine', 'fa-building', ADMIN, [
        Item('Salles', 'patrimoine_salles', has('patrimoine')),
        Item('Bâtiments', 'patrimoine_batiments', has('patrimoine')),
        Item('Équipements et inventaire', 'patrimoine_equipements', has('patrimoine')),
    ]),
    Module('autres', 'Autres actions', 'fa-th-large', ADMIN, [
        Item('Toutes les actions', 'autres_actions_hub', direction('autres_actions')),
    ]),
]


def full(route):
    return route if ':' in route else 'school_modules:' + route


def address(route):
    if route == 'finance_list':
        return reverse('school_modules:finance_list', args=['versements'])
    return reverse(full(route))


def menu(request):
    """Rubriques visibles et rubrique de la page affichée."""
    if hasattr(request, '_school_menu'):
        return request._school_menu
    from django_school_management.payroll.rights import capabilities
    from .workspace import workspace

    result = {'sections': [], 'modules': [], 'current': None}
    request._school_menu = result
    if not getattr(request, 'user', None) or not request.user.is_authenticated or request.user.is_superuser:
        return result
    space = workspace(request)
    if not space.school:
        return result
    space.payroll_caps = capabilities(request)
    match = getattr(request, 'resolver_match', None)
    here = f'{match.namespace}:{match.url_name}' if match and match.namespace else match.url_name if match else ''
    for module in MODULES:
        items = [{
            'label': item.label, 'url': address(item.route) + item.query,
            'active': here in [full(route) for route in (item.route, *item.also.split())],
        } for item in module.items if item.show(space)]
        # Les pages de paie s'ouvrent aussi depuis un détail : toute la rubrique reste sélectionnée.
        inside = any(item['active'] for item in items) or bool(module.space and here.startswith(module.space))
        if not items:
            continue
        entry = {
            'key': module.key, 'label': module.label, 'icon': module.icon, 'links': items, 'url': items[0]['url'],
            'active': inside, 'bar': len(items) > 1 and not module.space,
        }
        if inside:
            result['current'] = entry
        result['modules'].append(entry)
        if not result['sections'] or result['sections'][-1]['label'] != module.section:
            result['sections'].append({'label': module.section, 'modules': []})
        result['sections'][-1]['modules'].append(entry)
    return result
