"""
Tests d'acceptation Super-Admin SaaS (SA-T01 à SA-T30) + Tableau de bord Enseignant.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import SchoolAccessCode

from .models import (
    BackupRun,
    CriticalApprovalRequest,
    IntegrationConfig,
    PlatformAuditEvent,
    PlatformPermission,
    PlatformRole,
    SaaSCreditNote,
    SaaSInvoice,
    SaaSPayment,
    SaaSPlan,
    SaaSPlanVersion,
    SchoolSubscription,
    SupportAccessGrant,
    TenantFeatureEntitlement,
    TenantQuota,
)
from .services import (
    approve_critical_request,
    check_tenant_quota,
    create_tenant_idempotent,
    disable_platform_operator,
    execute_critical_request,
    get_aggregated_school_metrics,
    get_confirmed_saas_revenue,
    is_tenant_module_enabled,
    process_saas_payment_webhook,
    reactivate_tenant,
    rotate_school_code_atomic,
    suspend_tenant,
    test_integration_health,
    verify_support_grant,
)

User = get_user_model()


class SuperAdminSaaSAcceptanceTests(TestCase):
    def setUp(self):
        self.password = "SuperPass#2026!"
        self.su1 = User.objects.create_superuser(
            username="owner1", email="owner1@epa.ci", password=self.password
        )
        self.su2 = User.objects.create_superuser(
            username="approver2", email="approver2@epa.ci", password=self.password
        )
        self.teacher = User.objects.create_user(
            username="prof_demo",
            email="prof@epa.ci",
            password=self.password,
            requested_role="teacher",
            approval_status="a",
            is_active=True,
        )
        call_command("seed_platform_catalog")

    def test_dashboard_reserved_codes_and_active_dates(self):
        from datetime import timedelta
        from django.utils import timezone
        inst, code, _ = create_tenant_idempotent(self.su1, name="École test", custom_code="0456")
        code.status = 'suspended'
        code.save()
        self.assertEqual(get_aggregated_school_metrics()['codes_capacity']['used'], 1)
        plan = SaaSPlan.objects.create(code="dashboard", name="Test")
        version = SaaSPlanVersion.objects.create(plan=plan, version_number=1, price_xof=10000)
        today = timezone.localdate()
        for offset in (-2, 0, 1):
            day = today + timedelta(days=offset)
            SchoolSubscription.objects.create(institute=inst, plan_version=version, status='active',
                                              starts_at=day, ends_at=day)
        self.client.force_login(self.su1)
        self.assertEqual(self.client.get('/platform/').context['active_subs_count'], 1)

    def test_catalog_has_240_permissions_and_10_subroles(self):
        self.assertEqual(PlatformPermission.objects.count(), 240)
        self.assertEqual(PlatformRole.objects.count(), 10)

    # SA-T01, SA-T02, SA-T03 : Code 0837, collision, création idempotente
    def test_sa_t01_t02_t03_code_0837_and_idempotent_tenant_creation(self):
        inst, code_obj, created = create_tenant_idempotent(
            self.su1, name="Lycée 0837", custom_code="0837", idempotency_key="idem-001"
        )
        self.assertTrue(created)
        self.assertEqual(code_obj.access_code, "0837")
        self.assertEqual(len(code_obj.access_code), 4)

        # Collision explicite refusée
        with self.assertRaises(ValidationError):
            create_tenant_idempotent(self.su1, name="Autre École", custom_code="0837")

        # Rejeu avec même clé idempotente -> aucune duplication
        inst2, _, created2 = create_tenant_idempotent(
            self.su1, name="Lycée 0837", idempotency_key="idem-001"
        )
        self.assertFalse(created2)
        self.assertEqual(inst.pk, inst2.pk)

    # SA-T06, SA-T07, SA-T08 : Rotation code, suspension, réactivation sans perte
    def test_sa_t06_t07_t08_rotate_suspend_reactivate(self):
        inst, code_obj, _ = create_tenant_idempotent(self.su1, name="École Alpha", custom_code="0101")
        orig_uuid = code_obj.internal_uuid
        rotated = rotate_school_code_atomic(self.su1, inst, reason="Rotation annuelle")
        self.assertEqual(rotated.internal_uuid, orig_uuid)
        self.assertNotEqual(rotated.access_code, "0101")

        suspend_tenant(self.su1, inst, reason="Impayé")
        inst.refresh_from_db()
        self.assertFalse(inst.active)

        reactivate_tenant(self.su1, inst, reason="Régularisé")
        inst.refresh_from_db()
        self.assertTrue(inst.active)

    # SA-T09 : Dernier Super-admin tente de se désactiver sans successeur
    def test_sa_t09_cannot_disable_last_superuser(self):
        # Désactiver su2 est autorisé tant que su1 reste actif
        disable_platform_operator(self.su1, self.su2, reason="Départ")
        self.su2.refresh_from_db()
        self.assertFalse(self.su2.is_active)
        # Désactiver su1 (le dernier actif) DOIT échouer
        with self.assertRaises(PermissionDenied):
            disable_platform_operator(self.su1, self.su1, reason="Test")

    # SA-T10, SA-T11, SA-T12, SA-T13 : Support grant borné, expiré, lecture seule
    def test_sa_t10_to_t13_support_grants_enforced(self):
        inst_a, _, _ = create_tenant_idempotent(self.su1, name="École A")
        inst_b, _, _ = create_tenant_idempotent(self.su1, name="École B")

        # SA-T10 : Sans grant -> refus
        with self.assertRaises(PermissionDenied):
            verify_support_grant(self.su1, inst_a, "student", resource_id="1")

        # Grant limité à inst_a, objet "1", lecture seule
        grant = SupportAccessGrant.objects.create(
            institute=inst_a,
            operator=self.su1,
            resource_type="student",
            resource_id="1",
            read_only=True,
            reason="Diagnostic",
            status=SupportAccessGrant.STATUS_APPROVED,
            approved_by=self.su2,
            expires_at=timezone.now() + timedelta(hours=1),
        )
        # Autorisé en lecture sur inst_a, objet "1"
        self.assertEqual(verify_support_grant(self.su1, inst_a, "student", resource_id="1").pk, grant.pk)

        # SA-T11 : Refus sur tenant B ou objet "2"
        with self.assertRaises(PermissionDenied):
            verify_support_grant(self.su1, inst_b, "student", resource_id="1")
        with self.assertRaises(PermissionDenied):
            verify_support_grant(self.su1, inst_a, "student", resource_id="2")

        # SA-T13 : Écriture refusée en lecture seule + audit
        with self.assertRaises(PermissionDenied):
            verify_support_grant(self.su1, inst_a, "student", resource_id="1", require_write=True)

        # SA-T12 : Grant expiré -> refus
        grant.expires_at = timezone.now() - timedelta(minutes=5)
        grant.save(update_fields=["expires_at"])
        with self.assertRaises(PermissionDenied):
            verify_support_grant(self.su1, inst_a, "student", resource_id="1")

    # SA-T14, SA-T15, SA-T16 : Double contrôle, payload altéré, rejeu interdit
    def test_sa_t14_t15_t16_critical_approvals(self):
        inst, _, _ = create_tenant_idempotent(self.su1, name="École Crit")
        req = CriticalApprovalRequest.objects.create(
            permission_key="tenant.suspend",
            institute=inst,
            target_type="tenant",
            target_id=str(inst.pk),
            payload={"action": "suspend"},
            reason="Incident",
            requested_by=self.su1,
        )
        # SA-T14 : Auto-approbation refusée
        with self.assertRaises(PermissionDenied):
            approve_critical_request(self.su1, req)

        # Approbation par un second approbateur
        approve_critical_request(self.su2, req)

        # SA-T15 : Modification du payload après approbation -> invalidé
        req.payload = {"action": "purge"}
        req.save(update_fields=["payload"])
        with self.assertRaises(ValidationError):
            execute_critical_request(self.su2, req)

        # Nouvelle demande propre -> exécution unique, rejeu interdit (SA-T16)
        req2 = CriticalApprovalRequest.objects.create(
            permission_key="tenant.suspend",
            institute=inst,
            target_type="tenant",
            target_id=str(inst.pk),
            payload={"action": "suspend"},
            reason="Incident confirmé",
            requested_by=self.su1,
        )
        approve_critical_request(self.su2, req2)
        execute_critical_request(self.su2, req2)
        with self.assertRaises(ValidationError):
            execute_critical_request(self.su2, req2)

    # SA-T17, SA-T18, SA-T19 : Plans versionnés, quotas, désactivation module
    def test_sa_t17_t18_t19_plans_quotas_and_feature_entitlements(self):
        inst, _, _ = create_tenant_idempotent(self.su1, name="École Commerciale")
        plan = SaaSPlan.objects.create(code="starter", name="Starter")
        v1 = SaaSPlanVersion.objects.create(plan=plan, version_number=1, price_xof=100000, max_students=100, is_published=True)
        sub = SchoolSubscription.objects.create(institute=inst, plan_version=v1, status=SchoolSubscription.STATUS_ACTIVE)
        # SA-T17 : Nouvelle version v2 ne modifie pas le prix historique v1 signé
        SaaSPlanVersion.objects.create(plan=plan, version_number=2, price_xof=150000, max_students=100, is_published=True)
        sub.refresh_from_db()
        self.assertEqual(sub.plan_version.price_xof, 100000)

        # SA-T18 : Quota dépassé bloqué
        TenantQuota.objects.update_or_create(institute=inst, defaults={"max_students": 50})
        with self.assertRaises(ValidationError):
            check_tenant_quota(inst, resource="students", current_count=50, delta=1)

        # SA-T19 : Désactivation d'un module
        TenantFeatureEntitlement.objects.create(institute=inst, module_key="sms", is_enabled=False)
        self.assertFalse(is_tenant_module_enabled(inst, "sms"))
        self.assertTrue(is_tenant_module_enabled(inst, "notes"))

    # SA-T20, SA-T21, SA-T22, SA-T23 : Facturation SaaS, webhooks, immutabilité facture
    def test_sa_t20_to_t23_saas_finance_and_webhooks(self):
        inst, _, _ = create_tenant_idempotent(self.su1, name="École Facture")
        inv = SaaSInvoice.objects.create(
            institute=inst, amount_xof=200000, status=SaaSInvoice.STATUS_ISSUED, issued_at=timezone.now()
        )
        # SA-T23 : Facture validée immuable
        inv.amount_xof = 50000
        with self.assertRaises(ValidationError):
            inv.save()
        inv.refresh_from_db()

        # SA-T20 : Paiement en attente non comptabilisé dans les recettes confirmées
        SaaSPayment.objects.create(
            invoice=inv,
            institute=inst,
            amount_xof=200000,
            provider_reference="REF-PEND-1",
            idempotency_key="IDEM-PEND-1",
            status=SaaSPayment.STATUS_PENDING,
        )
        self.assertEqual(get_confirmed_saas_revenue(), 0)

        # SA-T22 : Signature invalide ou montant erroné refusés
        with self.assertRaises(PermissionDenied):
            process_saas_payment_webhook(inv, 200000, "REF-BADSIG", "IDEM-BADSIG", signature_valid=False)
        with self.assertRaises(ValidationError):
            process_saas_payment_webhook(inv, 100000, "REF-BADAMT", "IDEM-BADAMT", signature_valid=True)

        # SA-T21 : Webhook idempotent (1 seule confirmation)
        p1, created1 = process_saas_payment_webhook(inv, 200000, "REF-OK-1", "IDEM-OK-1", signature_valid=True)
        p2, created2 = process_saas_payment_webhook(inv, 200000, "REF-OK-1", "IDEM-OK-1", signature_valid=True)
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(p1.pk, p2.pk)
        self.assertEqual(get_confirmed_saas_revenue(), 200000)

        # Avoir autorisé sur facture validée
        note = SaaSCreditNote.objects.create(invoice=inv, amount_xof=200000, reason="Geste commercial", issued_by=self.su1)
        self.assertTrue(note.credit_number.startswith("AV-"))

    # SA-T25, SA-T27, SA-T29 : Agrégats anonymes, audit immuable, connecteur non configuré
    def test_sa_t25_t27_t29_metrics_audit_and_integrations(self):
        # SA-T25 : Aucune donnée nominative élève ni mot de passe dans les stats
        metrics = get_aggregated_school_metrics()
        self.assertIn("population_aggregate", metrics)
        self.assertNotIn("students", metrics["population_aggregate"])

        # SA-T27 : Audit append-only (modification et suppression interdites)
        ev = PlatformAuditEvent.objects.create(actor=self.su1, action="test.audit", scope="G", result="allowed")
        ev.reason = "Modifié"
        with self.assertRaises(ValidationError):
            ev.save()
        with self.assertRaises(ValidationError):
            ev.delete()

        # SA-T29 : Connecteur non configuré -> statut explicite not_configured
        cfg = IntegrationConfig.objects.filter(is_configured=False).first()
        res = test_integration_health(cfg)
        self.assertEqual(res["status"], "not_configured")
        self.assertFalse(res["healthy"])

    # API /api/v1/platform/ + UI /platform/ + Tableau de bord Enseignant EcoleMedia
    def test_platform_ui_api_and_teacher_dashboard_rights(self):
        # Super-admin accède à /platform/ et /api/v1/platform/dashboard/
        c_su = Client()
        c_su.force_login(self.su1)
        self.assertEqual(c_su.get(reverse("platform_admin:console")).status_code, 200)
        self.assertEqual(c_su.get(reverse("platform_admin:console_section", args=["rbac"])).status_code, 200)
        r_api = c_su.get("/api/v1/platform/dashboard/")
        self.assertEqual(r_api.status_code, 200)
        self.assertIn("saas_finance", r_api.json())

        # Enseignant accède à son Tableau de bord Enseignant EcoleMedia, mais est BLOQUÉ sur /platform/ et /api/v1/platform/
        c_prof = Client()
        c_prof.force_login(self.teacher)
        r_prof = c_prof.get(reverse("school_modules:teacher_dashboard_ecolemedia"))
        self.assertEqual(r_prof.status_code, 200)
        self.assertContains(r_prof, "ESPACE PROFESSEUR")

        r_blocked_ui = c_prof.get(reverse("platform_admin:console"))
        self.assertEqual(r_blocked_ui.status_code, 302)
        r_blocked_api = c_prof.get("/api/v1/platform/dashboard/")
        self.assertEqual(r_blocked_api.status_code, 403)
