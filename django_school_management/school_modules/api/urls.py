from django.urls import include, path
from rest_framework.routers import DefaultRouter
from ..cartes_api import AccessCardViewSet
from ..planning_api import TeacherUnavailabilityViewSet

from .pointage import ClockDeviceViewSet, DayPresenceViewSet, PassageViewSet
from .views import (
    AnnualAcademicResultViewSet,
    AutoReminderScheduleViewSet,
    ClassCapacityViewSet,
    CollectiveReenrollmentExecuteAPIView,
    CollectiveReenrollmentPreviewAPIView,
    DecoExamCandidateViewSet,
    DeletedGradeLogViewSet,
    DespsCrossCheckRunViewSet,
    ExamCenterViewSet,
    FeeConfigViewSet,
    FeeReductionViewSet,
    GradeDeadlineViewSet,
    GradeScaleRecordViewSet,
    InKindFeeViewSet,
    LoginAuditLogViewSet,
    MultiCriteriaSearchAPIView,
    ProfesseurPrincipalViewSet,
    PromotionRuleConfigViewSet,
    QuartierViewSet,
    ReenrollmentAuditLogViewSet,
    ReenrollmentDerogationViewSet,
    ReenrollmentEvaluateAPIView,
    ReenrollmentExecuteAPIView,
    SMSMessageViewSet,
    SchoolAccessCodeViewSet,
    SchoolExpenseViewSet,
    SchoolInvitationViewSet,
    SchoolModuleSettingsViewSet,
    StaffAttendanceViewSet,
    StudentConductAbsenceViewSet,
    StudentExtendedProfileViewSet,
    StudentStatisticsAPIView,
    SubjectCoefficientViewSet,
    TeacherAssignmentViewSet,
    TeacherGradeDeadlineViewSet,
    TimetableSlotViewSet,
    TuitionPaymentViewSet,
    UserSchoolMembershipViewSet,
)
from .paiements import AccountingAPIView, ExamFeesAPIView, OnlinePaymentViewSet, StudentDuesAPIView

router = DefaultRouter()
router.register(r'access-cards', AccessCardViewSet, basename='access-card')
router.register(r'teacher-unavailability', TeacherUnavailabilityViewSet, basename='teacher-unavailability')
router.register(r'settings', SchoolModuleSettingsViewSet, basename='module-settings')
router.register(r'fee-configs', FeeConfigViewSet, basename='fee-config')
router.register(r'tuition-payments', TuitionPaymentViewSet, basename='tuition-payment')
router.register(r'fee-reductions', FeeReductionViewSet, basename='fee-reduction')
router.register(r'expenses', SchoolExpenseViewSet, basename='school-expense')
router.register(r'in-kind-fees', InKindFeeViewSet, basename='in-kind-fee')
router.register(r'grade-deadlines', GradeDeadlineViewSet, basename='grade-deadline')
router.register(r'subject-coefficients', SubjectCoefficientViewSet, basename='subject-coefficient')
router.register(r'conduct-absences', StudentConductAbsenceViewSet, basename='conduct-absence')
router.register(r'deleted-grades', DeletedGradeLogViewSet, basename='deleted-grade')
router.register(r'teacher-assignments', TeacherAssignmentViewSet, basename='teacher-assignment')
router.register(r'staff-attendance', StaffAttendanceViewSet, basename='staff-attendance')
router.register(r'sms', SMSMessageViewSet, basename='sms-message')
router.register(r'reminders', AutoReminderScheduleViewSet, basename='auto-reminder')
router.register(r'class-capacities', ClassCapacityViewSet, basename='class-capacity')
router.register(r'login-history', LoginAuditLogViewSet, basename='login-history')
router.register(r'teacher-deadlines', TeacherGradeDeadlineViewSet, basename='teacher-deadline')
router.register(r'quartiers', QuartierViewSet, basename='quartier')
router.register(r'student-profiles', StudentExtendedProfileViewSet, basename='student-profile')
router.register(r'timetable', TimetableSlotViewSet, basename='timetable-slot')
router.register(r'access-codes', SchoolAccessCodeViewSet, basename='school-access-code')
router.register(r'memberships', UserSchoolMembershipViewSet, basename='user-school-membership')
router.register(r'invitations', SchoolInvitationViewSet, basename='school-invitation')
router.register(r'grade-scales', GradeScaleRecordViewSet, basename='grade-scale')
router.register(r'professeurs-principaux', ProfesseurPrincipalViewSet, basename='professeur-principal')
router.register(r'exam-centers', ExamCenterViewSet, basename='exam-center')
router.register(r'exam-candidates', DecoExamCandidateViewSet, basename='exam-candidate')
router.register(r'desps-checks', DespsCrossCheckRunViewSet, basename='desps-check')
router.register(r'promotion-rules', PromotionRuleConfigViewSet, basename='promotion-rule')
router.register(r'annual-results', AnnualAcademicResultViewSet, basename='annual-result')
router.register(r'reenrollment-derogations', ReenrollmentDerogationViewSet, basename='reenrollment-derogation')
router.register(r'reenrollment-audits', ReenrollmentAuditLogViewSet, basename='reenrollment-audit')
router.register(r'passages', PassageViewSet, basename='passage')
router.register(r'clock-devices', ClockDeviceViewSet, basename='clock-device')
router.register(r'day-presence', DayPresenceViewSet, basename='day-presence')

router.register(r'online-payments', OnlinePaymentViewSet, basename='online-payment')

urlpatterns = [
    path('student-dues/<int:student_id>/', StudentDuesAPIView.as_view(), name='api_student_dues'),
    path('exam-fees/<str:exam>/', ExamFeesAPIView.as_view(), name='api_exam_fees'),
    path('accounting/', AccountingAPIView.as_view(), name='api_accounting'),
    path('', include(router.urls)),
    path('stats/students/', StudentStatisticsAPIView.as_view(), name='api_student_stats'),
    path('search/', MultiCriteriaSearchAPIView.as_view(), name='api_multicriteria_search'),
    path('reinscription/evaluate/<int:student_id>/', ReenrollmentEvaluateAPIView.as_view(), name='api_reinscription_evaluate'),
    path('reinscription/execute/', ReenrollmentExecuteAPIView.as_view(), name='api_reinscription_execute'),
    path('reinscription/collective-preview/', CollectiveReenrollmentPreviewAPIView.as_view(), name='api_reinscription_collective_preview'),
    path('reinscription/collective-execute/', CollectiveReenrollmentExecuteAPIView.as_view(), name='api_reinscription_collective_execute'),
]
