from django.contrib import admin

from .models import (
    BackupRun,
    Campus,
    CriticalApprovalRequest,
    IntegrationConfig,
    OperatorRoleAssignment,
    PlatformAnnouncement,
    PlatformAuditEvent,
    PlatformPermission,
    PlatformRole,
    PrivacyRequest,
    SaaSCreditNote,
    SaaSInvoice,
    SaaSPayment,
    SaaSPlan,
    SaaSPlanVersion,
    SchoolGroup,
    SchoolSubscription,
    SupportAccessGrant,
    SupportTicket,
    TenantFeatureEntitlement,
    TenantQuota,
)

for model in (
    PlatformPermission,
    PlatformRole,
    OperatorRoleAssignment,
    SchoolGroup,
    Campus,
    SaaSPlan,
    SaaSPlanVersion,
    SchoolSubscription,
    TenantFeatureEntitlement,
    TenantQuota,
    SaaSInvoice,
    SaaSPayment,
    SaaSCreditNote,
    SupportTicket,
    SupportAccessGrant,
    CriticalApprovalRequest,
    PlatformAnnouncement,
    BackupRun,
    IntegrationConfig,
    PrivacyRequest,
):
    admin.site.register(model)


@admin.register(PlatformAuditEvent)
class PlatformAuditEventAdmin(admin.ModelAdmin):
    list_display = ('created', 'actor', 'action', 'scope', 'result', 'institute')
    list_filter = ('scope', 'result')
    readonly_fields = [f.name for f in PlatformAuditEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
