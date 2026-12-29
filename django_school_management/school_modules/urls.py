from .assigned_import import import_assigned
from . import (
    affectations, autorisations, cartes_vues, catalogue_classes, catalogue_enseignants, catalogue_matieres,
    coefficients, configuration, conseils, desps, echeances, examens_frais, family, family_talk, fichiers_echange,
    formulaires_officiels, grade_exports, inscriptions_examens, paiement_en_ligne_views, patrimoine, photo_batch,
    planning_enseignant, planning_grille, pointeuses_vues, preinscription_famille, preinscriptions, primaire,
    programme_lycee, rapports_officiels, repartition, seances_views, student_space, subventions, tableau_comptable,
    technique, views_personnel,
)
from .timetable_pdf import timetable_pdf
from .family_alerts import retry_sms
from .finance_lists import finance_list
from .sms_delivery import receive_sms
from .sms_info import sms_from_data
from django.views.generic import RedirectView
from .excel_students import excel_students
from django.urls import include, path
from .portrait_view import portrait_view
from . import formulaires_officiels
from . import primaire
from . import configuration, desps, views_personnel, grade_exports, photo_batch, preinscriptions
from . import configuration, conseils, desps, rapports_officiels, views_personnel, grade_exports, photo_batch, preinscriptions
from . import configuration, desps, repartition, views_personnel, grade_exports, photo_batch, preinscriptions
from . import configuration, desps, fichiers_echange, views_personnel, grade_exports, photo_batch, preinscriptions
from . import technique
from . import pilotage, preparation, recherche_phrases, suivi_eleves
from . import views_droits

from django_school_management.accounts import views_school_auth
from . import (
    assistant_view,
    views_academic,
    views_ecolemedia,
    views_extra,
    views_finance,
    views_monecole,
    views_reinscription,
    views_rights,
    views_stats_inscription,
    views_tools,
)

from django_school_management.accounts import views_school_auth
from .suivi_evaluations import suivi_evaluations

app_name = 'school_modules'

urlpatterns = [
    path("rappels/sms/", retry_sms, name="retry_sms"),
    path("sms/reception/", receive_sms, name="receive_sms"),
    path("sms/donnees/", sms_from_data, name="sms_from_data"),
    path("comptabilite/etats/<slug:kind>/", finance_list, name="finance_list"),
    path("parents/connexion/", RedirectView.as_view(pattern_name="parents:login", query_string=True)),
    path("parents/", RedirectView.as_view(pattern_name="parents:home", query_string=True)),
    path("parents/<int:student_id>/recu/<int:document_id>/", RedirectView.as_view(pattern_name="parents:receipt")),
    path("familles/", family.manage, name="family_links"),
    path("familles/echanges/", family_talk.staff_talk, name="family_talk"),
    path('frais/eleves/<int:pk>/releve/', views_finance.student_statement, name='student_statement'),
    path("desps/moyennes/", grade_exports.export_grades, name="export_grades"),
    path('personnel-gestion/', include('django_school_management.school_modules.personnel_urls')),
    path('vie/', include('django_school_management.school_modules.vie_urls')),
    path('desps/preinscriptions/', preinscriptions.preinscriptions_view, name='preinscriptions'),
    path('photos/prive/<uuid:key>/', portrait_view, name='portrait'),
    path('photos/import/', photo_batch.photo_batch_view, name='photo_batch'),
    path('desps/', desps.desps_view, name='desps'),
    path('configuration/', configuration.configure, name='configuration'),
    path('frais/tarifs/<int:pk>/facturation/', views_finance.fee_schedule_issue, name='fee_schedule_issue'),
    # 1. Paramétrage
    path('parametrage/', views_academic.parametrage_hub, name='parametrage_hub'),
    path('parametrage/utilisateurs/', views_academic.user_access_management, name='user_access'),
    path('parametrage/privileges/', views_academic.user_privileges_matrix_view, name='user_privileges'),
    path('parametrage/droits/', views_rights.permission_matrix_view, name='permission_matrix'),
    path('parametrage/trimestres/', views_academic.grade_deadlines_view, name='grade_deadlines'),
    path('parametrage/dates-profs/', views_extra.teacher_deadlines_view, name='teacher_deadlines'),
    path('parametrage/coefficients/', coefficients.subject_coefficients_view, name='subject_coefficients'),
    path('parametrage/caisse/', views_finance.fee_config_view, name='fee_config'),
    path('parametrage/etablissement/', views_extra.institute_info_view, name='institute_info'),
    path('parametrage/historique-connexions/', views_extra.login_history_view, name='login_history'),
    path('parametrage/mots-de-passe/', views_extra.password_activation_view, name='password_activation'),

    # 2. Inscription
    path('inscription/', views_academic.inscription_hub, name='inscription_hub'),
    path('inscription/nouvelle/', views_stats_inscription.inscription_complete_view, name='inscription_complete'),
    path('inscription/nouveaux-affectes/', views_reinscription.nouveaux_affectes_view, name='nouveaux_affectes'),
    path('inscription/affectes/import/', import_assigned, name='import_assigned'),
    path('inscription/reinscription/', views_reinscription.reinscription_ancien_view, name='reinscription_ancien'),
    path('inscription/reinscription/<int:student_id>/', views_reinscription.reinscription_ancien_view, name='reinscription_ancien_detail'),
    path('inscription/reinscription-collective/', views_reinscription.reinscription_collective_view, name='reinscription_collective'),
    path('inscription/regles-passage/', views_reinscription.reinscription_admin_view, name='reinscription_admin'),
    path('inscription/modifications/', views_stats_inscription.modif_inscription_view, name='modif_inscription'),
    path('inscription/effectifs-reinscription/', views_extra.class_capacity_view, name='class_capacity'),

    # 3. Gestion des profs
    path('profs/', affectations.profs_hub, name='profs_hub'),
    path('profs/classes/', catalogue_classes.classes, name='classes'),
    path('profs/matieres/lycee/', programme_lycee.lycee, name='programme_lycee'),
    path('profs/matieres/', catalogue_matieres.matieres, name='matieres'),
    path('profs/enseignants/', catalogue_enseignants.enseignants, name='enseignants'),
    path('profs/creer-compte/', views_extra.create_teacher_account_view, name='create_teacher_account'),

    # 4. Statistiques élèves (6 points statistiques officiels)
    path('statistiques/', views_stats_inscription.statistiques_advanced_view, name='statistiques_hub'),

    # 5. Saisie des notes + Conduite & Absences
    path('notes/', views_academic.notes_hub, name='notes_hub'),
    path('notes/conduite-absences/', views_academic.conduite_absences_view, name='conduite_absences'),

    # 6. Impressions
    path('impressions/', views_academic.impressions_hub, name='impressions_hub'),
    path('impressions/document/<str:doc_type>/', views_academic.print_document_view, name='print_document'),

    # 7. Comptabilité
    path('comptabilite/', views_finance.comptabilite_hub, name='comptabilite_hub'),
    path('comptabilite/recu/<int:pk>/', views_finance.print_receipt_view, name='print_receipt'),

    # 8. Autres actions & pointage personnel
    path('autres-actions/', views_finance.autres_actions_hub, name='autres_actions_hub'),
    path('autres-actions/pointage-personnel/', views_personnel.staff_attendance_view, name='staff_attendance'),

    # 9. Espace du personnel
    path('personnel/', views_finance.espace_personnel_hub, name='espace_personnel'),

    # 10. Génération en Excel
    path('exports-excel/eleves/', excel_students, name='excel_students'),
    path('exports-excel/', views_tools.exports_excel_hub, name='exports_excel_hub'),

    # 11. Gestion des messages SMS
    path('sms/', views_tools.sms_hub, name='sms_hub'),

    # 12. Prise de vue (Photos)
    path('photos/', views_tools.photos_hub, name='photos_hub'),

    # 13. Archives
    path('archives/', views_finance.archives_hub, name='archives_hub'),

    # 14. Emploi du temps & Console Super-Admin Multi-Établissements
    path('emploi-du-temps/pdf/', timetable_pdf, name='timetable_pdf'),
    path('emploi-du-temps/enseignant/', planning_enseignant.teacher_schedule, name='teacher_schedule'),
    path('emploi-du-temps/', views_extra.timetable_hub_view, name='timetable_hub'),
    path('super-admin/', views_extra.super_admin_hub_view, name='super_admin_hub'),

    # 15. Modules complémentaires EcoleMedia (Cahier de texte, Devoirs, Transferts, Répartition, Actualisation)
    path('pedagogie/cahier-de-texte/', views_ecolemedia.cahier_de_texte_view, name='cahier_de_texte'),
    path('pedagogie/devoirs/', views_ecolemedia.devoirs_notifications_view, name='devoirs_notifications'),
    path('inscription/transferts/', views_ecolemedia.transferts_eleves_view, name='transferts_eleves'),
    path('inscription/repartition-auto/', repartition.repartition_auto_view, name='repartition_auto'),
    path('inscription/actualisation/', views_ecolemedia.actualisation_eleves_view, name='actualisation_eleves'),
    path('parametrage/conduite-moyenne/', views_ecolemedia.toggle_conduite_moyenne_view, name='toggle_conduite_moyenne'),
    path('espace-enseignant/', views_ecolemedia.teacher_dashboard_ecolemedia_view, name='teacher_dashboard_ecolemedia'),

    # 16b. Code école auto-gestion (School Code Self-Service)
    path('code-ecole/', views_school_auth.school_code_self_service, name='school_code_self_service'),
    path('code-ecole/regenerer/', views_school_auth.regenerate_school_access_code, name='regenerate_school_access_code'),
    path('code-ecole/invitations/', views_school_auth.manage_school_invitations, name='manage_school_invitations'),

    # 16. Modules complets MonEcoleNumerique (Contrôle DESPS/DECO, Recherche 8 critères & Personnel, Fiches Examens BEPC/BAC)
    path('controle-desps/', views_monecole.controle_desps_view, name='controle_desps'),
    path('recherche/', views_monecole.recherche_globale_view, name='recherche_globale'),
    path('fiches-examens/', views_monecole.fiches_examens_view, name='fiches_examens'),
    path('fiches-examens/imprimer/<str:doc_kind>/<str:exam_type>/', views_monecole.print_examen_doc_view, name='print_examen_doc'),
    path('examen/etiquettes/<str:exam_type>/', views_monecole.print_examen_etiquettes_view, name='print_examen_etiquettes'),
    path('autres-actions/remontee-desps/', views_monecole.remontee_moyennes_desps_view, name='remontee_desps'),
    path('autres-actions/diagnostic-images/', views_monecole.diagnostic_images_pdf_view, name='diagnostic_images_pdf'),
    path('autres-actions/edition-rapide-lv2-matricules/', views_monecole.edition_rapide_lv2_matricules_view, name='edition_rapide_lv2_matricules'),
    path('comptabilite/fiche-preparametrage/', views_monecole.fiche_preparametrage_view, name='fiche_preparametrage'),

    # =================================================================
    # ECOLE PRO AFRICA - MODULE DE GESTION DES FRAIS SCOLAIRES
    # =================================================================

    # 17. Calendriers tarifaires
    path('frais/tarifs/', views_finance.fee_schedule_list, name='fee_schedule_list'),
    path('frais/tarifs/nouveau/', views_finance.fee_schedule_create, name='fee_schedule_create'),
    path('frais/tarifs/modifier/<int:pk>/', views_finance.fee_schedule_update, name='fee_schedule_update'),

    # 18. Facturation
    path('frais/factures/', views_finance.fee_invoice_list, name='fee_invoice_list'),
    path('frais/factures/nouvelle/', views_finance.fee_invoice_create, name='fee_invoice_create'),

    # 19. Paiements
    path('frais/journal/', views_finance.payment_history, name='payment_history'),
    path('frais/paiements/', views_finance.record_payment_view, name='record_payment'),
    path('frais/paiements/groupes/', views_finance.bulk_payment_view, name='bulk_payment'),

    # 20. Caisse
    path('caisse/sessions/', views_finance.cash_register_session_list, name='cash_register_session_list'),
    path('caisse/ouvrir/', views_finance.cash_register_open, name='cash_register_open'),
    path('caisse/clore/<int:pk>/', views_finance.cash_register_close, name='cash_register_close'),
    path('caisse/mouvement/<int:pk>/', views_finance.cash_movement_create, name='cash_movement_create'),

    # 21. Notifications SMS
    path('sms/notifications/', views_finance.sms_notification_list, name='sms_notification_list'),
    path('sms/envoi-batch/', views_finance.sms_bulk_send, name='sms_bulk_send'),

    # 22. Rapports financiers
    path('reports/financiers/', views_finance.finance_reports, name='finance_reports'),

    # 23. Remboursements
    path('frais/rembourser/<int:pk>/', views_finance.payment_refund_create, name='payment_refund_create'),
    path('frais/paiements/<int:pk>/recu.pdf', views_finance.payment_receipt_pdf, name='payment_receipt_pdf'),
    path('frais/audit/<int:pk>/', views_finance.payment_audit_trail, name='payment_audit_trail'),

    # 24. Formulaires officiels de la DESPS et suivi des démarches
    path('desps/formulaires/', formulaires_officiels.hub, name='formulaires_officiels'),
    path('desps/formulaires/<slug:slug>/vierge.pdf', formulaires_officiels.blank, name='formulaire_vierge'),
    path('desps/formulaires/<slug:slug>/<int:pk>/', formulaires_officiels.prepare, name='formulaire_officiel'),
    path('desps/demarches/<int:pk>/', formulaires_officiels.demarche, name='demarche_eleve'),
    # 24. Rapports de l'établissement et conseils de classe
    path('rapports/', rapports_officiels.rapports_officiels, name='rapports_officiels'),
    path('rapports/cio/', rapports_officiels.rapports_cio, name='rapports_cio'),
    path('rapports/conseils/', conseils.conseils_classe, name='conseils_classe'),
    path('rapports/conseils/fiche/', conseils.conseil_classe, name='conseil_classe'),
    path('rapports/conseils/<int:pk>/proces-verbal/', conseils.conseil_pv, name='conseil_pv'),
    # Patrimoine et grille horaire
    path('patrimoine/', patrimoine.rooms, name='patrimoine_salles'),
    path('patrimoine/batiments/', patrimoine.buildings, name='patrimoine_batiments'),
    path('patrimoine/equipements/', patrimoine.assets, name='patrimoine_equipements'),
    path('emploi-du-temps/grille/', planning_grille.schedule_grid, name='schedule_grid'),
    path('emploi-du-temps/plages/', planning_grille.schedule_periods, name='schedule_periods'),
    # 24. Rythme des évaluations du secondaire général
    path('notes/suivi-evaluations/', suivi_evaluations, name='suivi_evaluations'),
    # 24. Fichiers d'échange : modèles, exports et imports
    path('desps/fichiers/', fichiers_echange.fichiers_echange, name='fichiers_echange'),
    # 24. Primaire et préscolaire
    path('primaire/', primaire.compositions, name='primaire_compositions'),
    path('primaire/composition/<int:pk>/', primaire.composition, name='primaire_composition'),
    path('primaire/composition/<int:pk>/bulletins.pdf', primaire.composition_pdf, name='primaire_composition_pdf'),
    path('primaire/matieres/', primaire.subjects, name='primaire_matieres'),
    path('primaire/annee/', primaire.year, name='primaire_annee'),
    path('primaire/annee/<str:classe>/livrets.pdf', primaire.booklet_pdf, name='primaire_livret_pdf'),
    path('primaire/cepe/', primaire.cepe, name='primaire_cepe'),
    # Enseignement technique et professionnel
    path('technique/filieres/', technique.filieres, name='filieres'),
    path('technique/filieres/<int:pk>/', technique.filiere, name='filiere'),
    path('technique/stages/', technique.stages, name='stages'),
    path('technique/stages/<int:pk>/attestation.pdf', technique.print_stage, name='print_stage'),
    # 24. Espace de l'élève
    path('ma-scolarite/', student_space.my_schooling, name='my_schooling'),
    # 24. Assistant « À traiter »
    path('a-traiter/', assistant_view.a_traiter, name='a_traiter'),
    # Pointage : pointeuses, passages et horaires
    path('pointage/', pointeuses_vues.day_page, name='passages_jour'),
    path('pointage/mois/', pointeuses_vues.month_page, name='pointage_mois'),
    path('pointage/horaires/', pointeuses_vues.presence_settings, name='pointage_reglages'),
    path('pointage/codes/', pointeuses_vues.unknown_codes, name='codes_inconnus'),
    path('pointage/pointeuses/', pointeuses_vues.devices, name='pointeuses'),
    path('pointage/pointeuses/relais/', pointeuses_vues.relay_script, name='relais_script'),
    path('pointage/pointeuses/<int:pk>/', pointeuses_vues.device_page, name='pointeuse'),
    # Cartes d'accès et contrôle à l'entrée
    path('cartes/', cartes_vues.cards, name='cartes'),
    path('cartes/imprimer.pdf', cartes_vues.print_cards, name='print_cartes'),
    path('cartes/controle/', cartes_vues.entrance, name='controle_entree'),
    path('cartes/<str:kind>/<int:pk>/', cartes_vues.card_person, name='carte_personne'),
    # Paiements : droits d'examen, tableau comptable et paiement en ligne
    path('comptabilite/tableau/', tableau_comptable.tableau_comptable, name='tableau_comptable'),
    path('comptabilite/caisse/rattacher/', tableau_comptable.cash_attach, name='caisse_rattacher'),
    path('comptabilite/droits-examen/', examens_frais.droits_examen, name='droits_examen'),
    path('comptabilite/paiements-en-ligne/', paiement_en_ligne_views.paiements_en_ligne, name='paiements_en_ligne'),
    path('comptabilite/paiements-en-ligne/reglages/', paiement_en_ligne_views.paiement_en_ligne_reglages,
         name='paiement_en_ligne_reglages'),
    path('paiements/cinetpay/notification/', paiement_en_ligne_views.cinetpay_notification, name='cinetpay_notification'),
    # Obligations : subvention des affectés, autorisations, examens nationaux, échéances
    path('comptabilite/subvention/', subventions.subventions, name='subventions'),
    path('comptabilite/subvention/<int:pk>/', subventions.subvention, name='subvention'),
    path('autorisations/', autorisations.autorisations, name='autorisations'),
    path('autorisations/piece/<int:pk>/', autorisations.autorisation_piece, name='autorisation_piece'),
    path('examens/inscriptions/', inscriptions_examens.inscriptions_examens, name='inscriptions_examens'),
    path('echeances/', echeances.echeances, name='echeances'),
    # Séances prévues, faites et à rattraper
    path('seances/', seances_views.lessons, name='seances'),
    path('seances/fiche/', seances_views.lesson, name='seance'),
    path('seances/jours-sans-cours/', seances_views.closures, name='seances_conges'),
    path('seances/heures/', seances_views.lesson_hours, name='seances_heures'),
    # Préinscriptions déposées par les familles
    path('inscription/demandes-familles/', preinscription_famille.requests, name='demandes_familles'),
    path('inscription/demandes-familles/<int:pk>/', preinscription_famille.detail, name='demande_famille'),
    path('inscription/demandes-familles/piece/<int:pk>/', preinscription_famille.attachment, name='demande_piece'),
    path('inscription/page-familles/', preinscription_famille.page_settings, name='preinscription_reglages'),
    # Assistant par type d'enseignement
    path('preparer-annee/', preparation.preparer_annee, name='preparer_annee'),
    path('eleves-a-suivre/', suivi_eleves.eleves_suivis, name='eleves_suivis'),
    path('eleves-a-suivre/<int:pk>/', suivi_eleves.suivi_eleve, name='suivi_eleve'),
    path('eleves-a-suivre/<int:pk>/convocation.pdf', suivi_eleves.convocation_pdf, name='convocation_pdf'),
    path('aides-decision/', pilotage.pilotage, name='pilotage'),
    path('aides-decision/volumes/', pilotage.volumes_horaires, name='volumes_horaires'),
    path('demander/', recherche_phrases.demander, name='demander'),
    # Droits par rôle et par personne
    path('parametrage/roles/', views_droits.roles_droits, name='roles_droits'),
    path('parametrage/roles/apercu/<int:pk>/', views_droits.apercu, name='apercu_droits'),
]
