"""Compatibilité des liens enregistrés avant la configuration en français."""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect

from django_school_management.school_modules.workspace import workspace


@login_required
def configuration_ecole(request, institute_pk=None):
    space = workspace(request)
    if not space.configure or not space.school or institute_pk not in (None, space.school.pk):
        raise PermissionDenied
    return redirect('school_modules:configuration')
