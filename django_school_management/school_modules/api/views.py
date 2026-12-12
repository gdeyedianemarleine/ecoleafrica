from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import (
    CLASS_INDICES,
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
    SubjectCoefficient,
    TeacherAssignment,
    TeacherGradeDeadline,
    TimetableSlot,
    TuitionPayment,
    UserSchoolMembership,
)
from django_school_management.school_modules.services import calculate_sms_segments
from django_school_management.school_modules.services_reinscription import (
    ReenrollmentRuleError,
    evaluate_student_reenrollment,
    execute_reenrollment,
    preview_collective_reenrollment,
)
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher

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


class SchoolModuleSettingsViewSet(viewsets.ModelViewSet):
    queryset = SchoolModuleSettings.objects.all()
    serializer_class = SchoolModuleSettingsSerializer
    permission_classes = [permissions.IsAuthenticated]


class FeeConfigViewSet(viewsets.ModelViewSet):
    queryset = FeeConfig.objects.all()
    serializer_class = FeeConfigSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['cycle', 'statut', 'department']


class TuitionPaymentViewSet(viewsets.ModelViewSet):
    queryset = TuitionPayment.objects.select_related('student__admission_student').all()
    serializer_class = TuitionPaymentSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['student', 'payment_type', 'is_deleted']

    @action(detail=True, methods=['post'])
    def soft_delete(self, request, pk=None):
        payment = self.get_object()
        payment.is_deleted = True
        payment.deleted_by = request.user
        payment.deleted_at = timezone.now()
        payment.save(update_fields=['is_deleted', 'deleted_by', 'deleted_at'])
        return Response({'status': 'deleted', 'receipt_number': payment.receipt_number})


class FeeReductionViewSet(viewsets.ModelViewSet):
    queryset = FeeReduction.objects.select_related('student__admission_student').all()
    serializer_class = FeeReductionSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['student', 'reduction_type', 'is_active']

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        reduction = self.get_object()
        reduction.is_active = False
        reduction.save(update_fields=['is_active'])
        return Response({'status': 'cancelled', 'id': reduction.pk})


class SchoolExpenseViewSet(viewsets.ModelViewSet):
    queryset = SchoolExpense.objects.all()
    serializer_class = SchoolExpenseSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['category']


class InKindFeeViewSet(viewsets.ModelViewSet):
    queryset = InKindFee.objects.select_related('student__admission_student').all()
    serializer_class = InKindFeeSerializer
    permission_classes = [permissions.IsAuthenticated]


class GradeDeadlineViewSet(viewsets.ModelViewSet):
    queryset = GradeDeadline.objects.all()
    serializer_class = GradeDeadlineSerializer
    permission_classes = [permissions.IsAuthenticated]


class SubjectCoefficientViewSet(viewsets.ModelViewSet):
    queryset = SubjectCoefficient.objects.select_related('department', 'subject').all()
    serializer_class = SubjectCoefficientSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['department', 'subject']


class StudentConductAbsenceViewSet(viewsets.ModelViewSet):
    queryset = StudentConductAbsence.objects.select_related('student__admission_student').all()
    serializer_class = StudentConductAbsenceSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['student', 'trimestre']


class DeletedGradeLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = DeletedGradeLog.objects.all()
    serializer_class = DeletedGradeLogSerializer
    permission_classes = [permissions.IsAuthenticated]


class TeacherAssignmentViewSet(viewsets.ModelViewSet):
    queryset = TeacherAssignment.objects.select_related('teacher', 'subject', 'department', 'semester').all()
    serializer_class = TeacherAssignmentSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['teacher', 'subject', 'department', 'cycle']


class StaffAttendanceViewSet(viewsets.ModelViewSet):
    queryset = StaffAttendance.objects.select_related('user').all()
    serializer_class = StaffAttendanceSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['user', 'date']


class SMSMessageViewSet(viewsets.ModelViewSet):
    queryset = SMSMessage.objects.all()
    serializer_class = SMSMessageSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['direction', 'category', 'status']

    def perform_create(self, serializer):
        body = serializer.validated_data.get('body', '')
        info = calculate_sms_segments(body)
        serializer.save(sent_by=self.request.user, sms_count=max(1, info['segments']))

    @action(detail=False, methods=['post'])
    def calculate_size(self, request):
        text = request.data.get('text', '')
        return Response(calculate_sms_segments(text))

    @action(detail=False, methods=['get'])
    def stats(self, request):
        qs = self.get_queryset().filter(direction='outbound', status='sent')
        start = request.query_params.get('start')
        end = request.query_params.get('end')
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


class AutoReminderScheduleViewSet(viewsets.ModelViewSet):
    queryset = AutoReminderSchedule.objects.all()
    serializer_class = AutoReminderScheduleSerializer
    permission_classes = [permissions.IsAuthenticated]


class ClassCapacityViewSet(viewsets.ModelViewSet):
    queryset = ClassCapacity.objects.select_related('department', 'ac_session').all()
    serializer_class = ClassCapacitySerializer
    permission_classes = [permissions.IsAuthenticated]


class LoginAuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LoginAuditLog.objects.select_related('user').all()
    serializer_class = LoginAuditLogSerializer
    permission_classes = [permissions.IsAuthenticated]


class TeacherGradeDeadlineViewSet(viewsets.ModelViewSet):
    queryset = TeacherGradeDeadline.objects.select_related('teacher').all()
    serializer_class = TeacherGradeDeadlineSerializer
    permission_classes = [permissions.IsAuthenticated]


class QuartierViewSet(viewsets.ModelViewSet):
    queryset = Quartier.objects.all()
    serializer_class = QuartierSerializer
    permission_classes = [permissions.IsAuthenticated]


class StudentExtendedProfileViewSet(viewsets.ModelViewSet):
    queryset = StudentExtendedProfile.objects.select_related('student__admission_student').all()
    serializer_class = StudentExtendedProfileSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['statut_affecte', 'lv2', 'nationalite', 'est_redoublant', 'regime_bourse']


class TimetableSlotViewSet(viewsets.ModelViewSet):
    queryset = TimetableSlot.objects.select_related('department', 'subject', 'teacher').all()
    serializer_class = TimetableSlotSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['day_of_week', 'department', 'subject', 'teacher']


class SchoolAccessCodeViewSet(viewsets.ModelViewSet):
    queryset = SchoolAccessCode.objects.select_related('institute').all()
    serializer_class = SchoolAccessCodeSerializer
    permission_classes = [permissions.IsAdminUser]
    filterset_fields = ['status', 'institute']

    @action(detail=True, methods=['post'])
    def regenerate(self, request, pk=None):
        code_obj = self.get_object()
        new_code = SchoolAccessCode.generate_unique_code()
        code_obj.access_code = new_code
        code_obj.status = SchoolAccessCode.STATUS_ACTIVE
        code_obj.save(update_fields=['access_code', 'status'])
        code_obj.institute.school_code = new_code
        code_obj.institute._allow_school_code_change = True
        code_obj.institute.save(update_fields=['school_code'])
        return Response(self.get_serializer(code_obj).data)

    @action(detail=True, methods=['post'])
    def suspend(self, request, pk=None):
        code_obj = self.get_object()
        code_obj.status = SchoolAccessCode.STATUS_SUSPENDED
        code_obj.save(update_fields=['status'])
        return Response(self.get_serializer(code_obj).data)

    @action(detail=True, methods=['post'])
    def reactivate(self, request, pk=None):
        code_obj = self.get_object()
        code_obj.status = SchoolAccessCode.STATUS_ACTIVE
        code_obj.save(update_fields=['status'])
        return Response(self.get_serializer(code_obj).data)

    @action(detail=True, methods=['post'])
    def revoke(self, request, pk=None):
        code_obj = self.get_object()
        code_obj.status = SchoolAccessCode.STATUS_REVOKED
        code_obj.save(update_fields=['status'])
        return Response(self.get_serializer(code_obj).data)


class UserSchoolMembershipViewSet(viewsets.ModelViewSet):
    queryset = UserSchoolMembership.objects.select_related('user', 'institute').all()
    serializer_class = UserSchoolMembershipSerializer
    permission_classes = [permissions.IsAdminUser]
    filterset_fields = ['user', 'institute', 'role', 'is_active']


class SchoolInvitationViewSet(viewsets.ModelViewSet):
    queryset = SchoolInvitation.objects.select_related('institute', 'student').all()
    serializer_class = SchoolInvitationSerializer
    permission_classes = [permissions.IsAdminUser]
    filterset_fields = ['institute', 'role', 'email']

    def perform_create(self, serializer):
        serializer.save(invited_by=self.request.user)


class StudentStatisticsAPIView(APIView):
    """API JSON des statistiques d'effectifs élèves."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        students = Student.objects.select_related(
            'admission_student__choosen_department', 'semester', 'ac_session'
        )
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


class GradeScaleRecordViewSet(viewsets.ModelViewSet):
    queryset = GradeScaleRecord.objects.select_related('result').all()
    serializer_class = GradeScaleRecordSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['scale']


class ProfesseurPrincipalViewSet(viewsets.ModelViewSet):
    queryset = ProfesseurPrincipal.objects.select_related('department', 'teacher', 'ac_session').all()
    serializer_class = ProfesseurPrincipalSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['department', 'classe_indice', 'teacher', 'ac_session']


class ExamCenterViewSet(viewsets.ModelViewSet):
    queryset = ExamCenter.objects.all()
    serializer_class = ExamCenterSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['exam_type']


class DecoExamCandidateViewSet(viewsets.ModelViewSet):
    queryset = DecoExamCandidate.objects.select_related('center', 'student').all()
    serializer_class = DecoExamCandidateSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['exam_type', 'serie_exam', 'center', 'matricule']


class DespsCrossCheckRunViewSet(viewsets.ReadOnlyModelViewSet):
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
        data = {'class_indices': CLASS_INDICES, 'students': [], 'teachers': []}

        if target in ('all', 'eleves'):
            st_qs = Student.objects.select_related(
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
            t_qs = Teacher.objects.select_related('designation')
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
    """Résout l'établissement depuis la session authentifiée côté serveur (jamais depuis le payload client)."""
    inst = getattr(request, 'active_institute', None)
    if inst:
        return inst
    inst_id = request.session.get('active_school_id') or request.session.get('active_institute_id')
    if inst_id:
        inst = InstituteProfile.objects.filter(pk=inst_id).first()
        if inst:
            return inst
    return InstituteProfile.objects.filter(active=True).first() or InstituteProfile.objects.first()


class PromotionRuleConfigViewSet(viewsets.ModelViewSet):
    queryset = PromotionRuleConfig.objects.select_related('institute').all()
    serializer_class = PromotionRuleConfigSerializer
    permission_classes = [permissions.IsAdminUser]
    filterset_fields = ['institute']


class AnnualAcademicResultViewSet(viewsets.ModelViewSet):
    queryset = AnnualAcademicResult.objects.select_related('institute', 'student__admission_student', 'academic_session').all()
    serializer_class = AnnualAcademicResultSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['institute', 'academic_session', 'level_code', 'validation_status', 'council_decision']


class ReenrollmentDerogationViewSet(viewsets.ModelViewSet):
    queryset = ReenrollmentDerogation.objects.select_related('institute', 'student__admission_student').all()
    serializer_class = ReenrollmentDerogationSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['institute', 'status', 'student']

    def perform_create(self, serializer):
        serializer.save(requested_by=self.request.user)


class ReenrollmentAuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ReenrollmentAuditLog.objects.select_related('institute', 'student__admission_student', 'performed_by').all()
    serializer_class = ReenrollmentAuditLogSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['institute', 'outcome', 'student', 'is_collective']


class ReenrollmentEvaluateAPIView(APIView):
    """Évalue automatiquement l'éligibilité et le niveau autorisé d'un ancien élève."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, student_id):
        institute = _api_resolve_institute(request)
        student = Student._base_manager.select_related('admission_student').filter(pk=student_id).first()
        if not student:
            return Response({'detail': 'Élève introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        ev = evaluate_student_reenrollment(student=student, institute=institute)
        return Response(ev.to_dict(), status=status.HTTP_200_OK)


class ReenrollmentExecuteAPIView(APIView):
    """
    Exécute la réinscription individuelle côté serveur en recalculant systématiquement
    la MGA et le niveau autorisé (ignore toute MGA ou statut transmis par le client).
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        institute = _api_resolve_institute(request)
        student_id = request.data.get('student_id')
        target_dept_id = request.data.get('target_department_id')
        classe_indice = (request.data.get('classe_indice') or '').strip()

        student = Student._base_manager.select_related('admission_student').filter(pk=student_id).first()
        if not student:
            return Response({'code': 'STUDENT_NOT_FOUND', 'detail': 'Élève introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        target_dept = Department.objects.filter(pk=target_dept_id).first() if target_dept_id else None

        try:
            new_enr, audit, ev = execute_reenrollment(
                student=student,
                institute=institute,
                target_department=target_dept,
                user=request.user,
                classe_indice=classe_indice,
                is_collective=False,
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
        dept_id = int(dept_id) if dept_id and str(dept_id).isdigit() else None
        buckets = preview_collective_reenrollment(institute=institute, previous_department_id=dept_id)
        return Response({
            k: [ev.to_dict() for ev in v] for k, v in buckets.items()
        }, status=status.HTTP_200_OK)


class CollectiveReenrollmentExecuteAPIView(APIView):
    """Exécution collective sécurisée (passe chaque élève par execute_reenrollment)."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        institute = _api_resolve_institute(request)
        items = request.data.get('items') or []
        succeeded = []
        refused = []
        for item in items:
            sid = item.get('student_id')
            dept_id = item.get('target_department_id')
            indice = (item.get('classe_indice') or '').strip()
            student = Student._base_manager.select_related('admission_student').filter(pk=sid).first()
            if not student:
                refused.append({'student_id': sid, 'code': 'STUDENT_NOT_FOUND', 'detail': 'Élève introuvable.'})
                continue
            target_dept = Department.objects.filter(pk=dept_id).first() if dept_id else None
            try:
                new_enr, audit, ev = execute_reenrollment(
                    student=student,
                    institute=institute,
                    target_department=target_dept,
                    user=request.user,
                    classe_indice=indice,
                    is_collective=True,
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


