"""Même périmètre et mêmes contrôles pour les écritures du planning par API."""
from django.core.exceptions import ValidationError as ModelError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from rest_framework import permissions, serializers, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.renderers import JSONRenderer

from django_school_management.institute.models import InstituteProfile
from .forms import TimetableForm
from .models import TeacherAssignment, TeacherUnavailability
from .planning import (
    UnavailabilityForm, assignment_in_use, can_manage_unavailability, school_assignments,
    school_subjects, teacher_blocks, visible_slots,
)
from .workspace import workspace


class PlanningWriteLock:
    """Sérialise les écritures de cours et d'indisponibilités pour une même école."""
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


class TeacherUnavailabilitySerializer(serializers.ModelSerializer):
    teacher_name = serializers.CharField(source='teacher.name', read_only=True)

    class Meta:
        model = TeacherUnavailability
        fields = ['id', 'teacher', 'teacher_name', 'day_of_week', 'start_time', 'end_time']

    def get_fields(self):
        fields = super().get_fields()
        fields['teacher'].queryset = workspace(self.context['request']).teachers
        return fields

    def validate(self, attrs):
        data = {k: attrs.get(k, getattr(self.instance, k, None)) for k in UnavailabilityForm.Meta.fields}
        data['teacher'] = getattr(data['teacher'], 'pk', None)
        form = UnavailabilityForm(data, instance=self.instance, space=workspace(self.context['request']))
        if not form.is_valid():
            raise ValidationError(form.errors)
        return attrs


class TeacherUnavailabilityViewSet(PlanningWriteLock, viewsets.ModelViewSet):
    serializer_class = TeacherUnavailabilitySerializer
    permission_classes = [permissions.IsAuthenticated]
    renderer_classes = [JSONRenderer]
    filterset_fields = ['day_of_week']

    def check_permissions(self, request):
        super().check_permissions(request)
        space = workspace(request)
        if not can_manage_unavailability(space):
            raise PermissionDenied()
        required = {'POST': 'can_create', 'PATCH': 'can_edit', 'PUT': 'can_edit', 'DELETE': 'can_delete'}
        if space.permissions and request.method in required and not getattr(space.permissions, required[request.method]):
            raise PermissionDenied()

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return TeacherUnavailability.objects.none()
        blocks = teacher_blocks(workspace(self.request))
        teacher = self.request.query_params.get('teacher')
        if teacher:
            if not teacher.isdecimal() or len(teacher) > 18:
                raise ValidationError({'teacher': 'Professeur invalide.'})
            blocks = blocks.filter(teacher_id=teacher)
        return blocks

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        if request.method not in permissions.SAFE_METHODS and workspace(request).role == 'teacher':
            if obj.created_by_id != request.user.pk:
                raise PermissionDenied()

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class PlanningAccess(PlanningWriteLock):
    renderer_classes = [JSONRenderer]

    def check_permissions(self, request):
        super().check_permissions(request)
        space = workspace(request)
        if self.queryset.model is TeacherAssignment:
            allowed = space.management and 'profs' not in space.denied
        else:
            allowed = space.can_plan
            if request.method not in permissions.SAFE_METHODS:
                allowed = allowed and (space.management or space.role in ('academic_officer', 'directeur_etudes'))
        if not allowed:
            raise PermissionDenied()
        if space.permissions and request.method not in permissions.SAFE_METHODS:
            needed = {'POST': 'can_create', 'DELETE': 'can_delete'}.get(request.method, 'can_edit')
            if not getattr(space.permissions, needed):
                raise PermissionDenied()

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        space = workspace(self.request)
        if self.queryset.model is TeacherAssignment:
            return school_assignments(space.school)
        slots = visible_slots(space).select_related('department', 'teacher', 'subject')
        if space.role == 'teacher':
            assigned = school_assignments(space.school).filter(
                Q(department_id=OuterRef('department_id'), batch=None)
                | Q(batch__department_id=OuterRef('department_id')),
                teacher_id=OuterRef('teacher_id'), subject_id=OuterRef('subject_id'),
            )
            slots = slots.filter(Exists(assigned))
        return slots

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        if 'data' in kwargs:
            space = workspace(self.request)
            serializer.fields['department'].queryset = (
                space.departments if self.queryset.model is TeacherAssignment else space.populated_departments()
            )
            serializer.fields['teacher'].queryset = space.teachers
            serializer.fields['subject'].queryset = school_subjects(space.school)
            if 'batch' in serializer.fields:
                field = serializer.fields['batch']
                field.queryset = field.queryset.filter(department__in=space.departments)
        return serializer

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
            form = TimetableForm(attrs, instance=instance, space=workspace(self.request))
            if not form.is_valid():
                raise ValidationError(form.errors)
            serializer.instance = form.save()

    perform_update = perform_create
