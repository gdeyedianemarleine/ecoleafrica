from django_school_management.academics.constants import AcademicsURLConstants
from django_school_management.accounts.constants import AccountURLConstants
from django_school_management.accounts.services.menu import MenuService
from django_school_management.accounts.utils.menu_config import get_menu_config
from django.utils.functional import SimpleLazyObject

from django_school_management.institute.models import InstituteProfile


def attach_institute_data_ctx_processor(request):
    from django_school_management.accounts.views_school_auth import (
        _get_academic_year_label,
        get_selected_school_from_session,
        get_user_authorized_schools,
    )

    institute = get_selected_school_from_session(request)
    if not institute and hasattr(request, 'user') and request.user.is_authenticated:
        institute = getattr(request.user, 'institute', None)
    space = None
    if getattr(getattr(request, 'user', None), 'is_authenticated', False):
        if not request.user.is_superuser:
            from django_school_management.school_modules.workspace import workspace
            space = workspace(request)
            institute = space.school
    elif not institute:
        institute = InstituteProfile.objects.filter(active=True).first()

    authorized_schools = []
    if hasattr(request, 'user') and request.user.is_authenticated:
        authorized_schools = list(get_user_authorized_schools(request.user))

    polytechnic = institute and institute.is_polytechnic
    ctx = {
        "request_institute": institute,
        "space": space,
        "authorized_schools": authorized_schools,
        "active_academic_year": (str(space.session or 'Année non définie') if space
                                 else _get_academic_year_label(institute)),
        "department_label": "Département" if polytechnic else "Classe",
        "semester_label": "Semestre" if polytechnic else "Trimestre",
        "department_label_plural": "Départements" if polytechnic else "Classes",
        "semester_label_plural": "Semestres" if polytechnic else "Trimestres",
    }

    return ctx


def attach_urls_for_common_templates(request):
    from django_school_management.school_modules.navigation import menu

    return dict(
        school_menu=SimpleLazyObject(lambda: menu(request)),
        account_urls=AccountURLConstants,
        academic_urls=AcademicsURLConstants,
    )


def attach_dashboard_menu_items(request):
    if request.user.is_authenticated:
        menu_config = get_menu_config(request.user)

        menu_service = MenuService(menu_config)
        student_menu_items = menu_service.get_menu_items(
            "student", request.user
        )
        teacher_menu_items = menu_service.get_menu_items(
            "teacher", request.user
        )
        return dict(
            student_menu_items=student_menu_items,
            teacher_menu_items=teacher_menu_items,
        )
    return dict(
        student_menu_items=[],
        teacher_menu_items=[],
    )
