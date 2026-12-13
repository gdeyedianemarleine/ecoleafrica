from django.core.exceptions import ValidationError as ModelError
from rest_framework import serializers

from ..fee_rules import TUITION_ERROR, student_terms

from django_school_management.school_modules.models import (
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


class SchoolModuleSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = SchoolModuleSettings
        fields = '__all__'


class FeeConfigSerializer(serializers.ModelSerializer):
    def validate(self, attrs):
        status = attrs.get('statut', getattr(self.instance, 'statut', 'Affecté'))
        amount = attrs.get('scolarite_annuelle', getattr(self.instance, 'scolarite_annuelle', 0))
        if status == 'Affecté' and amount:
            raise serializers.ValidationError({'scolarite_annuelle': TUITION_ERROR})
        for field in ('droit_inscription', 'scolarite_annuelle', 'autres_frais'):
            if attrs.get(field, 0) < 0:
                raise serializers.ValidationError({field: 'Montant négatif interdit.'})
        return attrs

    total_du = serializers.DecimalField(max_digits=10, decimal_places=0, read_only=True)

    class Meta:
        model = FeeConfig
        fields = '__all__'


class StudentChargeSerializer(serializers.ModelSerializer):
    def validate(self, attrs):
        student = attrs.get('student', getattr(self.instance, 'student', None))
        field = self.type_field
        kind = attrs.get(field, getattr(self.instance, field, 'scolarite'))
        if student and kind == 'scolarite' and student_terms(student)[1] == 'assigned':
            raise serializers.ValidationError({field: TUITION_ERROR})
        if attrs.get('amount', 1) <= 0:
            raise serializers.ValidationError({'amount': 'Montant positif obligatoire.'})
        return attrs


class TuitionPaymentSerializer(StudentChargeSerializer):
    type_field = 'payment_type'
    student_name = serializers.CharField(source='student.admission_student.name', read_only=True)

    class Meta:
        model = TuitionPayment
        fields = '__all__'


class FeeReductionSerializer(StudentChargeSerializer):
    type_field = 'reduction_type'
    student_name = serializers.CharField(source='student.admission_student.name', read_only=True)

    class Meta:
        model = FeeReduction
        fields = '__all__'


class SchoolExpenseSerializer(serializers.ModelSerializer):
    class Meta:
        model = SchoolExpense
        fields = '__all__'


class InKindFeeSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='student.admission_student.name', read_only=True)

    class Meta:
        model = InKindFee
        fields = '__all__'


class GradeDeadlineSerializer(serializers.ModelSerializer):
    class Meta:
        model = GradeDeadline
        fields = '__all__'


class SubjectCoefficientSerializer(serializers.ModelSerializer):
    def validate_coefficient(self, value):
        if value < 0:
            raise serializers.ValidationError('Un coefficient doit être positif ou nul.')
        return value

    department_name = serializers.CharField(source='department.name', read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True)

    class Meta:
        model = SubjectCoefficient
        fields = '__all__'


class StudentConductAbsenceSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='student.admission_student.name', read_only=True)

    class Meta:
        model = StudentConductAbsence
        fields = '__all__'


class DeletedGradeLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeletedGradeLog
        fields = '__all__'


class TeacherAssignmentSerializer(serializers.ModelSerializer):
    teacher_name = serializers.CharField(source='teacher.name', read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True)

    class Meta:
        model = TeacherAssignment
        fields = '__all__'


class StaffAttendanceSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source='user.username', read_only=True)

    class Meta:
        model = StaffAttendance
        fields = '__all__'


class SMSMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = SMSMessage
        read_only_fields = ('institute', 'direction', 'sent_by', 'status', 'sms_count')
        fields = '__all__'


class AutoReminderScheduleSerializer(serializers.ModelSerializer):
    class Meta:
        model = AutoReminderSchedule
        fields = '__all__'


class ClassCapacitySerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source='department.name', read_only=True)

    class Meta:
        model = ClassCapacity
        fields = '__all__'


class LoginAuditLogSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source='user.username', read_only=True)

    class Meta:
        model = LoginAuditLog
        fields = '__all__'


class TeacherGradeDeadlineSerializer(serializers.ModelSerializer):
    teacher_name = serializers.CharField(source='teacher.name', read_only=True)

    class Meta:
        model = TeacherGradeDeadline
        fields = '__all__'


class QuartierSerializer(serializers.ModelSerializer):
    class Meta:
        model = Quartier
        fields = '__all__'


class StudentExtendedProfileSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='student.admission_student.name', read_only=True)

    class Meta:
        model = StudentExtendedProfile
        fields = '__all__'


class TimetableSlotSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source='department.name', read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True)
    teacher_name = serializers.CharField(source='teacher.name', read_only=True)

    class Meta:
        model = TimetableSlot
        fields = '__all__'


class SchoolAccessCodeSerializer(serializers.ModelSerializer):
    institute_name = serializers.CharField(source='institute.name', read_only=True)
    is_usable = serializers.BooleanField(read_only=True)
    is_expired = serializers.BooleanField(read_only=True)

    class Meta:
        model = SchoolAccessCode
        fields = '__all__'
        read_only_fields = ['internal_uuid', 'created_by']


class UserSchoolMembershipSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source='user.username', read_only=True)
    institute_name = serializers.CharField(source='institute.name', read_only=True)

    class Meta:
        model = UserSchoolMembership
        fields = '__all__'


class SchoolInvitationSerializer(serializers.ModelSerializer):
    institute_name = serializers.CharField(source='institute.name', read_only=True)
    is_valid = serializers.BooleanField(read_only=True)

    class Meta:
        model = SchoolInvitation
        fields = '__all__'
        read_only_fields = ['token', 'accepted_at', 'invited_by']


class GradeScaleRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = GradeScaleRecord
        fields = '__all__'
        read_only_fields = ['normalized_20']


class ProfesseurPrincipalSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source='department.name', read_only=True)
    teacher_name = serializers.CharField(source='teacher.name', read_only=True)
    class_label = serializers.CharField(read_only=True)

    class Meta:
        model = ProfesseurPrincipal
        fields = '__all__'
        read_only_fields = ('assigned_by',)
        # Le modèle traite aussi l'année implicite et les classes sans indice.
        validators = []

    def save(self, **kwargs):
        try:
            return super().save(assigned_by=self.context['request'].user, **kwargs)
        except ModelError as exc:
            raise serializers.ValidationError(exc.messages) from exc



class ExamCenterSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExamCenter
        fields = '__all__'


class DecoExamCandidateSerializer(serializers.ModelSerializer):
    class Meta:
        model = DecoExamCandidate
        fields = '__all__'


class DespsCrossCheckRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = DespsCrossCheckRun
        fields = '__all__'


class PromotionRuleConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = PromotionRuleConfig
        fields = '__all__'


class AnnualAcademicResultSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='student.admission_student.name', read_only=True)

    class Meta:
        model = AnnualAcademicResult
        fields = '__all__'
        read_only_fields = ['version', 'validated_by', 'validated_at']


class ReenrollmentDerogationSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='student.admission_student.name', read_only=True)

    class Meta:
        model = ReenrollmentDerogation
        fields = '__all__'
        read_only_fields = ['status', 'approved_by', 'approved_at', 'requested_by']


class ReenrollmentAuditLogSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='student.admission_student.name', read_only=True)

    class Meta:
        model = ReenrollmentAuditLog
        fields = '__all__'


