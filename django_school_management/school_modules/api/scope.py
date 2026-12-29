"""Périmètre des ressources historiques de gestion scolaire."""
from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied

from django_school_management.institute.models import InstituteProfile
from ..workspace import workspace


class NoDelete:
    """Une écriture comptable ou un dossier ne se supprime pas : on l'annule ou on le corrige."""
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']


class NoChange:
    """Un montant enregistré ne se réécrit pas : on annule l'écriture, puis on la saisit de nouveau."""
    http_method_names = ['get', 'post', 'delete', 'head', 'options']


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
        # Comme l'écran : la direction, ou l'agent à qui l'école a ouvert ce module.
        if not (space.finance if finance else space.leads(self.module) if self.module else space.management):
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
        if getattr(self, 'swagger_fake_view', False):
            return qs.none()
        if not qs.ordered:
            qs = qs.order_by('pk')
        if not self.school_path:
            return qs
        space = workspace(self.request)
        qs = qs.filter(**{self.school_path: space.school})
        if self.school_path.endswith('department__institute'):
            qs = space.limit(qs, self.school_path.removesuffix('__institute'))
        return qs

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        if kwargs.get('many') or getattr(self, 'swagger_fake_view', False):
            return serializer
        space = workspace(self.request)
        for key, field in serializer.fields.items():
            if key in ('updated_by', 'sent_by', 'granted_by', 'created_by', 'requested_by', 'recorded_by', 'set_by'):
                field.read_only = True
            if type(field) is serializers.DateField and not serializer.instance and not (field.required or field.read_only):
                source = serializer.Meta.model._meta.get_field(field.source)
                if source.default is timezone.now:
                    # Sans date dans l'envoi, le modèle donnerait un instant là où l'on attend un jour.
                    field.default = timezone.localdate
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
