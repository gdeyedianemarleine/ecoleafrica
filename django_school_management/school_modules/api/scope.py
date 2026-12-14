"""Périmètre des ressources historiques de gestion scolaire."""
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied

from django_school_management.institute.models import InstituteProfile
from ..workspace import workspace


def action_allowed(space, request, view):
    if request.method in permissions.SAFE_METHODS or not space.permissions:
        return True
    needed = {'create': 'can_create', 'destroy': 'can_delete', 'soft_delete': 'can_delete'}
    return getattr(space.permissions, needed.get(view.action, 'can_edit'))


class SchoolResource:
    module = ''
    required_modules = ()
    school_path = ''

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        space = workspace(request)
        finance = self.module == 'comptabilite'
        if self.module in space.denied or space.denied.intersection(self.required_modules):
            raise PermissionDenied()
        if not (space.finance if finance else space.management):
            raise PermissionDenied()
        if request.method not in permissions.SAFE_METHODS:
            if finance and space.policy.finance_mode == 'closed':
                raise PermissionDenied()
            if not action_allowed(space, request, self):
                raise PermissionDenied()
            # Les anciens référentiels sans clé établissement sont partagés.
            if not self.school_path and InstituteProfile.objects.exclude(pk=space.school.pk).exists():
                raise PermissionDenied()

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.school_path:
            return qs
        return qs.filter(**{self.school_path: workspace(self.request).school})

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        if kwargs.get('many'):
            return serializer
        space = workspace(self.request)
        for key, field in serializer.fields.items():
            if key in ('updated_by', 'sent_by', 'granted_by', 'created_by', 'requested_by', 'recorded_by'):
                field.read_only = True
            if getattr(field, 'queryset', None) is None:
                continue
            if key == 'student':
                field.queryset = space.students
            elif key == 'department':
                field.queryset = space.departments
            elif key == 'subject':
                from ..planning import school_subjects
                field.queryset = school_subjects(space.school)
            elif key == 'teacher':
                field.queryset = space.teachers
            elif key == 'result':
                field.queryset = field.queryset.filter(student__in=space.students)
            elif key == 'annual_result':
                field.queryset = field.queryset.filter(institute=space.school, student__in=space.students)
            elif key == 'institute':
                field.queryset = field.queryset.filter(pk=space.school.pk)
            if not field.read_only and self.school_path.split('__')[0] == key:
                field.allow_null = False
                field.required = True
        return serializer
