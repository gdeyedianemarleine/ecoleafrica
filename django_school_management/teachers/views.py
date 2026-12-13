"""Compatibilité des liens historiques avec l’annuaire de l’école active."""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseGone
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from django_school_management.school_modules.catalogue_enseignants import services
from django_school_management.school_modules.planning import selected
from django_school_management.school_modules.workspace import management_required, workspace


def _directory(request):
    if not request.space.school or 'profs' in request.space.denied:
        raise PermissionDenied
    return request.space.teachers


@never_cache
@management_required
@require_safe
def teachers_view(request):
    _directory(request)
    return redirect('school_modules:enseignants')


@never_cache
@management_required
@require_safe
def add_teacher_view(request):
    _directory(request)
    if not request.space.can_create:
        raise PermissionDenied
    return redirect('school_modules:enseignants')


@never_cache
@management_required
@require_safe
def teacher_detail_view(request, pk):
    teacher = selected(_directory(request).select_related('designation'), str(pk))
    services(request.space, [teacher])
    return render(request, 'teachers/teacher_detail.html', {'teacher': teacher, 'space': request.space})


class teacher_update_view(View):
    @staticmethod
    @never_cache
    @management_required
    def get(request, pk):
        if not request.space.can_edit:
            raise PermissionDenied
        teacher = selected(_directory(request), str(pk))
        return redirect(f"{reverse('school_modules:enseignants')}?modifier={teacher.pk}")


@never_cache
@management_required
@require_safe
def teacher_delete_view(request, pk):
    _directory(request)
    return HttpResponseGone('La suppression directe des fiches est désactivée pour préserver les affectations.')


# La fonction se renseigne désormais sur la fiche de l’enseignant.
create_designation = add_teacher_view


class designation_list_view(View):
    get = staticmethod(teachers_view)


@never_cache
@login_required
@require_safe
def teacher_my_portal(request, teacher_id: str):
    space = workspace(request)
    if not space.school or space.role != 'teacher' or not space.academic:
        raise PermissionDenied
    if request.user.employee_or_student_id != teacher_id or not space.teachers.exists():
        raise Http404
    return redirect('school_modules:teacher_dashboard_ecolemedia')
