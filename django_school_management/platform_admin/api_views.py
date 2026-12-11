"""
API REST Super-Admin SaaS (`/api/v1/platform/`).
Protégée côté serveur par permissions granulaires et audit append-only.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import SchoolAccessCode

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
from .services import (
    approve_critical_request,
    create_tenant_idempotent,
    execute_critical_request,
    get_aggregated_school_metrics,
    log_platform_audit,
    process_saas_payment_webhook,
    reactivate_tenant,
    rotate_school_code_atomic,
    suspend_tenant,
    test_integration_health,
    user_has_platform_permission,
)
from .services_import import (
    DEFAULT_GOOGLE_SHEET_CSV_URL,
    import_schools_from_google_sheet,
)


class IsPlatformOperator(permissions.BasePermission):
    """Autorise uniquement un Super-admin ou un opérateur SaaS actif."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or not user.is_active:
            return False
        if user.is_superuser:
            return True
        return OperatorRoleAssignment.objects.filter(user=user, is_active=True).exists()


class PlatformPermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformPermission
        fields = '__all__'


class PlatformRoleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformRole
        fields = '__all__'


class SchoolGroupSerializer(serializers.ModelSerializer):
    class Meta:
        model = SchoolGroup
        fields = '__all__'


class CampusSerializer(serializers.ModelSerializer):
    class Meta:
        model = Campus
        fields = '__all__'


class SaaSPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaaSPlan
        fields = '__all__'


class SaaSPlanVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaaSPlanVersion
        fields = '__all__'


class SchoolSubscriptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = SchoolSubscription
        fields = '__all__'


class TenantFeatureEntitlementSerializer(serializers.ModelSerializer):
    class Meta:
        model = TenantFeatureEntitlement
        fields = '__all__'


class TenantQuotaSerializer(serializers.ModelSerializer):
    class Meta:
        model = TenantQuota
        fields = '__all__'


class SaaSInvoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaaSInvoice
        fields = '__all__'


class SaaSPaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaaSPayment
        fields = '__all__'


class SupportTicketSerializer(serializers.ModelSerializer):
    class Meta:
        model = SupportTicket
        fields = '__all__'


class SupportAccessGrantSerializer(serializers.ModelSerializer):
    is_currently_valid = serializers.BooleanField(read_only=True)

    class Meta:
        model = SupportAccessGrant
        fields = '__all__'


class CriticalApprovalRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = CriticalApprovalRequest
        fields = '__all__'
        read_only_fields = ['payload_hash', 'approved_by', 'executed_at', 'status']


class PlatformAuditEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformAuditEvent
        fields = '__all__'


class PlatformAnnouncementSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformAnnouncement
        fields = '__all__'


class BackupRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = BackupRun
        fields = '__all__'


class IntegrationConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = IntegrationConfig
        fields = '__all__'


class PrivacyRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = PrivacyRequest
        fields = '__all__'


class PlatformDashboardAPIView(APIView):
    """GET /api/v1/platform/dashboard/ — Indicateurs strictement agrégés (SA-01 / SA-14 / SA-T25)."""
    permission_classes = [IsPlatformOperator]

    def get(self, request):
        if not user_has_platform_permission(request.user, 'dashboard.read'):
            log_platform_audit(request.user, 'dashboard.read', scope='G', result='denied')
            return Response({'detail': 'Permission dashboard.read requise.'}, status=status.HTTP_403_FORBIDDEN)
        return Response(get_aggregated_school_metrics(), status=status.HTTP_200_OK)


class PlatformTenantViewSet(viewsets.ViewSet):
    """Actions dédiées sur le cycle de vie des établissements (jamais de PATCH libre de statut)."""
    permission_classes = [IsPlatformOperator]

    def list(self, request):
        insts = InstituteProfile.objects.select_related('access_code_entry').all().order_by('name')
        data = [
            {
                'id': i.pk,
                'name': i.name,
                'active': i.active,
                'school_code': i.access_code_entry.access_code if hasattr(i, 'access_code_entry') else i.school_code,
                'uuid': str(i.access_code_entry.internal_uuid) if hasattr(i, 'access_code_entry') else '',
            }
            for i in insts
        ]
        return Response(data)

    def create(self, request):
        name = (request.data.get('name') or '').strip()
        if not name:
            return Response({'detail': 'Le nom est requis.'}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        try:
            inst, code_obj, created = create_tenant_idempotent(
                actor=request.user,
                name=name,
                motto=request.data.get('motto', ''),
                custom_code=request.data.get('school_code'),
                idempotency_key=request.data.get('idempotency_key') or request.headers.get('Idempotency-Key'),
            )
        except ValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(
            {
                'id': inst.pk,
                'name': inst.name,
                'school_code': code_obj.access_code if code_obj else inst.school_code,
                'uuid': str(code_obj.internal_uuid) if code_obj else '',
                'created': created,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(detail=True, methods=['post'])
    def suspend(self, request, pk=None):
        inst = InstituteProfile.objects.filter(pk=pk).first()
        if not inst:
            return Response(status=status.HTTP_404_NOT_FOUND)
        revoked = suspend_tenant(request.user, inst, reason=request.data.get('reason', ''))
        return Response({'status': 'suspended', 'revoked_sessions': revoked})

    @action(detail=True, methods=['post'])
    def reactivate(self, request, pk=None):
        inst = InstituteProfile.objects.filter(pk=pk).first()
        if not inst:
            return Response(status=status.HTTP_404_NOT_FOUND)
        reactivate_tenant(request.user, inst, reason=request.data.get('reason', ''))
        return Response({'status': 'active'})

    @action(detail=True, methods=['post'], url_path='codes/rotate')
    def rotate_code(self, request, pk=None):
        inst = InstituteProfile.objects.filter(pk=pk).first()
        if not inst:
            return Response(status=status.HTTP_404_NOT_FOUND)
        code_obj = rotate_school_code_atomic(request.user, inst, reason=request.data.get('reason', ''))
        return Response({'access_code': code_obj.access_code, 'uuid': str(code_obj.internal_uuid)})

    @action(detail=False, methods=['post'], url_path='import-google-sheet')
    def import_google_sheet(self, request):
        url = (request.data.get('sheet_url') or DEFAULT_GOOGLE_SHEET_CSV_URL).strip()
        csv_text = request.data.get('csv_text')  # optionnel pour tests/imports directs
        try:
            report = import_schools_from_google_sheet(
                actor=request.user,
                url=url,
                csv_text=csv_text,
                code_mode=request.data.get('code_mode') or 'official',
                default_active=bool(request.data.get('default_active', True)),
                update_existing=bool(request.data.get('update_existing', True)),
                drena_filter=(request.data.get('drena_filter') or '').strip(),
                type_filter=(request.data.get('type_filter') or '').strip(),
                limit=request.data.get('limit'),
                dry_run=bool(request.data.get('dry_run', False)),
            )
            return Response(report, status=status.HTTP_200_OK)
        except ValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class PlatformPermissionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = PlatformPermission.objects.all()
    serializer_class = PlatformPermissionSerializer
    permission_classes = [IsPlatformOperator]
    filterset_fields = ['module_code', 'scope']


class PlatformRoleViewSet(viewsets.ModelViewSet):
    queryset = PlatformRole.objects.all()
    serializer_class = PlatformRoleSerializer
    permission_classes = [IsPlatformOperator]


class SchoolGroupViewSet(viewsets.ModelViewSet):
    queryset = SchoolGroup.objects.all()
    serializer_class = SchoolGroupSerializer
    permission_classes = [IsPlatformOperator]


class CampusViewSet(viewsets.ModelViewSet):
    queryset = Campus.objects.all()
    serializer_class = CampusSerializer
    permission_classes = [IsPlatformOperator]


class SaaSPlanViewSet(viewsets.ModelViewSet):
    queryset = SaaSPlan.objects.all()
    serializer_class = SaaSPlanSerializer
    permission_classes = [IsPlatformOperator]


class SaaSPlanVersionViewSet(viewsets.ModelViewSet):
    queryset = SaaSPlanVersion.objects.all()
    serializer_class = SaaSPlanVersionSerializer
    permission_classes = [IsPlatformOperator]


class SchoolSubscriptionViewSet(viewsets.ModelViewSet):
    queryset = SchoolSubscription.objects.select_related('institute', 'plan_version').all()
    serializer_class = SchoolSubscriptionSerializer
    permission_classes = [IsPlatformOperator]


class TenantFeatureEntitlementViewSet(viewsets.ModelViewSet):
    queryset = TenantFeatureEntitlement.objects.all()
    serializer_class = TenantFeatureEntitlementSerializer
    permission_classes = [IsPlatformOperator]


class TenantQuotaViewSet(viewsets.ModelViewSet):
    queryset = TenantQuota.objects.all()
    serializer_class = TenantQuotaSerializer
    permission_classes = [IsPlatformOperator]


class SaaSInvoiceViewSet(viewsets.ModelViewSet):
    queryset = SaaSInvoice.objects.select_related('institute').all()
    serializer_class = SaaSInvoiceSerializer
    permission_classes = [IsPlatformOperator]

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.status in (SaaSInvoice.STATUS_ISSUED, SaaSInvoice.STATUS_PAID, SaaSInvoice.STATUS_CREDITED):
            return Response(
                {'detail': 'Facture SaaS validée immuable : émettez un avoir.'},
                status=status.HTTP_409_CONFLICT,
            )
        return super().update(request, *args, **kwargs)

    @action(detail=True, methods=['post'])
    def issue(self, request, pk=None):
        inv = self.get_object()
        if inv.status != SaaSInvoice.STATUS_DRAFT:
            return Response({'detail': 'Facture déjà émise.'}, status=status.HTTP_409_CONFLICT)
        inv.status = SaaSInvoice.STATUS_ISSUED
        inv.issued_at = timezone.now()
        inv.save(update_fields=['status', 'issued_at'])
        return Response(self.get_serializer(inv).data)

    @action(detail=True, methods=['post'])
    def credit(self, request, pk=None):
        inv = self.get_object()
        note = SaaSCreditNote.objects.create(
            invoice=inv,
            amount_xof=int(request.data.get('amount_xof') or inv.amount_xof),
            reason=request.data.get('reason', 'Avoir commercial'),
            issued_by=request.user,
        )
        inv.status = SaaSInvoice.STATUS_CREDITED
        inv.save(update_fields=['status'])
        return Response({'credit_number': note.credit_number, 'amount_xof': note.amount_xof})


class SaaSPaymentViewSet(viewsets.ModelViewSet):
    queryset = SaaSPayment.objects.select_related('invoice', 'institute').all()
    serializer_class = SaaSPaymentSerializer
    permission_classes = [IsPlatformOperator]

    @action(detail=False, methods=['post'])
    def webhook(self, request):
        invoice = SaaSInvoice.objects.filter(pk=request.data.get('invoice_id')).first()
        if not invoice:
            return Response({'detail': 'Facture introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            payment, created = process_saas_payment_webhook(
                invoice=invoice,
                amount_xof=request.data.get('amount_xof', 0),
                provider_reference=request.data.get('provider_reference', ''),
                idempotency_key=request.data.get('idempotency_key', ''),
                signature_valid=bool(request.data.get('signature_valid', True)),
                actor=request.user,
            )
        except PermissionDenied as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except ValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        return Response({'id': payment.pk, 'status': payment.status, 'created': created})


class SupportTicketViewSet(viewsets.ModelViewSet):
    queryset = SupportTicket.objects.all()
    serializer_class = SupportTicketSerializer
    permission_classes = [IsPlatformOperator]


class SupportAccessGrantViewSet(viewsets.ModelViewSet):
    queryset = SupportAccessGrant.objects.all()
    serializer_class = SupportAccessGrantSerializer
    permission_classes = [IsPlatformOperator]

    @action(detail=True, methods=['post'])
    def revoke(self, request, pk=None):
        grant = self.get_object()
        grant.status = SupportAccessGrant.STATUS_REVOKED
        grant.revoked_at = timezone.now()
        grant.save(update_fields=['status', 'revoked_at'])
        log_platform_audit(request.user, 'support.grant.revoke', scope='E', institute=grant.institute, grant_id=grant.pk)
        return Response({'status': 'revoked'})


class CriticalApprovalRequestViewSet(viewsets.ModelViewSet):
    queryset = CriticalApprovalRequest.objects.all()
    serializer_class = CriticalApprovalRequestSerializer
    permission_classes = [IsPlatformOperator]

    def perform_create(self, serializer):
        serializer.save(requested_by=self.request.user)

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        req = self.get_object()
        try:
            approve_critical_request(request.user, req)
        except PermissionDenied as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except ValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(req).data)

    @action(detail=True, methods=['post'])
    def execute(self, request, pk=None):
        req = self.get_object()
        try:
            execute_critical_request(request.user, req)
        except PermissionDenied as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except ValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(req).data)


class PlatformAuditEventViewSet(viewsets.ReadOnlyModelViewSet):
    """SA-T27 : Strictement en lecture seule — aucune édition/suppression possible via API."""
    queryset = PlatformAuditEvent.objects.select_related('actor', 'institute').all()
    serializer_class = PlatformAuditEventSerializer
    permission_classes = [IsPlatformOperator]
    filterset_fields = ['action', 'scope', 'result', 'institute']


class PlatformAnnouncementViewSet(viewsets.ModelViewSet):
    queryset = PlatformAnnouncement.objects.all()
    serializer_class = PlatformAnnouncementSerializer
    permission_classes = [IsPlatformOperator]


class BackupRunViewSet(viewsets.ModelViewSet):
    queryset = BackupRun.objects.all()
    serializer_class = BackupRunSerializer
    permission_classes = [IsPlatformOperator]


class IntegrationConfigViewSet(viewsets.ModelViewSet):
    queryset = IntegrationConfig.objects.all()
    serializer_class = IntegrationConfigSerializer
    permission_classes = [IsPlatformOperator]

    @action(detail=True, methods=['post'])
    def test_health(self, request, pk=None):
        cfg = self.get_object()
        return Response(test_integration_health(cfg))


class PrivacyRequestViewSet(viewsets.ModelViewSet):
    queryset = PrivacyRequest.objects.all()
    serializer_class = PrivacyRequestSerializer
    permission_classes = [IsPlatformOperator]
