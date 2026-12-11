from django_school_management.accounts.models import User
from django_school_management.accounts.request_context import RequestUserContext
from django_school_management.students.constants import StudentsURLConstants
from django_school_management.teachers.constants import TeachersURLConstants


def get_menu_config(user: User):
    all_teachers = dict(name=TeachersURLConstants.all_teacher, title="Enseignants")
    teacher_designations = dict(
        name=TeachersURLConstants.designations, title="Fonctions"
    )

    add_student = {
        "name": StudentsURLConstants.add_student,
        "title": "Nouvelle candidature",
    }
    add_teacher = {
        "name": TeachersURLConstants.add_teacher,
        "title": "Ajouter un enseignant"
    }
    all_students = {
        "name": StudentsURLConstants.all_student,
        "title": "Liste des étudiants",
    }
    add_result = {"name": "result:result_entry", "title": "Ajouter un résultat"}
    results_index = {"name": "result:result_home", "title": "Résultats"}
    alumnus = {"name": StudentsURLConstants.alumnus, "title": "Anciens élèves"}

    student_my_profile = {
        "name": StudentsURLConstants.student_my_portal,
        "title": "Mon espace",
        "args": [user.employee_or_student_id],
    }
    teacher_my_profile = {
        "name": TeachersURLConstants.teacher_my_portal,
        "title": "Mon espace",
        "args": [user.employee_or_student_id],
    }

    MENU_CONFIG = {
        "student": [
            {
                "groups": {"teacher", "admin"},
                "urls": [
                    all_students,
                    add_result,
                ],
            },
            {"groups": {"student"}, "urls": [student_my_profile]},
            {
                "groups": {"student", "teacher", "admin"},
                "urls": [
                    results_index,
                    alumnus,
                ],
            },
            {
                "groups": {"admin", "academic_officer"},
                "urls": [
                    add_student,
                    all_students,
                    alumnus,
                ],
            },
        ],
        "teacher": [
            {
                "groups": {"teacher", "admin"},
                "urls": [
                    all_teachers,
                ],
            },
            {
                "groups": {"student"},
                "urls": [all_teachers],
            },
            {
                "groups": {"teacher"},
                "urls": [teacher_my_profile],
            },
            {
                "groups": {"editor"},
                "urls": [
                    all_teachers,
                ],
            },
            {
                "groups": {"academic_officer"},
                "urls": [all_teachers],
            },
            {
                "groups": {"admin"},
                "urls": [teacher_designations, add_teacher],
            },
        ],
    }
    return MENU_CONFIG
