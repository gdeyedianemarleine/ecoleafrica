"""
Initialise de manière idempotente :
- Les 240 permissions atomiques Super-Admin SaaS (SA-01-01 .. SA-24-10)
- Les 10 sous-rôles SaaS recommandés
- L'attribution du rôle Propriétaire plateforme aux superusers existants (ex: Lebest)
- Les connecteurs techniques par défaut à l'état `not_configured` (sans fausses données)
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from django_school_management.platform_admin.catalog import PERMISSIONS_240, SAAS_SUBROLES
from django_school_management.platform_admin.models import (
    IntegrationConfig,
    OperatorRoleAssignment,
    PlatformPermission,
    PlatformRole,
)

User = get_user_model()

ROLE_PREFIX_MAP = {
    'platform_owner': None,  # Toutes les 240 permissions
    'tenant_manager': ('dashboard.', 'tenant.', 'group.', 'campus.', 'school_code.', 'identity.admin.'),
    'commercial_manager': ('dashboard.', 'plan.', 'subscription.', 'feature.', 'quota.', 'report.subscriptions'),
    'billing_manager': ('dashboard.revenue', 'saas_invoice.', 'saas_payment.', 'saas_finance.', 'report.saas_revenue'),
    'support_l1': ('support.ticket.', 'dashboard.read', 'system.health'),
    'support_l2': ('support.', 'dashboard.read', 'system.health', 'system.logs.read'),
    'ops_engineer': ('backup.', 'migration.', 'system.', 'integration.'),
    'security_officer': ('auth.', 'audit.', 'security', 'platform_user.review', 'report.security'),
    'auditor': ('audit.list', 'audit.event.read', 'audit.security.read', 'audit.privilege.read', 'audit.finance.read', 'audit.integrity.verify'),
    'approver': ('approval.', 'emergency.'),
}


class Command(BaseCommand):
    help = "Initialise le catalogue des 240 permissions Super-Admin SaaS et les 10 sous-rôles."

    def handle(self, *args, **options):
        perm_objs = {}
        created_perms = 0
        for sa_id, mod_code, key, scope, desc in PERMISSIONS_240:
            obj, created = PlatformPermission.objects.update_or_create(
                sa_id=sa_id,
                defaults={
                    'module_code': mod_code,
                    'key': key,
                    'scope': scope,
                    'description': desc,
                },
            )
            perm_objs[key] = obj
            if created:
                created_perms += 1

        created_roles = 0
        owner_role = None
        for code, name, desc in SAAS_SUBROLES:
            role, created = PlatformRole.objects.update_or_create(
                code=code,
                defaults={'name': name, 'description': desc, 'is_system': True},
            )
            if created:
                created_roles += 1
            prefixes = ROLE_PREFIX_MAP.get(code)
            if prefixes is None:
                role.permissions.set(perm_objs.values())
            else:
                matched = [p for k, p in perm_objs.items() if any(k.startswith(px) for px in prefixes)]
                role.permissions.set(matched)
            if code == 'platform_owner':
                owner_role = role

        # Rattacher automatiquement les superusers existants au rôle Propriétaire plateforme
        if owner_role:
            for su in User.objects.filter(is_superuser=True, is_active=True):
                OperatorRoleAssignment.objects.get_or_create(
                    user=su, role=owner_role, defaults={'is_active': True}
                )

        # Connecteurs par défaut explicitement "not_configured" (jamais de succès fictif)
        for name, cat in (
            ('Paiement SaaS (Mobile Money / Stripe)', 'payment'),
            ('Passerelle SMS Plateforme', 'sms'),
            ('Serveur Email SMTP', 'email'),
            ('Stockage Fichiers Privé', 'storage'),
        ):
            IntegrationConfig.objects.get_or_create(
                name=name,
                defaults={'category': cat, 'is_configured': False, 'last_health_status': 'not_configured'},
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"Catalogue Super-Admin SaaS synchronisé : {len(perm_objs)} permissions (+{created_perms}), "
                f"{len(SAAS_SUBROLES)} sous-rôles (+{created_roles})."
            )
        )
