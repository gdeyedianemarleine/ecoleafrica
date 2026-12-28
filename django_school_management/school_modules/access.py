"""Contrôle commun des accès directs aux modules scolaires."""
from django.core.exceptions import PermissionDenied

from .workspace import workspace

GROUPS = {
    'parametrage': 'parametrage_hub configuration',
    'droits': 'user_access user_privileges permission_matrix manage_school_invitations',
    'etablissement': 'institute_info school_code_self_service regenerate_school_access_code patrimoine_batiments patrimoine_salles patrimoine_equipements autorisations autorisation_piece',
    'trimestres': 'grade_deadlines',
    'coefficients': 'subject_coefficients',
    'dates_profs': 'teacher_deadlines',
    'historique_connexions': 'login_history',
    'mots_passe': 'password_activation',
    'inscription': 'inscription_hub import_assigned inscription_complete nouveaux_affectes reinscription_ancien reinscription_ancien_detail reinscription_collective reinscription_admin modif_inscription class_capacity transferts_eleves repartition_auto actualisation_eleves edition_rapide_lv2_matricules stages print_stage echeances inscriptions_examens demandes_familles demande_famille demande_piece preinscription_reglages',
    'profs': 'pilotage volumes_horaires profs_hub create_teacher_account classes enseignants matieres programme_lycee filieres filiere',
    'statistiques': 'statistiques_hub',
    'notes': 'notes_hub conduite_absences cahier_de_texte devoirs_notifications rapports_officiels rapports_cio conseils_classe conseil_classe conseil_pv daily_attendance attendance_report excuse_absence toggle_conduite_moyenne primaire_compositions primaire_composition primaire_composition_pdf primaire_matieres primaire_annee primaire_livret_pdf primaire_cepe controle_entree seances seance seances_conges seances_heures eleves_suivis suivi_eleve convocation_pdf',
    'impressions': 'impressions_hub print_document cartes carte_personne print_cartes',
    'comptabilite': 'finance_list payment_history student_statement fee_config comptabilite_hub print_receipt fee_schedule_list fee_schedule_create fee_schedule_update fee_schedule_issue fee_invoice_list fee_invoice_create record_payment bulk_payment cash_register_session_list cash_register_open cash_register_close cash_movement_create finance_reports payment_refund_create payment_audit_trail tableau_comptable caisse_rattacher droits_examen paiements_en_ligne paiement_en_ligne_reglages subventions subvention',
    'personnel': 'espace_personnel staff_attendance',
    'staff_time': 'zktime pointeuses pointeuse codes_inconnus pointage_reglages relais_script',
    'payroll': 'payroll payslip',
    'communication': 'announcements announcement_detail student_inbox mark_read',
    'exports_excel': 'exports_excel_hub excel_students',
    'sms': 'sms_hub sms_from_data sms_notification_list sms_bulk_send',
    'photos': 'photos_hub photo_batch diagnostic_images_pdf',
    'archives': 'archives_hub',
    'emploi_du_temps': 'timetable_hub teacher_schedule timetable_pdf schedule_grid schedule_periods',
    'controle_desps': 'desps preinscriptions controle_desps remontee_desps formulaires_officiels formulaire_officiel formulaire_vierge demarche_eleve fichiers_echange export_grades',
    'recherche': 'recherche_globale',  # « demander » reste ouverte : chaque critère contrôle son propre droit
    'fiches_examens': 'fiches_examens print_examen_doc print_examen_etiquettes',
    'autres_actions': 'autres_actions_hub fiche_preparametrage',
}
# Pages ouvertes aux agents autorisés aux démarches DESPS, pas seulement à la direction.
FILE_CHECKS = {'desps', 'preinscriptions', 'fichiers_echange', 'export_grades'}
DESPS_AGENTS = FILE_CHECKS | {'formulaires_officiels', 'formulaire_officiel', 'formulaire_vierge', 'demarche_eleve'}
MODULE = {name: group for group, routes in GROUPS.items() for name in routes.split()}


def check_access(request, name):
    group = MODULE.get(name)
    if not group:
        return
    space = workspace(request)
    if not space.school or group in space.denied:
        raise PermissionDenied
    if group == 'comptabilite' and not space.finance:
        raise PermissionDenied
    if group == 'inscription' and not space.enrollment:
        raise PermissionDenied
    # La direction peut ouvrir certaines années à un agent, sans lui donner d'autre accès.
    if group == 'archives' and not (space.management or (
            space.permissions and 'archives' in (space.permissions.allowed_modules or [])
            and space.permissions.archive_sessions)):
        raise PermissionDenied
    if group in ('recherche', 'photos', 'fiches_examens', 'exports_excel',
                 'autres_actions', 'statistiques', 'droits', 'profs') and not space.management:
        raise PermissionDenied
    if group == 'controle_desps' and name not in DESPS_AGENTS and not space.management:
        raise PermissionDenied
    if group == 'sms' and not (space.management or space.finance):
        raise PermissionDenied
    if name.startswith('cash_') and 'caisse' in space.denied:
        raise PermissionDenied
    writing = request.method not in ('GET', 'HEAD', 'OPTIONS')
    if writing and group in ('comptabilite', 'payroll') and space.policy.finance_mode == 'closed':
        raise PermissionDenied('Exercice clôturé')
    perms = space.permissions
    action = request.POST.get('action', '')
    exporting = (action == 'export' or 'export' in request.GET or
                 (group == 'exports_excel' and writing))
    if exporting and ('exports_excel' in space.denied or (perms and not perms.can_export)):
        raise PermissionDenied
    if name == 'toggle_conduite_moyenne' and not space.management:
        raise PermissionDenied
    if not perms:
        return
    if (name.startswith('print_') or name == 'student_statement') and not perms.can_print:
        raise PermissionDenied
    if writing and name not in FILE_CHECKS | {'formulaire_officiel'}:
        if name == 'profs_hub' and action in ('assign_bulk', 'assign_pp', 'preview_bulk'):
            allowed = perms.can_create
        elif name in ('configuration', 'fee_schedule_update', 'payslip', 'excuse_absence', 'repartition_auto'):
            allowed = perms.can_edit
        elif name in ('record_payment', 'bulk_payment', 'import_assigned', 'inscription_complete', 'announcements',
                     'payroll', 'create_teacher_account', 'cash_register_open') or name.endswith(('_create', '_issue')):
            allowed = perms.can_create
        elif name == 'sms_hub' and action in ('send_sms', 'send_bulk_csv', 'send_queue'):
            allowed = perms.can_create
        elif name == 'transferts_eleves' and action in ('approve', 'reject'):
            allowed = perms.can_edit
        elif action.startswith(('delete', 'remove')):
            allowed = perms.can_delete
        elif action.startswith(('create', 'add')) or (name == 'comptabilite_hub' and action == 'record_payment') or (name == 'timetable_hub' and action in ('preview', 'publish')):
            allowed = perms.can_create
        else:
            allowed = perms.can_edit
        if not allowed:
            raise PermissionDenied
