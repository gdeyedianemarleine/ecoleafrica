from django.contrib import admin

from .models import (
    AnnualAcademicResult,
    AutoReminderSchedule,
    CahierDeTexteEntry,
    ClassCapacity,
    DecoExamCandidate,
    DeletedGradeLog,
    DespsCrossCheckRun,
    DevoirMaison,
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
    StudentTransferRequest,
    TeacherAssignment,
    TeacherGradeDeadline,
    TimetableSlot,
    TuitionPayment,
    UserModulePermission,
    UserSchoolMembership,
)

for model in [
    SchoolModuleSettings,
    SchoolAccessCode,
    UserSchoolMembership,
    UserModulePermission,
    SchoolInvitation,
    FeeConfig,
    TuitionPayment,
    FeeReduction,
    InKindFee,
    GradeDeadline,
    GradeScaleRecord,
    StudentConductAbsence,
    DeletedGradeLog,
    TeacherAssignment,
    ProfesseurPrincipal,
    StaffAttendance,
    SMSMessage,
    AutoReminderSchedule,
    ClassCapacity,
    LoginAuditLog,
    TeacherGradeDeadline,
    Quartier,
    StudentExtendedProfile,
    TimetableSlot,
    CahierDeTexteEntry,
    DevoirMaison,
    StudentTransferRequest,
    ExamCenter,
    DecoExamCandidate,
    DespsCrossCheckRun,
    PromotionRuleConfig,
    AnnualAcademicResult,
    ReenrollmentDerogation,
    ReenrollmentAuditLog,
]:
    admin.site.register(model)


@admin.register(SchoolExpense)
class SchoolExpenseAdmin(admin.ModelAdmin):
    list_display = ('label', 'institute', 'category', 'amount', 'expense_date')

    def get_queryset(self, request):
        # Un salaire individuel se consulte dans l'espace de l'école, jamais depuis la plateforme.
        return super().get_queryset(request).exclude(category='salaire')
