from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .api_views import (
    BackupRunViewSet,
    CampusViewSet,
    CriticalApprovalRequestViewSet,
    IntegrationConfigViewSet,
    PlatformAnnouncementViewSet,
    PlatformAuditEventViewSet,
    PlatformDashboardAPIView,
    PlatformPermissionViewSet,
    PlatformRoleViewSet,
    PlatformTenantViewSet,
    PrivacyRequestViewSet,
    SaaSInvoiceViewSet,
    SaaSPaymentViewSet,
    SaaSPlanVersionViewSet,
    SaaSPlanViewSet,
    SchoolGroupViewSet,
    SchoolSubscriptionViewSet,
    SupportAccessGrantViewSet,
    SupportTicketViewSet,
    TenantFeatureEntitlementViewSet,
    TenantQuotaViewSet,
)

router = DefaultRouter()
router.register(r'tenants', PlatformTenantViewSet, basename='platform-tenant')
router.register(r'permissions', PlatformPermissionViewSet, basename='platform-permission')
router.register(r'roles', PlatformRoleViewSet, basename='platform-role')
router.register(r'groups', SchoolGroupViewSet, basename='platform-group')
router.register(r'campuses', CampusViewSet, basename='platform-campus')
router.register(r'plans', SaaSPlanViewSet, basename='platform-plan')
router.register(r'plan-versions', SaaSPlanVersionViewSet, basename='platform-plan-version')
router.register(r'subscriptions', SchoolSubscriptionViewSet, basename='platform-subscription')
router.register(r'entitlements', TenantFeatureEntitlementViewSet, basename='platform-entitlement')
router.register(r'quotas', TenantQuotaViewSet, basename='platform-quota')
router.register(r'saas-invoices', SaaSInvoiceViewSet, basename='platform-saas-invoice')
router.register(r'saas-payments', SaaSPaymentViewSet, basename='platform-saas-payment')
router.register(r'tickets', SupportTicketViewSet, basename='platform-ticket')
router.register(r'support-grants', SupportAccessGrantViewSet, basename='platform-support-grant')
router.register(r'approval-requests', CriticalApprovalRequestViewSet, basename='platform-approval')
router.register(r'audit', PlatformAuditEventViewSet, basename='platform-audit')
router.register(r'announcements', PlatformAnnouncementViewSet, basename='platform-announcement')
router.register(r'backups', BackupRunViewSet, basename='platform-backup')
router.register(r'integrations', IntegrationConfigViewSet, basename='platform-integration')
router.register(r'privacy-requests', PrivacyRequestViewSet, basename='platform-privacy')

urlpatterns = [
    path('dashboard/', PlatformDashboardAPIView.as_view(), name='platform_dashboard_api'),
    path('', include(router.urls)),
]
