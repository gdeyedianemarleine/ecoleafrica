import uuid
from collections.abc import Mapping
from hashlib import sha256

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from django_filters import rest_framework as filters
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from django_school_management.academics.models import Department
from django_school_management.api.support import Conflict, IdFilter, SchoolFilterSet, body
from django_school_management.accounts.views_school_auth import revoke_school_sessions
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import (
    CLASS_INDICES,
    CashMovement,
    AnnualAcademicResult,
    AutoReminderSchedule,
    ClassCapacity,
    DecoExamCandidate,
    DeletedGradeLog,
    DespsCrossCheckRun,
    ExamCenter,
    FeeConfig,
    FeeReduction,
    GradeDeadline,
    GradeScaleRecord,
    InKindFee,
    LoginAuditLog,
    OnlinePayment,
    ProfesseurPrincipal,
    PromotionRuleConfig,
    Quartier,
    ReenrollmentAuditLog,
    ReenrollmentDerogation,
    SMSMessage,
    SchoolAccessCode,
    SchoolExpense,
    SchoolInvitation,
    SchoolModuleSettings,
    StaffAttendance,
    StudentConductAbsence,
    StudentExtendedProfile,
    LevelCoefficient,
    TeacherAssignment,
    TeacherGradeDeadline,
    TimetableSlot,
    TuitionPayment,
    UserSchoolMembership,
)
from django_school_management.school_modules.services import calculate_sms_segments
from django_school_management.school_modules.services_reinscription import (
    school_alumni,
    ReenrollmentRuleError,
    evaluate_student_reenrollment,
    execute_reenrollment,
    get_active_and_previous_sessions,
    preview_collective_reenrollment,
)
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher

from ..encaissement import cash_in, cash_out
from ..planning_api import PlanningAccess
from ..role_policy import ALIASES, STAFF_ROLES
from ..workspace import workspace
from .scope import NoChange, NoDelete, SchoolResource, action_allowed
from .serializers import (
    AnnualAcademicResultSerializer,
    AutoReminderScheduleSerializer,
    ClassCapacitySerializer,
    DecoExamCandidateSerializer,
    DeletedGradeLogSerializer,
    DespsCrossCheckRunSerializer,
    ExamCenterSerializer,
    FeeConfigSerializer,
    FeeReductionSerializer,
    GradeDeadlineSerializer,
    GradeScaleRecordSerializer,
    InKindFeeSerializer,
    LoginAuditLogSerializer,
    PromotionRuleConfigSerializer,
    ReenrollmentAuditLogSerializer,
    ReenrollmentDerogationSerializer,
    ProfesseurPrincipalSerializer,
    QuartierSerializer,
    SMSMessageSerializer,
    SchoolAccessCodeSerializer,
    SchoolExpenseSerializer,
    SchoolInvitationSerializer,
    SchoolModuleSettingsSerializer,
    StaffAttendanceSerializer,
    StudentConductAbsenceSerializer,
    StudentExtendedProfileSerializer,
    SubjectCoefficientSerializer,
    TeacherAssignmentSerializer,
    TeacherGradeDeadlineSerializer,
    TimetableSlotSerializer,
    TuitionPaymentSerializer,
    UserSchoolMembershipSerializer,
)


class SchoolModuleSettingsViewSet(NoDelete, SchoolResource, viewsets.ModelViewSet):
    module = 'parametrage'
    school_path = 'institute'
    queryset = SchoolModuleSettings.objects.all()
    serializer_class = SchoolModuleSettingsSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        serializer.save(updated_by=self.request.user)

    perform_update = perform_create


class FeeConfigViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'comptabilite'
    school_path = 'department__institute'
    queryset = FeeConfig.objects.all()
    serializer_class = FeeConfigSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['cycle', 'statut', 'department']


def money_right(request, name):
    """Droit d'une action financière, tel que la page « Versements et dépenses » l'accorde."""
    from ..views_finance import hub_rights
    if not hub_rights(workspace(request))[name]:
        raise PermissionDenied()


class OpenFinancePermission(permissions.BasePermission):
    def has_permission(self, request, view):
        space = workspace(request)
        if not action_allowed(space, request, view):
            return False
        return bool(space.school and space.finance and (
            request.method in permissions.SAFE_METHODS or space.policy.finance_mode == 'open'
        ))


def _not_future(value):
    if value > timezone.localdate():
        raise serializers.ValidationError('La date ne peut pas être dans le futur.')
    return value


class ScopedPaymentSerializer(TuitionPaymentSerializer):
    payment_date = serializers.DateField(required=False, validators=[_not_future])
    jeton = serializers.CharField(write_only=True, required=False, max_length=64, help_text=(
        'Identifiant de la saisie choisi par l’appelant : un second envoi identique renvoie le même reçu.'))

    class Meta(TuitionPaymentSerializer.Meta):
        read_only_fields = ('receipt_number', 'recorded_by', 'is_deleted', 'deleted_by', 'deleted_at')

    def get_fields(self):
        fields = super().get_fields()
        fields['student'].queryset = workspace(self.context['request']).students
        return fields


class PaymentFilter(SchoolFilterSet):
    # A numeric filter avoids exposing a dropdown of students from other schools.
    student = IdFilter(field_name='student_id')

    class Meta:
        model = TuitionPayment
        fields = ['student', 'payment_type', 'is_deleted']


class TuitionPaymentViewSet(NoChange, viewsets.ModelViewSet):
    module = 'comptabilite'
    queryset = TuitionPayment.objects.select_related('student__admission_student').all()
    serializer_class = ScopedPaymentSerializer
    permission_classes = [permissions.IsAuthenticated, OpenFinancePermission]
    filterset_class = PaymentFilter

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        return super().get_queryset().filter(student__in=workspace(self.request).students)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        token = data.pop('jeton', '') or uuid.uuid4().hex
        # Même numérotation que le formulaire de la comptabilité : l'école attribue le reçu, pas l'appelant.
        digest = sha256(repr((workspace(request).school.pk, request.user.pk, token, sorted(
            (key, getattr(value, 'pk', str(value))) for key, value in data.items()))).encode()).hexdigest()
        payment, created = self._record(
            f'REC-{timezone.localdate():%Y%m%d}-{digest[:12].upper()}',
            {'payment_date': timezone.localdate(), **data, 'recorded_by': request.user})
        return Response(self.get_serializer(payment).data,
                        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @transaction.atomic
    def _record(self, number, data):
        from ..views_finance import _check_direct, _lock_school

        space = workspace(self.request)
        _lock_school(space)
        payment = TuitionPayment.objects.filter(receipt_number=number).first()
        if payment:
            return payment, False
        try:
            _check_direct(space, data['student'], data.get('payment_type', 'scolarite'), data['amount'], data.get('ac_session'))
        except DjangoValidationError as error:
            raise serializers.ValidationError({'detail': error.messages[0]})
        payment = TuitionPayment.objects.create(receipt_number=number, **data)
        cash_in(payment, space.school, self.request.user)
        return payment, True

    @transaction.atomic
    def perform_destroy(self, payment):
        money_right(self.request, 'retirer')
        # Un versement n'est jamais effacé : il est archivé et ses reçus sont annulés.
        from django_school_management.financial_documents.services import cancel_receipts

        payment = TuitionPayment.objects.select_for_update().get(pk=payment.pk)
        if payment.is_deleted:
            return
        payment.is_deleted, payment.deleted_by, payment.deleted_at = True, self.request.user, timezone.now()
        payment.save(update_fields=['is_deleted', 'deleted_by', 'deleted_at'])
        cancel_receipts(payment, workspace(self.request).school, self.request)
        cash_out(payment, workspace(self.request).school, self.request.user)

    @action(detail=True, methods=['post'])
    def soft_delete(self, request, pk=None):
        payment = self.get_object()
        self.perform_destroy(payment)
        return Response({'status': 'deleted', 'receipt_number': payment.receipt_number})


class FeeReductionViewSet(NoChange, SchoolResource, viewsets.ModelViewSet):
    module = 'comptabilite'
    school_path = 'student__admission_student__choosen_department__institute'
    queryset = FeeReduction.objects.select_related('student__admission_student').all()
    serializer_class = FeeReductionSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['student', 'reduction_type', 'is_active']

    @transaction.atomic
    def perform_create(self, serializer):
        from ..fee_rules import previously_billed
        from ..views_finance import _lock_school, legacy_balances

        money_right(self.request, 'reduire')
        space, data = workspace(self.request), serializer.validated_data
        _lock_school(space)
        student, kind = data['student'], data.get('reduction_type', 'scolarite')
        billed = previously_billed(space.invoices.filter(student=student), student.ac_session_id).exists()
        row = None if billed else next(legacy_balances(space, space.students.filter(pk=student.pk)), None)
        if row and row['tarif'].get(kind) and data['amount'] > row['detail'][kind]:
            raise serializers.ValidationError({'amount': (
                f"Le reste dû pour ce poste est de {row['detail'][kind]:.0f} FCFA. La réduction ne peut pas le dépasser.")})
        serializer.save(granted_by=self.request.user)

    def perform_destroy(self, reduction):
        money_right(self.request, 'reduire')
        # Conserver la trace, avec l'auteur de la première annulation.
        FeeReduction.objects.filter(pk=reduction.pk, is_active=True).update(
            is_active=False, cancelled_by=self.request.user, cancelled_at=timezone.now())

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        reduction = self.get_object()
        self.perform_destroy(reduction)
        return Response({'status': 'cancelled', 'id': reduction.pk})


class ScopedExpenseSerializer(SchoolExpenseSerializer):
    expense_date = serializers.DateField(required=False, validators=[_not_future])

    class Meta(SchoolExpenseSerializer.Meta):
        read_only_fields = ('recorded_by',)

    def get_fields(self):
        fields = super().get_fields()
        school = workspace(self.context['request']).school
        fields['institute'].queryset = InstituteProfile.objects.filter(pk=school.pk) if school else InstituteProfile.objects.none()
        fields['institute'].allow_null = False
        return fields

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Montant positif obligatoire.')
        return value

    def validate_category(self, value):
        if value == 'salaire':
            raise serializers.ValidationError('Un salaire se règle depuis la paie, après validation du bulletin.')
        return value


class SchoolExpenseViewSet(NoDelete, viewsets.ModelViewSet):
    """Dépenses de l'école. Sans habilitation à la paie, les salaires sont réunis par mois, sans identifiant."""
    module = 'comptabilite'

    def get_object(self):
        expense = super().get_object()
        if self.request.method not in permissions.SAFE_METHODS:
            money_right(self.request, 'annuler')
            if expense.category == 'salaire' or any(
                    hasattr(expense, name) for name in ('payslip', 'payroll_entry', 'salary_payment')):
                raise PermissionDenied('Cette dépense est liée à un bulletin de paie.')
            if (expense.amount <= 0 or CashMovement.objects.filter(related_expense=expense).exists()
                    or OnlinePayment.objects.filter(fee_expense=expense).exists()):
                raise PermissionDenied('Cette dépense a une contrepartie : annulez-la depuis « Versements et dépenses ».')
        return expense

    def list(self, request, *args, **kwargs):
        from ..views_finance import visible_expenses

        rows = self.paginate_queryset(visible_expenses(workspace(request), self._school_rows(True)))
        return self.get_paginated_response(self.get_serializer(rows, many=True).data)

    def _school_rows(self, filtered=False):
        school = workspace(self.request).school
        rows = SchoolExpense.objects.filter(Q(institute=school) | Q(institute=None, recorded_by__institute=school))
        return self.filter_queryset(rows) if filtered else rows

    queryset = SchoolExpense.objects.all()
    serializer_class = ScopedExpenseSerializer
    permission_classes = [permissions.IsAuthenticated, OpenFinancePermission]
    filterset_fields = ['category']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        rows = self._school_rows()
        return rows if workspace(self.request).payroll else rows.exclude(category='salaire')

    def perform_create(self, serializer):
        serializer.save(institute=workspace(self.request).school, recorded_by=self.request.user,
                        expense_date=serializer.validated_data.get('expense_date', timezone.localdate()))

    def perform_update(self, serializer):
        serializer.save(institute=workspace(self.request).school)


class InKindFeeViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'comptabilite'
    school_path = 'student__admission_student__choosen_department__institute'
    queryset = InKindFee.objects.select_related('student__admission_student').all()
    serializer_class = InKindFeeSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_object(self):
        # Corriger un apport déjà enregistré revient à la comptabilité et à la direction.
        if self.request.method not in permissions.SAFE_METHODS:
            money_right(self.request, 'reduire')
        return super().get_object()


class GradeDeadlineViewSet(SchoolResource, viewsets.ModelViewSet):
    """Calendrier de l'école, complété par le calendrier commun que personne ne modifie depuis une école."""
    module = 'trimestres'
    school_path = 'institute'
    queryset = GradeDeadline.objects.all()
    serializer_class = GradeDeadlineSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        return GradeDeadline.objects.filter(Q(institute=workspace(self.request).school) | Q(institute=None))

    def check_object_permissions(self, request, obj):
        from ..views_academic import _shared_calendar_editable

        super().check_object_permissions(request, obj)
        if (request.method not in permissions.SAFE_METHODS and not obj.institute_id
                and not _shared_calendar_editable(workspace(request))):
            raise PermissionDenied('Calendrier commun en lecture seule : créez l’échéance de votre école.')

    def perform_create(self, serializer):
        school = workspace(self.request).school
        if GradeDeadline.objects.filter(institute=school, trimestre=serializer.validated_data['trimestre']).exists():
            raise serializers.ValidationError({'trimestre': 'Votre école a déjà cette échéance : modifiez-la.'})
        serializer.save(institute=school)


class SubjectCoefficientViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'coefficients'

    def get_queryset(self):
        from ..planning import school_subjects
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        return super().get_queryset().filter(subject__in=school_subjects(workspace(self.request).school))

    school_path = 'institute'
    queryset = LevelCoefficient.objects.select_related('subject')
    serializer_class = SubjectCoefficientSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['level', 'subject']

    def perform_create(self, serializer):
        serializer.save(institute=workspace(self.request).school)


class StudentConductAbsenceViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'notes'
    school_path = 'student__admission_student__choosen_department__institute'
    queryset = StudentConductAbsence.objects.select_related('student__admission_student').all()
    serializer_class = StudentConductAbsenceSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['student', 'trimestre']

    def _record(self, serializer):
        from ..attendance import record_month

        space, row, values = workspace(self.request), serializer.instance, serializer.validated_data
        fixed = ('student', 'trimestre', 'month_label')
        entry = {'action': 'single'}
        for field in (*fixed, 'absence_hours', 'conduct_score', 'appreciation'):
            value = getattr(row, field) if row and (field in fixed or field not in values) else values.get(field)
            entry[field] = str(getattr(value, 'pk', value)) if value is not None else ''
        entry['trimestre'] = entry['trimestre'] or '1'
        entry['absence_hours'] = entry['absence_hours'] or '0'
        # Même contrôle que la saisie mensuelle : trimestre ouvert, mois passé, bornes et périmètre.
        record_month(entry, space.current_students, self.request.user, self._closed(space))
        serializer.instance = StudentConductAbsence.objects.filter(
            student_id=entry['student'], trimestre=entry['trimestre'], month_label=entry['month_label']).first()

    perform_create = perform_update = _record

    def _closed(self, space):
        return {term for term, row in GradeDeadline.calendar(space.school).items() if row.is_locked}

    def perform_destroy(self, instance):
        if instance.trimestre in self._closed(workspace(self.request)):
            raise serializers.ValidationError('La saisie de ce trimestre est verrouillée par la direction.')
        instance.delete()


class DeletedGradeLogViewSet(SchoolResource, viewsets.ReadOnlyModelViewSet):
    module = 'notes'
    queryset = DeletedGradeLog.objects.all()
    serializer_class = DeletedGradeLogSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        # L'école de la note, inscrite dans le motif, et non celle du compte qui l'a supprimée.
        rows = super().get_queryset()
        if getattr(self, 'swagger_fake_view', False):
            return rows
        return rows.filter(reason__startswith=f'[École {workspace(self.request).school.pk}] ')


class TeacherAssignmentViewSet(PlanningAccess, viewsets.ModelViewSet):
    module = 'profs'
    queryset = TeacherAssignment.objects.select_related('teacher', 'subject', 'department', 'semester').all()
    serializer_class = TeacherAssignmentSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['teacher', 'subject', 'department', 'cycle']


class StaffTimePermission(permissions.BasePermission):
    def has_permission(self, request, view):
        space = workspace(request)
        return space.staff_time and action_allowed(space, request, view)


def attendance_users(request):
    # Legacy attendance has no institute column. Only the user's home school owns it.
    return get_user_model().objects.filter(
        institute=workspace(request).school, is_active=True, is_superuser=False, approval_status='a'
    ).exclude(requested_role__in=('student', 'parent'))


class ScopedAttendanceSerializer(StaffAttendanceSerializer):
    def get_fields(self):
        fields = super().get_fields()
        fields['user'].queryset = attendance_users(self.context['request'])
        return fields


class AttendanceFilter(SchoolFilterSet):
    user = IdFilter(field_name='user_id')

    class Meta:
        model = StaffAttendance
        fields = ['user', 'date']


class StaffAttendanceViewSet(viewsets.ModelViewSet):
    module = 'staff_time'
    queryset = StaffAttendance.objects.select_related('user').all()
    serializer_class = ScopedAttendanceSerializer
    permission_classes = [permissions.IsAuthenticated, StaffTimePermission]
    filterset_class = AttendanceFilter

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        return super().get_queryset().filter(user__in=attendance_users(self.request))

    def perform_create(self, serializer):
        serializer.save(date=serializer.validated_data.get('date', timezone.localdate()))


def _day(request, name):
    value = request.query_params.get(name)
    try:
        return serializers.DateField().run_validation(value) if value else None
    except serializers.ValidationError as exc:
        raise serializers.ValidationError({name: exc.detail})


class SMSMessageViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'sms'
    school_path = 'institute'
    queryset = SMSMessage.objects.all()
    serializer_class = SMSMessageSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['direction', 'category', 'status']

    def perform_create(self, serializer):
        info = calculate_sms_segments(serializer.validated_data.get('body', ''))
        serializer.save(institute=workspace(self.request).school, sent_by=self.request.user,
                        status='pending', direction='outbound', sms_count=max(1, info['segments']))

    def perform_update(self, serializer):
        if serializer.instance.status != 'pending':
            raise PermissionDenied()
        text = serializer.validated_data.get('body', serializer.instance.body)
        serializer.save(sms_count=max(1, calculate_sms_segments(text)['segments']))

    def perform_destroy(self, instance):
        if instance.direction != 'outbound' or instance.status != 'pending' or instance.queued_at:
            raise Conflict('Seul un message préparé et non envoyé peut être supprimé.')
        instance.delete()

    @action(detail=False, methods=['post'])
    def calculate_size(self, request):
        return Response(calculate_sms_segments(str(body(request).get('text') or '')))

    @action(detail=False, methods=['get'])
    def stats(self, request):
        qs = self.get_queryset().filter(direction='outbound', status='sent')
        start, end = _day(request, 'start'), _day(request, 'end')
        if start:
            qs = qs.filter(created__date__gte=start)
        if end:
            qs = qs.filter(created__date__lte=end)
        total_messages = qs.count()
        total_segments = qs.aggregate(total=Sum('sms_count'))['total'] or 0
        return Response({
            'total_messages': total_messages,
            'total_segments': total_segments,
        })


class AutoReminderScheduleViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'parametrage'
    school_path = 'institute'
    queryset = AutoReminderSchedule.objects.all()
    serializer_class = AutoReminderScheduleSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _save(self, serializer, **owner):
        row, data, today = serializer.instance, serializer.validated_data, timezone.localdate()
        day = data.get('day_of_month', row.day_of_month if row else 25)
        started = not row or 'day_of_month' in data or (data.get('is_active') and not row.is_active)
        # Un jour déjà passé reporte la relance au mois suivant, au lieu d'un envoi immédiat.
        if started and day <= today.day:
            owner['last_run_on'] = today
        serializer.save(**owner)

    def perform_create(self, serializer):
        self._save(serializer, created_by=self.request.user, institute=workspace(self.request).school)

    perform_update = _save


class ClassCapacityViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'inscription'
    school_path = 'department__institute'
    queryset = ClassCapacity.objects.select_related('department', 'ac_session').all()
    serializer_class = ClassCapacitySerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        # Un seul plafond par classe et par année, comme dans la page des effectifs.
        data = dict(serializer.validated_data)
        serializer.instance, _ = ClassCapacity.objects.update_or_create(
            department=data.pop('department'), ac_session=data.pop('ac_session', None), defaults=data)

    def perform_update(self, serializer):
        row, data = serializer.instance, serializer.validated_data
        keys = {key: data.get(key, getattr(row, key)) for key in ('department', 'ac_session')}
        if ClassCapacity.objects.filter(**keys).exclude(pk=row.pk).exists():
            raise serializers.ValidationError('Cette classe a déjà un plafond pour cette année.')
        serializer.save()


class LoginAuditLogViewSet(SchoolResource, viewsets.ReadOnlyModelViewSet):
    required_modules = ('historique_connexions',)
    module = 'droits'
    school_path = 'user__institute'
    queryset = LoginAuditLog.objects.select_related('user').all()
    serializer_class = LoginAuditLogSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        from ..visits import logins
        return logins(workspace(self.request).school)


class TeacherGradeDeadlineViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'dates_profs'
    required_modules = ('profs',)
    school_path = 'teacher__institute'
    queryset = TeacherGradeDeadline.objects.select_related('teacher').all()
    serializer_class = TeacherGradeDeadlineSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        serializer.save(set_by=self.request.user)

    perform_update = perform_create


class QuartierViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'parametrage'
    school_path = ''
    queryset = Quartier.objects.all()
    serializer_class = QuartierSerializer
    permission_classes = [permissions.IsAuthenticated]


class StudentExtendedProfileViewSet(SchoolResource, viewsets.ModelViewSet):
    """La fiche naît à l'inscription de l'élève. L'API complète seulement l'état civil et les contacts."""
    http_method_names = ['get', 'put', 'patch', 'head', 'options']
    module = 'inscription'
    school_path = 'student__admission_student__choosen_department__institute'
    queryset = StudentExtendedProfile.objects.select_related('student__admission_student').all()
    serializer_class = StudentExtendedProfileSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['statut_affecte', 'lv2', 'nationalite', 'est_redoublant', 'regime_bourse']


class TimetableSlotViewSet(PlanningAccess, viewsets.ModelViewSet):
    module = 'emploi_du_temps'
    queryset = TimetableSlot.objects.select_related('department', 'subject', 'teacher').all()
    serializer_class = TimetableSlotSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['day_of_week', 'department', 'subject', 'teacher']


class SchoolManagementPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        space = workspace(request)
        return space.management and view.module not in space.denied and action_allowed(space, request, view)


class SchoolManagementViewSet(viewsets.ModelViewSet):
    permission_classes = [permissions.IsAuthenticated, SchoolManagementPermission]
    renderer_classes = [JSONRenderer]
    module = 'droits'

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        return self.queryset.filter(institute=workspace(self.request).school)

    def get_serializer(self, *args, **kwargs):
        if 'data' in kwargs and isinstance(kwargs['data'], Mapping):
            school = workspace(self.request).school
            data = kwargs['data'].copy()
            if 'institute' in data and str(data['institute']) != str(school.pk):
                raise serializers.ValidationError({'institute': 'Établissement incorrect.'})
            data['institute'] = school.pk
            kwargs['data'] = data
        return super().get_serializer(*args, **kwargs)


class SchoolAccessCodeViewSet(SchoolManagementViewSet):
    queryset = SchoolAccessCode.objects.select_related('institute').order_by('pk')
    serializer_class = SchoolAccessCodeSerializer
    module = 'parametrage'
    http_method_names = ['get', 'post', 'head', 'options']
    filterset_fields = ['status']

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        school = InstituteProfile.objects.select_for_update().get(pk=workspace(request).school.pk)
        if str(body(request).get('institute', school.pk)) != str(school.pk):
            raise serializers.ValidationError({'institute': 'Établissement incorrect.'})
        if SchoolAccessCode.objects.filter(institute=school).exists():
            raise serializers.ValidationError('Un code existe déjà pour cet établissement.')
        code = SchoolAccessCode(institute=school, created_by=request.user)
        self._issue_code(code)
        return Response(self.get_serializer(code).data, status=status.HTTP_201_CREATED)

    def _issue_code(self, code):
        for _ in range(20):
            candidate = SchoolAccessCode.generate_unique_code()
            if not InstituteProfile.objects.filter(school_code__iexact=candidate).exists():
                break
        else:
            raise serializers.ValidationError('Impossible de générer un code unique.')
        code.access_code = candidate
        code.save()
        code.institute.school_code = candidate
        code.institute._allow_school_code_change = True
        code.institute.save(update_fields=['school_code'])

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def regenerate(self, request, pk=None):
        code = self.get_object()
        code = self.get_queryset().select_for_update().get(pk=code.pk)
        if not code.is_usable:
            raise PermissionDenied("Impossible de réactiver un code indisponible par régénération.")
        self._issue_code(code)
        return Response(self.get_serializer(code).data)

    def _change_status(self, new_status):
        # La direction locale ne peut pas annuler une suspension décidée par la plateforme.
        if not self.request.user.is_superuser:
            raise PermissionDenied()
        code = self.get_object()
        if code.status == SchoolAccessCode.STATUS_REVOKED:
            raise serializers.ValidationError('Un code révoqué ne peut pas être réactivé.')
        code.status = new_status
        code.save(update_fields=['status'])
        if new_status != SchoolAccessCode.STATUS_ACTIVE:
            revoke_school_sessions(code.institute)
        return Response(self.get_serializer(code).data)

    @action(detail=True, methods=['post'])
    def suspend(self, request, pk=None):
        return self._change_status(SchoolAccessCode.STATUS_SUSPENDED)

    @action(detail=True, methods=['post'])
    def reactivate(self, request, pk=None):
        return self._change_status(SchoolAccessCode.STATUS_ACTIVE)

    @action(detail=True, methods=['post'])
    def revoke(self, request, pk=None):
        return self._change_status(SchoolAccessCode.STATUS_REVOKED)


# Jamais un rôle de direction. Les anciens codes restent acceptés pour les comptes déjà créés.
DELEGABLE_ROLES = (*STAFF_ROLES, *ALIASES, 'student', 'parent')
MANAGEMENT_ROLES = ('admin', 'director', 'directeur_general', 'fondateur')


class LocalMembershipSerializer(UserSchoolMembershipSerializer):
    role = serializers.ChoiceField(choices=DELEGABLE_ROLES, required=False)

    def get_fields(self):
        fields = super().get_fields()
        request = self.context['request']
        school = workspace(request).school
        users = get_user_model().objects.filter(institute=school, is_superuser=False)
        fields['user'].queryset = users.exclude(pk=request.user.pk).exclude(requested_role__in=MANAGEMENT_ROLES)
        return fields

    def validate_user(self, user):
        if self.instance and user.pk != self.instance.user_id:
            raise serializers.ValidationError("Le membre ne peut pas être remplacé.")
        return user


class UserSchoolMembershipViewSet(SchoolManagementViewSet):
    queryset = UserSchoolMembership.objects.select_related('user', 'institute').order_by('pk')
    serializer_class = LocalMembershipSerializer
    filterset_fields = ['role', 'is_active']

    def get_queryset(self):
        return super().get_queryset().filter(
            user__is_superuser=False, role__in=DELEGABLE_ROLES,
        ).exclude(user__requested_role__in=MANAGEMENT_ROLES)

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        if request.method not in permissions.SAFE_METHODS and obj.user_id == request.user.pk:
            raise PermissionDenied()

    def perform_destroy(self, instance):
        # L'absence d'appartenance rétablirait le rôle du compte dans son école d'origine.
        instance.is_active = False
        instance.save(update_fields=['is_active'])


class LocalInvitationSerializer(SchoolInvitationSerializer):
    role = serializers.ChoiceField(choices=DELEGABLE_ROLES, required=False)
    expires_at = serializers.DateTimeField(required=False)

    def get_fields(self):
        fields = super().get_fields()
        request = self.context['request']
        fields['student'].queryset = workspace(request).students
        if self.context['view'].action != 'create':
            fields.pop('token', None)
        return fields

    def validate_email(self, email):
        if self.instance and self.instance.email.casefold() != email.casefold():
            raise serializers.ValidationError("L’adresse de l’invitation ne peut pas être remplacée.")
        if get_user_model().objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError("Cette adresse ne peut pas être invitée.")
        return email.lower()


class SchoolInvitationViewSet(SchoolManagementViewSet):
    queryset = SchoolInvitation.objects.select_related('institute', 'student').filter(role__in=DELEGABLE_ROLES)
    serializer_class = LocalInvitationSerializer
    filterset_fields = ['role', 'email']

    def get_queryset(self):
        qs = super().get_queryset()
        if getattr(self, 'swagger_fake_view', False):
            return qs
        return qs.filter(Q(student=None) | Q(student__in=workspace(self.request).students))

    def perform_create(self, serializer):
        serializer.save(invited_by=self.request.user)

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        if request.method not in permissions.SAFE_METHODS and obj.accepted_at:
            raise PermissionDenied("Cette invitation a déjà été acceptée.")

    def perform_update(self, serializer):
        if not serializer.instance.is_valid:
            raise serializers.ValidationError("Cette invitation a expiré.")
        serializer.save()


class StudentStatisticsAPIView(APIView):
    """API JSON des statistiques d'effectifs élèves."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not workspace(request).statistics:
            raise PermissionDenied()
        students = workspace(request).current_students.select_related(None).order_by()
        total = students.count()
        by_department = list(
            students.values('admission_student__choosen_department__name')
            .annotate(count=Count('id'))
            .order_by('admission_student__choosen_department__name')
        )
        by_gender = list(
            students.values('admission_student__gender')
            .annotate(count=Count('id'))
        )
        with_photo = students.exclude(admission_student__photo='').exclude(
            admission_student__photo__isnull=True
        ).count()
        return Response({
            'total_students': total,
            'with_photo': with_photo,
            'without_photo': max(0, total - with_photo),
            'by_department': by_department,
            'by_gender': by_gender,
            'class_indices': CLASS_INDICES,
        }, status=status.HTTP_200_OK)


class GradeScaleRecordViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'notes'
    school_path = 'result__student__admission_student__choosen_department__institute'
    queryset = GradeScaleRecord.objects.select_related('result').all()
    serializer_class = GradeScaleRecordSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['scale']

    def _check_result(self, result):
        from ..evaluations import has_evaluations
        from django_school_management.result.models import Result
        Result.objects.select_for_update().get(pk=result.pk)
        if has_evaluations(result.pk):
            raise serializers.ValidationError('Cette moyenne est calculée depuis les évaluations datées.')
        from ..views_academic import _check_deadline
        if result.ac_session_id != result.student.ac_session_id or not _check_deadline(
                workspace(self.request), result.semester):
            raise serializers.ValidationError('La saisie de cette période est fermée.')

    @transaction.atomic
    def perform_create(self, serializer):
        if serializer.instance:
            self._check_result(serializer.instance.result)
        data, row = serializer.validated_data, serializer.instance
        result = data.get('result') or row.result
        if row and row.result_id != result.pk:
            raise serializers.ValidationError({'result': 'La moyenne d’une note est fixe.'})
        if not row:
            self._check_result(result)
        from ..views_academic import _parse_and_save_scaled_grade
        try:
            # Même service que la saisie des notes : barème contrôlé et moyenne du bulletin mise à jour.
            _, serializer.instance = _parse_and_save_scaled_grade(
                result.student_id, result.semester_id, result.subject_id,
                data.get('raw_score', row.raw_score if row else None),
                data.get('scale', row.scale if row else 20), user=self.request.user)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    perform_update = perform_create

    @transaction.atomic
    def perform_destroy(self, instance):
        # Comme « Supprimer la moyenne » : la note disparaît du bulletin et reste dans l'historique.
        self._check_result(instance.result)
        result = instance.result
        DeletedGradeLog.objects.create(
            student_name=result.student.admission_student.name, subject_name=result.subject.name,
            semester_label=str(result.semester),
            previous_marks=f'{instance.raw_score}/{instance.scale} ({instance.normalized_20}/20)',
            reason=f'[École {workspace(self.request).school.pk}] Suppression par API', deleted_by=self.request.user)
        result.delete()


class ProfesseurPrincipalViewSet(SchoolResource, viewsets.ModelViewSet):
    module = 'profs'
    school_path = 'department__institute'
    queryset = ProfesseurPrincipal.objects.select_related('department', 'teacher', 'ac_session').all()
    serializer_class = ProfesseurPrincipalSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['department', 'classe_indice', 'teacher', 'ac_session']


class ExamResource(SchoolResource):
    module = 'fiches_examens'
    school_path = 'institute'
    renderer_classes = [JSONRenderer]

    def get_serializer(self, *args, **kwargs):
        if isinstance(kwargs.get('data'), Mapping):
            school = workspace(self.request).school
            data = kwargs['data'].copy()
            if str(data.get('institute', school.pk)) != str(school.pk):
                raise serializers.ValidationError({'institute': 'Établissement incorrect.'})
            data['institute'] = school.pk
            kwargs['data'] = data
        return super().get_serializer(*args, **kwargs)


class ExamCenterViewSet(ExamResource, viewsets.ModelViewSet):
    queryset = ExamCenter.objects.all()
    serializer_class = ExamCenterSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['exam_type']


class ExamCandidateFilter(SchoolFilterSet):
    center = IdFilter(field_name='center_id')

    class Meta:
        model = DecoExamCandidate
        fields = ['exam_type', 'serie_exam', 'center', 'matricule']


class DecoExamCandidateViewSet(ExamResource, viewsets.ModelViewSet):
    queryset = DecoExamCandidate.objects.select_related('center', 'student').all()
    serializer_class = DecoExamCandidateSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_class = ExamCandidateFilter

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        school = workspace(self.request).school
        return super().get_queryset().filter(
            Q(center=None) | Q(center__institute=school),
            Q(student=None) | Q(student__admission_student__choosen_department__institute=school),
        )

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        if not kwargs.get('many'):
            serializer.fields['center'].queryset = ExamCenter.objects.filter(institute=workspace(self.request).school)
        return serializer

    def perform_create(self, serializer):
        row, data = serializer.instance, serializer.validated_data
        exam, number = (data.get(key, getattr(row, key, '')) for key in ('exam_type', 'matricule'))
        same = self.get_queryset().filter(exam_type=exam or 'BEPC', matricule__iexact=number)
        if same.exclude(pk=getattr(row, 'pk', None)).exists():
            raise serializers.ValidationError({'matricule': 'Ce candidat est déjà inscrit à cet examen.'})
        serializer.save()

    perform_update = perform_create


class DespsCrossCheckRunViewSet(SchoolResource, viewsets.ReadOnlyModelViewSet):
    module = 'controle_desps'
    school_path = 'institute'
    queryset = DespsCrossCheckRun.objects.all()
    serializer_class = DespsCrossCheckRunSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['check_type', 'source_label']


class MultiCriteriaSearchAPIView(APIView):
    """API REST de recherche multicritères Élèves & Personnels (/api/v1/modules/search/)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        target = request.query_params.get('target') or 'all'
        if not workspace(request).leads('recherche'):
            raise PermissionDenied()
        data = {'class_indices': CLASS_INDICES, 'students': [], 'teachers': []}

        if target in ('all', 'eleves'):
            st_qs = workspace(request).students.select_related(
                'admission_student__choosen_department', 'extended_profile'
            )
            if q:
                st_qs = st_qs.filter(
                    Q(admission_student__name__icontains=q)
                    | Q(registration_number__icontains=q)
                    | Q(temporary_id__icontains=q)
                    | Q(guardian_mobile__icontains=q)
                )
            for st in st_qs[:50]:
                ext = getattr(st, 'extended_profile', None)
                data['students'].append({
                    'id': st.pk,
                    'matricule': st.registration_number,
                    'idee': st.temporary_id,
                    'name': st.admission_student.name,
                    'department': st.admission_student.choosen_department.name if st.admission_student.choosen_department else '',
                    'classe_indice': ext.classe_indice if ext else '',
                    'statut': ext.statut_affecte if ext else '',
                })

        if target in ('all', 'personnels'):
            t_qs = workspace(request).teachers.select_related('designation')
            if q:
                t_qs = t_qs.filter(Q(name__icontains=q) | Q(mobile__icontains=q) | Q(email__icontains=q))
            for t in t_qs[:50]:
                data['teachers'].append({
                    'id': t.pk,
                    'name': t.name,
                    'designation': str(t.designation) if t.designation else '',
                    'mobile': getattr(t, 'mobile', ''),
                })

        return Response(data, status=status.HTTP_200_OK)


def _api_resolve_institute(request):
    """Les réinscriptions sont réservées à l'équipe habilitée de l'école active."""
    space = workspace(request)
    if not space.enrollment or (request.method == 'POST' and not space.allows('inscription', 'create')):
        raise PermissionDenied()
    return space.school


class PromotionRuleConfigViewSet(NoDelete, SchoolResource, viewsets.ModelViewSet):
    module = 'inscription'
    school_path = 'institute'
    queryset = PromotionRuleConfig.objects.select_related('institute').all()
    serializer_class = PromotionRuleConfigSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['institute']

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        from ..views_reinscription import _can_manage_promotion_rules
        if request.method not in permissions.SAFE_METHODS and not _can_manage_promotion_rules(workspace(request)):
            raise PermissionDenied()

    def perform_create(self, serializer):
        serializer.save(updated_by=self.request.user)

    perform_update = perform_create


class EnrollmentResource(SchoolResource):
    module = 'inscription'
    school_path = 'institute'

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        return super().get_queryset().filter(student__in=school_alumni(workspace(self.request).school))


class AnnualAcademicResultViewSet(EnrollmentResource, viewsets.ReadOnlyModelViewSet):
    """Moyennes annuelles et décisions du conseil. Le calcul et la correction versionnée se font dans
    « Règles et résultats de réinscription », jamais par une valeur transmise à l'API."""
    required_modules = ('notes',)
    queryset = AnnualAcademicResult.objects.select_related('institute', 'student__admission_student', 'academic_session').all()
    serializer_class = AnnualAcademicResultSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['institute', 'academic_session', 'level_code', 'validation_status', 'council_decision']


class ReenrollmentDerogationViewSet(EnrollmentResource, viewsets.ModelViewSet):
    queryset = ReenrollmentDerogation.objects.select_related('institute', 'student__admission_student').all()
    serializer_class = ReenrollmentDerogationSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['institute', 'status', 'student']

    def perform_create(self, serializer):
        institute, student = workspace(self.request).school, serializer.validated_data['student']
        if not PromotionRuleConfig.for_institute(institute).allow_derogations:
            raise serializers.ValidationError('Les demandes de dérogation sont désactivées dans votre école.')
        active, previous = get_active_and_previous_sessions(institute)
        if not active or not previous:
            raise serializers.ValidationError('L’année scolaire précédente n’est pas configurée.')
        ev = evaluate_student_reenrollment(
            student=student, institute=institute, target_session=active, previous_session=previous)
        serializer.save(
            requested_by=self.request.user, institute=institute, from_session=previous, to_session=active,
            annual_result=ev.annual_result, from_level=ev.previous_level or '')

    def _open(self, row):
        # Une décision prise ne se réécrit pas : le niveau accordé doit rester celui qui a été approuvé.
        if row.status != ReenrollmentDerogation.STATUS_PENDING:
            raise serializers.ValidationError('Cette dérogation a déjà fait l’objet d’une décision.')

    def perform_update(self, serializer):
        self._open(serializer.instance)
        if serializer.validated_data.get('student', serializer.instance.student) != serializer.instance.student:
            raise serializers.ValidationError({'student': 'L’élève d’une dérogation est fixe.'})
        # Qui modifie la demande en devient l'auteur et ne peut donc plus l'approuver.
        serializer.save(requested_by=self.request.user)

    def perform_destroy(self, instance):
        self._open(instance)
        instance.delete()


class ReenrollmentAuditLogViewSet(EnrollmentResource, viewsets.ReadOnlyModelViewSet):
    queryset = ReenrollmentAuditLog.objects.select_related('institute', 'student__admission_student', 'performed_by').all()
    serializer_class = ReenrollmentAuditLogSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['institute', 'outcome', 'student', 'is_collective']


def _number(value):
    """Identifiant reçu en JSON : toute valeur illisible désigne un élément introuvable."""
    text = str(value or '')
    return int(text) if text.isdecimal() and len(text) < 19 else 0


class ReenrollmentEvaluateAPIView(APIView):
    """Évalue automatiquement l'éligibilité et le niveau autorisé d'un ancien élève."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, student_id):
        institute = _api_resolve_institute(request)
        student = school_alumni(institute).select_related('admission_student').filter(pk=student_id).first()
        if not student:
            return Response({'detail': 'Élève introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        ev = evaluate_student_reenrollment(student=student, institute=institute)
        return Response(ev.to_dict(), status=status.HTTP_200_OK)


def _requested_class(institute, data):
    """Niveau et indice choisis librement ; la classe est ouverte si elle n'existe pas encore."""
    if not data.get('niveau_label'):
        return None
    from ..classes_ecole import ChoixClasse
    from ..school_setup import school_session
    try:
        return ChoixClasse(institute, school_session(institute)).lire(
            str(data['niveau_label']), str(data.get('classe_indice') or ''))
    except DjangoValidationError as error:
        raise serializers.ValidationError({'niveau_label': error.messages})


class ReenrollmentExecuteAPIView(APIView):
    """
    Exécute la réinscription individuelle côté serveur en recalculant systématiquement
    la MGA et le niveau autorisé (ignore toute MGA ou statut transmis par le client).
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        institute = _api_resolve_institute(request)
        data = body(request)
        student_id = _number(data.get('student_id'))
        target_dept_id = _number(data.get('target_department_id'))
        classe_indice = str(data.get('classe_indice') or '').strip()

        student = school_alumni(institute).select_related('admission_student').filter(pk=student_id).first()
        if not student:
            return Response({'code': 'STUDENT_NOT_FOUND', 'detail': 'Élève introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        target_dept = Department.objects.filter(institute=institute, pk=target_dept_id).first() if target_dept_id else None

        try:
            new_enr, audit, ev = execute_reenrollment(
                student=student,
                institute=institute,
                target_department=target_dept,
                user=request.user,
                classe_indice=classe_indice,
                is_collective=False,
                classe=_requested_class(institute, request.data) if not target_dept else None,
            )
            return Response({
                'status': 'approved',
                'enrollment_id': new_enr.pk,
                'audit_id': audit.pk,
                'evaluation': ev.to_dict(),
            }, status=status.HTTP_201_CREATED)
        except ReenrollmentRuleError as exc:
            return Response({
                'status': 'refused',
                'code': exc.code,
                'detail': exc.message,
                'audit_id': exc.audit_log.pk if exc.audit_log else None,
            }, status=status.HTTP_400_BAD_REQUEST)


class CollectiveReenrollmentPreviewAPIView(APIView):
    """Prévisualisation de réinscription collective (admis, redoublants, bloqués, déjà réinscrits)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        institute = _api_resolve_institute(request)
        dept_id = request.query_params.get('previous_department_id')
        if dept_id:
            dept_id = _number(dept_id)
            if not Department.objects.filter(institute=institute, pk=dept_id).exists():
                return Response({'detail': 'Classe introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        buckets = preview_collective_reenrollment(institute=institute, previous_department_id=dept_id)
        return Response({
            k: [ev.to_dict() for ev in v] for k, v in buckets.items()
        }, status=status.HTTP_200_OK)


class CollectiveReenrollmentExecuteAPIView(APIView):
    """Exécution collective sécurisée (passe chaque élève par execute_reenrollment)."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        institute = _api_resolve_institute(request)
        items = body(request).get('items') or []
        if not isinstance(items, list):
            raise serializers.ValidationError('Une liste d’élèves est attendue.')
        succeeded = []
        refused = []
        for item in items:
            if not isinstance(item, dict):
                raise serializers.ValidationError('Chaque ligne doit décrire un élève.')
            sid = _number(item.get('student_id'))
            dept_id = _number(item.get('target_department_id'))
            indice = str(item.get('classe_indice') or '').strip()
            student = school_alumni(institute).select_related('admission_student').filter(pk=sid).first()
            if not student:
                refused.append({'student_id': sid, 'code': 'STUDENT_NOT_FOUND', 'detail': 'Élève introuvable.'})
                continue
            target_dept = Department.objects.filter(institute=institute, pk=dept_id).first() if dept_id else None
            try:
                new_enr, audit, ev = execute_reenrollment(
                    student=student,
                    institute=institute,
                    target_department=target_dept,
                    user=request.user,
                    classe_indice=indice,
                    is_collective=True,
                    classe=_requested_class(institute, item) if not target_dept else None,
                )
                succeeded.append({
                    'student_id': student.pk,
                    'enrollment_id': new_enr.pk,
                    'audit_id': audit.pk,
                    'authorized_level': ev.authorized_level,
                    'status_badge': ev.status_badge,
                })
            except ReenrollmentRuleError as exc:
                refused.append({
                    'student_id': student.pk,
                    'code': exc.code,
                    'detail': exc.message,
                    'audit_id': exc.audit_log.pk if exc.audit_log else None,
                })
        return Response({
            'succeeded_count': len(succeeded),
            'refused_count': len(refused),
            'succeeded': succeeded,
            'refused': refused,
        }, status=status.HTTP_200_OK)


