"""Build a disposable demo or run explicitly requested first-time setup in production."""
import os
from pathlib import Path


def initialize_production():
    if (os.environ.get('VERCEL_ENV') != 'production'
            or os.environ.get('VERCEL_GIT_COMMIT_REF') != 'main'
            or not os.environ.get('ECOLE_INITIAL_ADMIN_EMAIL')
            or not os.environ.get('ECOLE_INITIAL_ADMIN_HASH')):
        return
    if os.environ.get('DB_SCHEMA') != 'ecoleafrica' or not os.environ.get('DB_HOST'):
        raise RuntimeError('Initialisation réservée au schéma privé ecoleafrica.')
    os.environ.update(VERCEL='1', DJANGO_SETTINGS_MODULE='config.settings')
    import django
    from django.core.management import call_command
    from django.core.management.base import CommandError

    django.setup()
    try:
        call_command('initialiser_plateforme')
    except CommandError as exc:
        raise RuntimeError(str(exc)) from None
    except Exception:
        raise RuntimeError('Échec de l’initialisation. Vérifiez la configuration privée.') from None


def complete_catalogue():
    from django_school_management.school_modules.shared_subjects import populate_subjects

    catalogue, created = populate_subjects()
    print(f"Catalogue du secondaire · {len(catalogue)} rubriques, {created} ajouts.")


# Toute nouvelle migration s'ajoute ici, dans l'ordre d'exécution. `test_production_migrations` signale un oubli.
TARGETS = [
    ('students', '0040_private_portrait'),
    ('school_modules', '0020_family_portal'),
    ('school_modules', '0021_family_alerts'),
    ('school_modules', '0022_configuration_ecole'),
    ('school_modules', '0023_evaluations'),
    ('school_modules', '0024_coefficients_niveau'),
    ('school_modules', '0025_modules_par_ecole'),
    ('school_modules', '0026_transfert_dossier'),
    ('school_modules', '0027_demarches_officielles'),
    ('result', '0012_annee_des_moyennes'),
    ('financial_documents', '0002_payrollentry_engine_detail'),
    ('payroll', '0001_initial'),
    ('school_modules', '0028_conseils_classe'),
    ('school_modules', '0029_patrimoine_plages'),
    ('school_modules', '0030_regles_secondaire'),
    ('school_modules', '0031_fichiers_echange'),
    ('school_modules', '0032_primaire'),
    ('school_modules', '0033_enseignement_technique'),
    ('school_modules', '0034_assistant'),
    ('curriculum', '0004_enseignement_technique'),
    ('institute', '0020_enseignement_technique'),
    ('students', '0041_enseignement_technique'),
    ('school_modules', '0035_presence'),
    ('school_modules', '0036_pointeuses'),
    ('school_modules', '0037_cartes'),
    ('school_modules', '0038_paiements'),
    ('school_modules', '0039_enseignements'),
    ('school_modules', '0040_obligations'),
    ('school_modules', '0041_seances_preinscriptions'),
    ('school_modules', '0042_droits_fins'),
]


def migrate_private_tables():
    """Seules les tables de portraits, du portail familial, de la configuration, des évaluations, des coefficients par niveau et des conseils de classe sont autorisées."""
    if os.environ.get('VERCEL_ENV') != 'production' or os.environ.get('VERCEL_GIT_COMMIT_REF') != 'main':
        return
    if os.environ.get('DB_SCHEMA') != 'ecoleafrica' or not os.environ.get('DB_HOST'):
        raise RuntimeError('Schéma privé indisponible.')
    os.environ.update(VERCEL='1', DJANGO_SETTINGS_MODULE='config.settings')
    import django
    django.setup()
    from django.db import connection, transaction
    from django.db.migrations.executor import MigrationExecutor

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_schema(), pg_advisory_xact_lock(724364, 811905)")
            if cursor.fetchone()[0] != 'ecoleafrica':
                raise RuntimeError('Schéma inattendu.')
        executor = MigrationExecutor(connection)
        pending = [t for t in TARGETS if t not in executor.loader.applied_migrations]
        if pending:
            plan = executor.migration_plan(pending)
            if [(m.app_label, m.name, reverse) for m, reverse in plan] != [(*t, False) for t in pending]:
                raise RuntimeError('Migrations hors périmètre, initialisation interrompue.')
            executor.migrate(pending, plan=plan)
        with connection.cursor() as cursor:
            cursor.execute('SELECT name, image, created FROM ecoleafrica.students_privateportrait LIMIT 0')
            cursor.execute('SELECT parent_id, student_id, active FROM ecoleafrica.school_modules_familylink LIMIT 0')
            cursor.execute('SELECT link_id, body FROM ecoleafrica.school_modules_familymessage LIMIT 0')
            cursor.execute('SELECT link_id, starts_at FROM ecoleafrica.school_modules_familymeeting LIMIT 0')
            cursor.execute('SELECT student_id, kind FROM ecoleafrica.school_modules_studentsanction LIMIT 0')
            cursor.execute('SELECT link_id, status FROM ecoleafrica.school_modules_familyalert LIMIT 0')
            cursor.execute('SELECT institute_id, level, subject_id, coefficient FROM ecoleafrica.school_modules_levelcoefficient LIMIT 0')
            cursor.execute('SELECT queued_at, provider_id FROM ecoleafrica.school_modules_smsmessage LIMIT 0')
            cursor.execute('SELECT institute_id, trimestre FROM ecoleafrica.school_modules_gradedeadline LIMIT 0')
            cursor.execute('SELECT student_id, due FROM ecoleafrica.school_modules_previousyearbalance LIMIT 0')
            cursor.execute('SELECT new_student_id, matricule FROM ecoleafrica.school_modules_studenttransferrequest LIMIT 0')
            cursor.execute('SELECT institute_id, student_id, numero, statut FROM ecoleafrica.school_modules_demarcheofficielle LIMIT 0')
            cursor.execute('SELECT institute_id, key, capacity FROM ecoleafrica.school_modules_room LIMIT 0')
            cursor.execute('SELECT institute_id, key FROM ecoleafrica.school_modules_building LIMIT 0')
            cursor.execute('SELECT institute_id, quantity, retired_on FROM ecoleafrica.school_modules_asset LIMIT 0')
            cursor.execute('SELECT institute_id, kind, start_time FROM ecoleafrica.school_modules_timetableperiod LIMIT 0')
            cursor.execute('SELECT council_reason, exam_mention, proposed_decision, proposal_note FROM ecoleafrica.school_modules_annualacademicresult LIMIT 0')
            cursor.execute('SELECT annual_weighting, council_threshold, exclusion_threshold FROM ecoleafrica.school_modules_promotionruleconfig LIMIT 0')
            cursor.execute('SELECT institute_id, level, scale FROM ecoleafrica.school_modules_primarysubject LIMIT 0')
            cursor.execute('SELECT department_id, period, published_at FROM ecoleafrica.school_modules_composition LIMIT 0')
            cursor.execute('SELECT composition_id, scale FROM ecoleafrica.school_modules_compositionsubject LIMIT 0')
            cursor.execute('SELECT subject_id, student_id, score FROM ecoleafrica.school_modules_compositionmark LIMIT 0')
            cursor.execute('SELECT student_id, birth_certificate FROM ecoleafrica.school_modules_cepefile LIMIT 0')
            cursor.execute('SELECT institute_id, sigle, seuil FROM ecoleafrica.school_modules_filiere LIMIT 0')
            cursor.execute('SELECT filiere_id, subject_id, type FROM ecoleafrica.school_modules_matierefiliere LIMIT 0')
            cursor.execute('SELECT student_id, debut, fin FROM ecoleafrica.school_modules_stage LIMIT 0')
            cursor.execute('SELECT types_enseignement FROM ecoleafrica.school_modules_schoolconfiguration LIMIT 0')
            cursor.execute('SELECT institute_id, moyenne, delai_notes FROM ecoleafrica.school_modules_assistantsettings LIMIT 0')
            cursor.execute('SELECT institute_id, pin, token, staff_file_id FROM ecoleafrica.school_modules_accesscard LIMIT 0')
            cursor.execute('SELECT institute_id, user_id, image FROM ecoleafrica.school_modules_cardphoto LIMIT 0')
            cursor.execute('SELECT institute_id, serial, key_hash FROM ecoleafrica.school_modules_clockdevice LIMIT 0')
            cursor.execute('SELECT institute_id, level, amount FROM ecoleafrica.school_modules_subsidyrate LIMIT 0')
            cursor.execute('SELECT institute_id, status, carried FROM ecoleafrica.school_modules_subsidystatement LIMIT 0')
            cursor.execute('SELECT statement_id, student_id, excluded FROM ecoleafrica.school_modules_subsidyline LIMIT 0')
            cursor.execute('SELECT statement_id, kind, cancelled_at FROM ecoleafrica.school_modules_subsidymovement LIMIT 0')
            cursor.execute('SELECT institute_id, holder, expires_on FROM ecoleafrica.school_modules_officialauthorization LIMIT 0')
            cursor.execute('SELECT authorization_id, content_type FROM ecoleafrica.school_modules_authorizationdocument LIMIT 0')
            cursor.execute('SELECT institute_id, due_on, done_on FROM ecoleafrica.school_modules_officialdeadline LIMIT 0')
            cursor.execute('SELECT student_id, exam, status FROM ecoleafrica.school_modules_examregistration LIMIT 0')
            cursor.execute('SELECT institute_id, exam, amount FROM ecoleafrica.school_modules_examstatefee LIMIT 0')
            cursor.execute('SELECT institute_id, device_id, pin, at, refused FROM ecoleafrica.school_modules_passage LIMIT 0')
            cursor.execute('SELECT institute_id, mark_students, student_days FROM ecoleafrica.school_modules_presencesettings LIMIT 0')
            cursor.execute('SELECT institute_id, day, departments, absents FROM ecoleafrica.school_modules_presenceday LIMIT 0')
            cursor.execute('SELECT department_id, weekday, start FROM ecoleafrica.school_modules_classhours LIMIT 0')
            cursor.execute('SELECT institute_id, kind, "start", "end" FROM ecoleafrica.school_modules_schoolclosure LIMIT 0')
            cursor.execute('SELECT institute_id, valid_from FROM ecoleafrica.school_modules_lessonsettings LIMIT 0')
            cursor.execute('SELECT slot_id, since, until FROM ecoleafrica.school_modules_pastlesson LIMIT 0')
            cursor.execute('SELECT institute_id, day, makeup_status FROM ecoleafrica.school_modules_lessonfollowup LIMIT 0')
            cursor.execute('SELECT institute_id, token, enabled FROM ecoleafrica.school_modules_familyrequestsettings LIMIT 0')
            cursor.execute('SELECT institute_id, number, status FROM ecoleafrica.school_modules_familyrequest LIMIT 0')
            cursor.execute('SELECT request_id, content FROM ecoleafrica.school_modules_familyrequestfile LIMIT 0')
            cursor.execute('SELECT institute_id, level, subject_id, hours FROM ecoleafrica.school_modules_weeklyhours LIMIT 0')
            cursor.execute('SELECT institute_id, teacher_id, hours FROM ecoleafrica.school_modules_teacherservice LIMIT 0')
            cursor.execute('SELECT stages_attendus FROM ecoleafrica.school_modules_filiere LIMIT 0')
            cursor.execute('SELECT moyenne_primaire, baisse_primaire FROM ecoleafrica.school_modules_assistantsettings LIMIT 0')
            cursor.execute('SELECT ac_session_id FROM ecoleafrica.result_result LIMIT 0')
            cursor.execute('SELECT user_id, route, day FROM ecoleafrica.school_modules_pagevisit LIMIT 0')
            cursor.execute('SELECT result_id, evaluated_on, scale, score FROM ecoleafrica.school_modules_evaluationmark LIMIT 0')
            cursor.execute('SELECT institute_id, nommage, logo_key FROM ecoleafrica.school_modules_schoolconfiguration LIMIT 0')
            cursor.execute('SELECT institute_id, tableau_honneur FROM ecoleafrica.school_modules_councilsettings LIMIT 0')
            cursor.execute('SELECT ac_session_id, section, term, minutes, signed_at FROM ecoleafrica.school_modules_classcouncil LIMIT 0')
            cursor.execute('SELECT council_id, action, minutes FROM ecoleafrica.school_modules_councilevent LIMIT 0')
            cursor.execute('SELECT engine_detail FROM ecoleafrica.financial_documents_payrollentry LIMIT 0')
            cursor.execute('SELECT run_id, staff_id, result FROM ecoleafrica.payroll_payrollline LIMIT 0')
            cursor.execute('SELECT institute_id, drenet_code, homework_weight FROM ecoleafrica.school_modules_exchangesettings LIMIT 0')
            cursor.execute('SELECT staff_id, cycle, arrived_on FROM ecoleafrica.school_modules_staffpost LIMIT 0')
            cursor.execute('SELECT institute_id, exam, amount FROM ecoleafrica.school_modules_examfee LIMIT 0')
            cursor.execute('SELECT institute_id, active FROM ecoleafrica.school_modules_onlinepaymentsettings LIMIT 0')
            cursor.execute('SELECT reference, status, allocation_id FROM ecoleafrica.school_modules_onlinepayment LIMIT 0')
            cursor.execute('SELECT ac_session_id FROM ecoleafrica.school_modules_feeinvoice LIMIT 0')
            cursor.execute('SELECT related_tuition_id FROM ecoleafrica.school_modules_cashmovement LIMIT 0')
            cursor.execute('SELECT institute_id, role, user_id, module, action, granted, ends_on FROM ecoleafrica.school_modules_accessright LIMIT 0')
            cursor.execute('SELECT institute_id, user_id, ends_on, levels, follow_role FROM ecoleafrica.school_modules_staffaccess LIMIT 0')
            cursor.execute('SELECT staffaccess_id, department_id FROM ecoleafrica.school_modules_staffaccess_departments LIMIT 0')
            cursor.execute('SELECT institute_id, author_id, summary FROM ecoleafrica.school_modules_accessrightlog LIMIT 0')

        # Même verrou et même schéma privé. Aucun changement aux programmes ni aux notes.
        complete_catalogue()


def main():
    if os.environ.get("DATABASE_URL") or os.environ.get("DB_HOST"):
        migrate_private_tables()
        initialize_production()
        return

    os.environ.update(VERCEL="1", BUILD_DEMO="1", DJANGO_SETTINGS_MODULE="config.settings")
    import django
    from django.core.management import call_command

    django.setup()
    demo = Path(__file__).resolve().parent / "config" / "demo.sqlite3"
    if demo.exists():
        raise RuntimeError("La base de démonstration doit être générée dans un dossier propre.")
    call_command("migrate", interactive=False, verbosity=0)
    complete_catalogue()
    password = os.environ.get("ECOLE_DEMO_PASSWORD")
    if not password:
        return

    from django.contrib.auth import get_user_model
    from django.db import transaction
    from rolepermissions.roles import assign_role
    from django_school_management.institute.models import InstituteProfile
    from django_school_management.school_modules.models import SchoolAccessCode, UserSchoolMembership

    with transaction.atomic():
        school = InstituteProfile.objects.create(
            name="École Horizon · Démonstration", school_code="4726", country="CI",
            active=True, onboarding_completed=True,
        )
        SchoolAccessCode.objects.create(
            institute=school, access_code=school.school_code, status=SchoolAccessCode.STATUS_ACTIVE,
        )
        user = get_user_model().objects.create_user(
            username="direction", email="direction@example.com", password=password,
            first_name="Direction", last_name="École Horizon", institute=school,
            requested_role="admin", approval_status="a", is_active=True,
        )
        assign_role(user, "admin")
        UserSchoolMembership.objects.create(user=user, institute=school, role="admin", is_active=True)


if __name__ == "__main__":
    main()
