"""
API REST Super-Admin SaaS (`/api/v1/platform/`).
Protégée côté serveur par permissions granulaires et audit append-only.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from django_school_management.institute.models import InstituteProfile

from django_school_management.api.support import Conflict, body

from .api_permissions import HasPlatformKey, IsPlatformOperator, PlatformViewSet, ReadOnlyPlatformViewSet
from .models import (
    BackupRun,
    Campus,
    CriticalApprovalRequest,
    IntegrationConfig,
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


class PlatformPermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformPermission
        fields = '__all__'


class PlatformRoleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformRole
        fields = '__all__'
        read_only_fields = ['is_system']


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
        read_only_fields = ['updated_by']


class TenantQuotaSerializer(serializers.ModelSerializer):
    class Meta:
        model = TenantQuota
        fields = '__all__'
        read_only_fields = ['current_storage_mb']


class SaaSInvoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaaSInvoice
        fields = '__all__'
        read_only_fields = ['invoice_number', 'status', 'issued_at', 'currency']


class SaaSPaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaaSPayment
        fields = '__all__'


class SupportTicketSerializer(serializers.ModelSerializer):
    class Meta:
        model = SupportTicket
        fields = '__all__'
        read_only_fields = ['created_by']


class SupportAccessGrantSerializer(serializers.ModelSerializer):
    is_currently_valid = serializers.BooleanField(read_only=True)

    class Meta:
        model = SupportAccessGrant
        fields = '__all__'
        read_only_fields = ['operator', 'status', 'approved_by', 'revoked_at']


class CriticalApprovalRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = CriticalApprovalRequest
        fields = '__all__'
        read_only_fields = ['payload_hash', 'requested_by', 'approved_by', 'executed_at', 'status']


class PlatformAuditEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformAuditEvent
        fields = '__all__'


class PlatformAnnouncementSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformAnnouncement
        fields = '__all__'
        read_only_fields = ['status', 'published_at', 'created_by']


class BackupRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = BackupRun
        fields = '__all__'


class IntegrationConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = IntegrationConfig
        fields = '__all__'
        read_only_fields = ['last_health_status', 'last_tested_at']


class PrivacyRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = PrivacyRequest
        fields = '__all__'
        read_only_fields = ['handled_by']


class PlatformDashboardAPIView(APIView):
    """GET /api/v1/platform/dashboard/ — Indicateurs strictement agrégés (SA-01 / SA-14 / SA-T25)."""
    permission_classes = [IsPlatformOperator]

    def get(self, request):
        if not user_has_platform_permission(request.user, 'dashboard.read'):
            log_platform_audit(request.user, 'dashboard.read', scope='G', result='denied')
            return Response({'detail': 'Permission dashboard.read requise.'}, status=status.HTTP_403_FORBIDDEN)
        return Response(get_aggregated_school_metrics(), status=status.HTTP_200_OK)


def _flag(data, name, default):
    """Lire un oui/non : la chaîne « false » envoyée par un formulaire ne vaut pas oui."""
    return serializers.BooleanField().run_validation(data.get(name, default))


def _whole(data, name, default):
    return serializers.IntegerField(min_value=1, max_value=10 ** 15).run_validation(data.get(name, default))


def _school(pk):
    school = InstituteProfile.objects.filter(pk=pk).first() if str(pk).isdecimal() else None
    if not school:
        raise Http404
    return school


class PlatformTenantViewSet(viewsets.ViewSet):
    """Actions dédiées sur le cycle de vie des établissements (jamais de PATCH libre de statut)."""
    permission_classes = [HasPlatformKey]
    keys = {
        'list': 'tenant.list', 'create': 'tenant.create', 'suspend': 'tenant.suspend',
        'reactivate': 'tenant.reactivate', 'rotate_code': 'school_code.rotate', 'import_google_sheet': 'tenant.create',
    }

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
        data = body(request)
        name = str(data.get('name') or '').strip()
        if not name:
            return Response({'detail': 'Le nom est requis.'}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        try:
            inst, code_obj, created = create_tenant_idempotent(
                actor=request.user,
                name=name,
                motto=str(data.get('motto') or ''),
                custom_code=str(data.get('school_code') or ''),
                idempotency_key=data.get('idempotency_key') or request.headers.get('Idempotency-Key'),
            )
        except ValidationError as exc:
            raise Conflict(exc.messages[0])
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
        revoked = suspend_tenant(request.user, _school(pk), reason=str(body(request).get('reason', '')))
        return Response({'status': 'suspended', 'revoked_sessions': revoked})

    @action(detail=True, methods=['post'])
    def reactivate(self, request, pk=None):
        reactivate_tenant(request.user, _school(pk), reason=str(body(request).get('reason', '')))
        return Response({'status': 'active'})

    @action(detail=True, methods=['post'], url_path='codes/rotate')
    def rotate_code(self, request, pk=None):
        code_obj = rotate_school_code_atomic(request.user, _school(pk), reason=str(body(request).get('reason', '')))
        return Response({'access_code': code_obj.access_code, 'uuid': str(code_obj.internal_uuid)})

    @action(detail=False, methods=['post'], url_path='import-google-sheet')
    def import_google_sheet(self, request):
        data = body(request)
        return Response(import_schools_from_google_sheet(
            actor=request.user,
            url=str(data.get('sheet_url') or DEFAULT_GOOGLE_SHEET_CSV_URL).strip(),
            csv_text=data.get('csv_text'),  # optionnel pour tests/imports directs
            code_mode=data.get('code_mode') or 'official',
            default_active=_flag(data, 'default_active', True),
            update_existing=_flag(data, 'update_existing', True),
            drena_filter=str(data.get('drena_filter') or '').strip(),
            type_filter=str(data.get('type_filter') or '').strip(),
            limit=_whole(data, 'limit', None) if data.get('limit') else None,
            dry_run=_flag(data, 'dry_run', False),
        ))


class PlatformPermissionViewSet(ReadOnlyPlatformViewSet):
    queryset = PlatformPermission.objects.all()
    serializer_class = PlatformPermissionSerializer
    filterset_fields = ['module_code', 'scope']
    keys = {'list': 'rbac.catalog.read', 'retrieve': 'rbac.catalog.read'}


class PlatformRoleViewSet(PlatformViewSet):
    """Créer ou modifier un rôle revient à distribuer des droits : réservé au Super-admin."""
    queryset = PlatformRole.objects.prefetch_related('permissions')
    serializer_class = PlatformRoleSerializer
    keys = {'list': 'rbac.templates.read', 'retrieve': 'rbac.templates.read'}

    def perform_create(self, serializer):
        serializer.save(is_system=False)


class SchoolGroupViewSet(PlatformViewSet):
    queryset = SchoolGroup.objects.prefetch_related('institutes')
    serializer_class = SchoolGroupSerializer
    keys = {'list': 'group.read', 'retrieve': 'group.read', 'create': 'group.create', 'update': 'group.link_tenant'}


class CampusViewSet(PlatformViewSet):
    queryset = Campus.objects.all()
    serializer_class = CampusSerializer
    keys = {'list': 'campus.list', 'retrieve': 'campus.list', 'create': 'campus.create', 'update': 'campus.update'}


class SaaSPlanViewSet(PlatformViewSet):
    queryset = SaaSPlan.objects.all()
    serializer_class = SaaSPlanSerializer
    keys = {'list': 'plan.list', 'retrieve': 'plan.list', 'create': 'plan.create', 'update': 'plan.update'}


class SaaSPlanVersionViewSet(PlatformViewSet):
    queryset = SaaSPlanVersion.objects.select_related('plan')
    serializer_class = SaaSPlanVersionSerializer
    keys = SaaSPlanViewSet.keys

    def _may_publish(self, serializer):
        if serializer.validated_data.get('is_published') and not user_has_platform_permission(
                self.request.user, 'plan.publish'):
            raise PermissionDenied('Permission plan.publish requise.')

    def perform_create(self, serializer):
        self._may_publish(serializer)
        serializer.save()

    def perform_update(self, serializer):
        # Un prix publié a pu être signé : une nouvelle version le remplace, sans le réécrire.
        if serializer.instance.is_published or serializer.instance.subscriptions.exists():
            raise Conflict('Version publiée ou souscrite : créez une nouvelle version.')
        self._may_publish(serializer)
        serializer.save()


class SchoolSubscriptionViewSet(PlatformViewSet):
    queryset = SchoolSubscription.objects.select_related('institute', 'plan_version').all()
    serializer_class = SchoolSubscriptionSerializer
    filterset_fields = ['institute', 'status']
    keys = {'list': 'subscription.list', 'retrieve': 'subscription.read', 'create': 'subscription.create'}


class TenantFeatureEntitlementViewSet(PlatformViewSet):
    queryset = TenantFeatureEntitlement.objects.order_by('institute', 'module_key')
    serializer_class = TenantFeatureEntitlementSerializer
    filterset_fields = ['institute']
    keys = {'list': 'feature.list', 'retrieve': 'feature.read', 'create': 'feature.enable', 'update': 'feature.enable'}

    def perform_create(self, serializer):
        if not serializer.validated_data.get('is_enabled', True) and not user_has_platform_permission(
                self.request.user, 'feature.disable'):
            raise PermissionDenied('Permission feature.disable requise.')
        serializer.save(updated_by=self.request.user)

    perform_update = perform_create


class TenantQuotaViewSet(PlatformViewSet):
    queryset = TenantQuota.objects.order_by('institute')
    serializer_class = TenantQuotaSerializer
    filterset_fields = ['institute']
    keys = {'list': 'quota.read', 'retrieve': 'quota.read', 'create': 'quota.limit.update',
            'update': 'quota.limit.update'}


class SaaSInvoiceViewSet(PlatformViewSet):
    queryset = SaaSInvoice.objects.select_related('institute').all()
    serializer_class = SaaSInvoiceSerializer
    filterset_fields = ['institute', 'status']
    keys = {
        'list': 'saas_invoice.list', 'retrieve': 'saas_invoice.read', 'create': 'saas_invoice.create',
        'update': 'saas_invoice.create', 'issue': 'saas_invoice.issue', 'credit': 'saas_invoice.credit',
    }

    def perform_update(self, serializer):
        if serializer.instance.status != SaaSInvoice.STATUS_DRAFT:
            raise Conflict('Facture SaaS validée immuable : émettez un avoir.')
        serializer.save()

    def _locked(self):
        return SaaSInvoice.objects.select_for_update().get(pk=self.get_object().pk)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def issue(self, request, pk=None):
        inv = self._locked()
        if inv.status != SaaSInvoice.STATUS_DRAFT:
            raise Conflict('Facture déjà émise.')
        inv.status = SaaSInvoice.STATUS_ISSUED
        inv.issued_at = timezone.now()
        inv.save(update_fields=['status', 'issued_at'])
        return Response(self.get_serializer(inv).data)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def credit(self, request, pk=None):
        inv, data = self._locked(), body(request)
        if inv.status not in (SaaSInvoice.STATUS_ISSUED, SaaSInvoice.STATUS_PAID):
            raise Conflict('Un avoir porte sur une facture émise, et une seule fois.')
        amount = _whole(data, 'amount_xof', inv.amount_xof)
        if amount > inv.amount_xof:
            raise serializers.ValidationError({'amount_xof': 'L’avoir dépasse le montant de la facture.'})
        note = SaaSCreditNote.objects.create(
            invoice=inv, amount_xof=amount, reason=str(data.get('reason') or 'Avoir commercial'), issued_by=request.user,
        )
        inv.status = SaaSInvoice.STATUS_CREDITED
        inv.save(update_fields=['status'])
        return Response({'credit_number': note.credit_number, 'amount_xof': note.amount_xof})


class SaaSPaymentViewSet(ReadOnlyPlatformViewSet):
    """Un paiement naît uniquement d'une confirmation contrôlée ; il ne se saisit ni ne se corrige librement."""
    queryset = SaaSPayment.objects.select_related('invoice', 'institute').all()
    serializer_class = SaaSPaymentSerializer
    filterset_fields = ['institute', 'status']
    keys = {'list': 'saas_finance.report', 'retrieve': 'saas_finance.report', 'webhook': 'saas_payment.record'}

    @action(detail=False, methods=['post'])
    def webhook(self, request):
        """Confirmation saisie par un opérateur habilité. Aucun prestataire n'appelle encore cette adresse."""
        data = body(request)
        key, reference = (str(data.get(name) or '').strip() for name in ('idempotency_key', 'provider_reference'))
        if not key or not reference:
            raise serializers.ValidationError('Indiquez idempotency_key et provider_reference.')
        invoice = SaaSInvoice.objects.filter(pk=_whole(data, 'invoice_id', None)).first()
        if not invoice:
            return Response({'detail': 'Facture introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        known = SaaSPayment.objects.filter(idempotency_key=key).first()
        if known and known.invoice_id != invoice.pk:
            raise Conflict('Cette clé d’idempotence appartient à une autre facture.')
        if not known and invoice.status != SaaSInvoice.STATUS_ISSUED:
            raise Conflict('Seule une facture émise et non réglée peut être payée.')
        try:
            payment, created = process_saas_payment_webhook(
                invoice=invoice,
                amount_xof=_whole(data, 'amount_xof', None),
                provider_reference=reference,
                idempotency_key=key,
                signature_valid=_flag(data, 'signature_valid', True),
                actor=request.user,
            )
        except ValidationError as exc:
            return Response({'detail': exc.messages[0]}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        return Response({'id': payment.pk, 'status': payment.status, 'created': created})


class SupportTicketViewSet(PlatformViewSet):
    queryset = SupportTicket.objects.all()
    serializer_class = SupportTicketSerializer
    filterset_fields = ['institute', 'status', 'priority']
    keys = {'list': 'support.ticket.list', 'retrieve': 'support.ticket.list', 'create': 'support.ticket.create',
            'update': 'support.ticket.respond'}

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class SupportAccessGrantViewSet(PlatformViewSet):
    """L'opérateur demande un accès pour lui-même ; une autre personne l'accorde."""
    queryset = SupportAccessGrant.objects.all()
    serializer_class = SupportAccessGrantSerializer
    keys = {
        'list': 'support.ticket.list', 'retrieve': 'support.ticket.list', 'create': 'support.grant.request',
        'approve': 'support.grant.approve', 'revoke': 'support.grant.revoke',
    }

    def perform_create(self, serializer):
        serializer.save(operator=self.request.user)

    def perform_update(self, serializer):
        if serializer.instance.status != SupportAccessGrant.STATUS_REQUESTED:
            raise Conflict('Cette demande a déjà fait l’objet d’une décision.')
        serializer.save()

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        grant = self.get_object()
        if grant.operator_id == request.user.pk:
            raise PermissionDenied('Une autre personne doit accorder votre demande.')
        if grant.status != SupportAccessGrant.STATUS_REQUESTED or grant.expires_at < timezone.now():
            raise Conflict('Demande déjà traitée ou expirée.')
        grant.status, grant.approved_by = SupportAccessGrant.STATUS_APPROVED, request.user
        grant.save(update_fields=['status', 'approved_by'])
        log_platform_audit(request.user, 'support.grant.approve', scope='X', institute=grant.institute, grant_id=grant.pk)
        return Response(self.get_serializer(grant).data)

    @action(detail=True, methods=['post'])
    def revoke(self, request, pk=None):
        grant = self.get_object()
        grant.status = SupportAccessGrant.STATUS_REVOKED
        grant.revoked_at = timezone.now()
        grant.save(update_fields=['status', 'revoked_at'])
        log_platform_audit(request.user, 'support.grant.revoke', scope='E', institute=grant.institute, grant_id=grant.pk)
        return Response({'status': 'revoked'})


class CriticalApprovalRequestViewSet(PlatformViewSet):
    """Une demande déposée ne se modifie plus : l'approbateur se prononce sur le texte exact."""
    http_method_names = ['get', 'post', 'head', 'options']
    queryset = CriticalApprovalRequest.objects.all()
    serializer_class = CriticalApprovalRequestSerializer
    keys = {'list': 'approval.list', 'retrieve': 'approval.list', 'create': 'approval.create',
            'approve': 'approval.accept', 'execute': 'approval.execute'}

    def perform_create(self, serializer):
        serializer.save(requested_by=self.request.user)

    def _apply(self, request, service):
        req = self.get_object()
        try:
            req = service(request.user, req)
        except ValidationError as exc:
            raise Conflict(exc.messages[0])
        return Response(self.get_serializer(req).data)

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        return self._apply(request, approve_critical_request)

    @action(detail=True, methods=['post'])
    def execute(self, request, pk=None):
        return self._apply(request, execute_critical_request)


class PlatformAuditEventViewSet(ReadOnlyPlatformViewSet):
    """SA-T27 : Strictement en lecture seule — aucune édition/suppression possible via API."""
    queryset = PlatformAuditEvent.objects.select_related('actor', 'institute').all()
    serializer_class = PlatformAuditEventSerializer
    filterset_fields = ['action', 'scope', 'result', 'institute']
    keys = {'list': 'audit.list', 'retrieve': 'audit.event.read'}


class PlatformAnnouncementViewSet(PlatformViewSet):
    queryset = PlatformAnnouncement.objects.all()
    serializer_class = PlatformAnnouncementSerializer
    keys = {
        'list': 'announcement.list', 'retrieve': 'announcement.list', 'create': 'announcement.create',
        'update': 'announcement.update', 'publish': 'announcement.publish', 'withdraw': 'announcement.withdraw',
    }

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        if serializer.instance.status != 'draft':
            raise Conflict('Seul un brouillon peut être modifié.')
        serializer.save()

    def _move(self, before, after, **values):
        item = self.get_object()
        if item.status != before:
            raise Conflict('Le statut de l’annonce ne permet pas cette action.')
        PlatformAnnouncement.objects.filter(pk=item.pk).update(status=after, **values)
        log_platform_audit(self.request.user, f'announcement.{self.action}', scope='G', metadata={'title': item.title})
        return Response({'status': after})

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        return self._move('draft', 'published', published_at=timezone.now())

    @action(detail=True, methods=['post'])
    def withdraw(self, request, pk=None):
        return self._move('published', 'withdrawn')


class BackupRunViewSet(ReadOnlyPlatformViewSet):
    """Lecture seule : déclarer une sauvegarde « vérifiée » par une simple requête n'en crée aucune."""
    queryset = BackupRun.objects.all()
    serializer_class = BackupRunSerializer
    keys = {'list': 'backup.list', 'retrieve': 'backup.list'}


class IntegrationConfigViewSet(PlatformViewSet):
    queryset = IntegrationConfig.objects.all()
    serializer_class = IntegrationConfigSerializer
    keys = {
        'list': 'integration.list', 'retrieve': 'integration.config.read', 'create': 'integration.config.update',
        'update': 'integration.config.update', 'test_health': 'integration.health.test',
    }

    @action(detail=True, methods=['post'])
    def test_health(self, request, pk=None):
        cfg = self.get_object()
        return Response(test_integration_health(cfg))


class PrivacyRequestViewSet(PlatformViewSet):
    queryset = PrivacyRequest.objects.all()
    serializer_class = PrivacyRequestSerializer
    filterset_fields = ['institute', 'status']
    keys = {'list': 'privacy.request.list', 'retrieve': 'privacy.request.list', 'create': 'privacy.request.route',
            'update': 'privacy.request.verify'}

    def perform_update(self, serializer):
        serializer.save(handled_by=self.request.user)
