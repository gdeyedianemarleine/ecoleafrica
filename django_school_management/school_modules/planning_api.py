"""Même périmètre et mêmes contrôles pour les écritures du planning par API."""
from django.core.exceptions import ValidationError as ModelError
from django.db import transaction
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.renderers import JSONRenderer

from django_school_management.institute.models import InstituteProfile
from .forms import TimetableForm
from .models import TeacherAssignment
from .planning import assignment_in_use, school_assignments, school_subjects, visible_slots
from .workspace import workspace


class PlanningAccess:
    renderer_classes = [JSONRenderer]

    def check_permissions(self, request):
        super().check_permissions(request)
        space = workspace(request)
        if self.queryset.model is TeacherAssignment:
            allowed = space.management and 'profs' not in space.denied
        else:
            allowed = (space.academic or space.role == 'student') and 'emploi_du_temps' not in space.denied
            if request.method not in permissions.SAFE_METHODS:
                allowed = allowed and (space.management or space.role in ('academic_officer', 'directeur_etudes'))
        if not allowed:
            raise PermissionDenied()

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        space = workspace(self.request)
        if self.queryset.model is TeacherAssignment:
            return school_assignments(space.school)
        return visible_slots(space).select_related('department', 'teacher', 'subject')

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        if 'data' in kwargs:
            space = workspace(self.request)
            serializer.fields['department'].queryset = space.departments
            serializer.fields['teacher'].queryset = space.teachers
            serializer.fields['subject'].queryset = school_subjects(space.school)
            if 'batch' in serializer.fields:
                field = serializer.fields['batch']
                field.queryset = field.queryset.filter(department__in=space.departments)
        return serializer

    def _lock(self):
        InstituteProfile.objects.select_for_update().get(pk=workspace(self.request).school.pk)

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        self._lock()
        return super().create(request, *args, **kwargs)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        self._lock()
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        self._lock()
        return super().destroy(request, *args, **kwargs)

    def perform_destroy(self, instance):
        if isinstance(instance, TeacherAssignment) and assignment_in_use(instance):
            raise ValidationError('Cette affectation comporte des cours planifiés.')
        super().perform_destroy(instance)

    def perform_create(self, serializer):
        instance = serializer.instance
        data = serializer.validated_data

        def value(key):
            return data.get(key, getattr(instance, key, None))

        if self.queryset.model is TeacherAssignment:
            keys = ('teacher', 'subject', 'department', 'batch', 'semester')
            attrs = {k: value(k) for k in keys}
            dept, batch = attrs['department'], attrs['batch']
            if not (dept or batch) or (batch and dept and dept.pk != batch.department_id):
                raise ValidationError('Choisissez une classe cohérente avec le groupe.')
            if instance and assignment_in_use(instance) and any(
                getattr(instance, k) != attrs[k] for k in keys
            ):
                raise ValidationError('Cette affectation comporte des cours planifiés.')
            if self.get_queryset().exclude(pk=getattr(instance, 'pk', None)).filter(**attrs).exists():
                raise ValidationError('Affectation déjà enregistrée.')
            try:
                serializer.save()
            except ModelError as exc:
                raise ValidationError(exc.messages) from exc
        else:
            attrs = {k: value(k) for k in TimetableForm.Meta.fields}
            for key in ('teacher', 'department', 'subject'):
                attrs[key] = getattr(attrs[key], 'pk', None)
            form = TimetableForm(attrs, instance=instance, school=workspace(self.request).school)
            if not form.is_valid():
                raise ValidationError(form.errors)
            serializer.instance = form.save()

    perform_update = perform_create
