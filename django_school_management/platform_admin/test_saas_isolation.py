"""
Tests de séparation stricte entre la Console Super-Admin SaaS (/platform/)
et les espaces écoles (/dashboard/), ainsi que toutes les opérations SaaS
(création d'écoles, codes 4 chiffres, activation de comptes, paiements d'abonnements, API & SMS).
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from django_school_management.institute.models import InstituteProfile
from django_school_management.platform_admin.models import (
    IntegrationConfig,
    SaaSInvoice,
    SaaSPayment,
    SaaSPlan,
    SaaSPlanVersion,
    SchoolSubscription,
)
from django_school_management.school_modules.models import SchoolAccessCode

User = get_user_model()


class SuperAdminSaaSIsolationTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser(
            username='lebest_saas',
            email='lebest@ecoleproafrica.com',
            password='SuperPassword123!',
        )
        self.school = InstituteProfile.objects.create(
            name='Collège Pilote Test',
            school_code='4812',
            active=True,
            created_by=self.superadmin,
        )
        SchoolAccessCode.objects.create(
            institute=self.school,
            access_code='4812',
            status=SchoolAccessCode.STATUS_ACTIVE,
            created_by=self.superadmin,
        )
        self.school_user = User.objects.create_user(
            username='prof_ecole',
            email='prof@college.ci',
            password='UserPass123!',
            is_active=True,
        )
        self.school_user.institute = self.school
        self.school_user.approval_status = 'a'
        self.school_user.save()

    def test_anonymous_dashboards_use_their_own_login(self):
        for page, login in [('index_view', 'account_login'), ('parents:home', 'parents:login'),
                            ('platform_admin:console', 'super_admin_portal')]:
            with self.subTest(page=page):
                target = reverse(page)
                self.assertRedirects(self.client.get(target), reverse(login) + '?next=' + target)

    def test_superadmin_login_redirects_to_platform_and_unbinds_school(self):
        # Simuler un ancien rattachement accidentel à une école
        self.superadmin.institute = self.school
        self.superadmin.save(update_fields=['institute'])

        resp = self.client.post(
            reverse('super_admin_portal'),
            {'identifier': 'lebest_saas', 'password': 'SuperPassword123!'},
        )
        self.assertRedirects(resp, reverse('platform_admin:console'))
        self.superadmin.refresh_from_db()
        self.assertIsNone(self.superadmin.institute)

    def test_superadmin_visiting_school_dashboard_redirects_to_saas_console(self):
        self.client.force_login(self.superadmin)
        resp = self.client.get(reverse('index_view'))
        self.assertRedirects(resp, reverse('platform_admin:console'))
        self.superadmin.refresh_from_db()
        self.assertIsNone(self.superadmin.institute)

    def test_school_user_cannot_access_platform_console(self):
        self.client.force_login(self.school_user)
        resp = self.client.get(reverse('platform_admin:console'))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('index_view'))

    def test_all_12_saas_console_sections_render_standalone_layout(self):
        self.client.force_login(self.superadmin)
        for sec in (
            'dashboard', 'tenants', 'codes', 'accounts', 'plans', 'finance',
            'integrations', 'rbac', 'support', 'approvals', 'audit', 'system',
        ):
            with self.subTest(section=sec):
                resp = self.client.get(reverse('platform_admin:console_section', args=[sec]))
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, 'CONSOLE SUPER-ADMIN SAAS')
                self.assertNotContains(resp, 'Saisie des Notes')

    def test_mobile_school_list_preserves_labels_and_actions(self):
        self.client.force_login(self.superadmin)
        response = self.client.get(reverse('platform_admin:console_section', args=['tenants']))
        self.assertContains(response, 'platform-mobile.css')
        for label in ('Établissement', 'Code Étab. (MENA)', "Code d'accès (4 ch.)", 'Statut'):
            self.assertContains(response, f'data-label="{label}"')
        self.assertContains(response, 'value="suspend_tenant"')
        self.assertContains(response, 'aria-controls="saasSidebar"')

    def test_full_saas_workflows_school_code_account_payment_sms_api(self):
        self.client.force_login(self.superadmin)

        # 1. Création d'une nouvelle école avec génération de code unique 4 chiffres
        r1 = self.client.post(
            reverse('platform_admin:console_section', args=['tenants']),
            {'action': 'create_tenant', 'name': 'Lycée Excellence Cocody', 'country': 'CI'},
        )
        self.assertEqual(r1.status_code, 302)
        new_school = InstituteProfile.objects.get(name='Lycée Excellence Cocody')
        self.assertEqual(len(new_school.school_code), 4)
        self.assertTrue(SchoolAccessCode.objects.filter(institute=new_school).exists())

        # 2. Rotation du code d'accès
        old_code = new_school.school_code
        self.client.post(
            reverse('platform_admin:console_section', args=['codes']),
            {'action': 'rotate_code', 'institute_id': new_school.pk},
        )
        new_school.refresh_from_db()
        self.assertNotEqual(new_school.school_code, old_code)

        # 3. Création & désactivation / réactivation d'un compte administrateur d'école
        self.client.post(
            reverse('platform_admin:console_section', args=['accounts']),
            {
                'action': 'create_school_admin',
                'institute_id': new_school.pk,
                'username': 'dir_cocody',
                'email': 'dir@cocody.ci',
                'password': 'DirPassword123!',
                'role': 'admin',
            },
        )
        dir_user = User.objects.get(username='dir_cocody')
        self.assertTrue(dir_user.is_active)
        self.assertEqual(dir_user.institute_id, new_school.pk)

        self.client.post(
            reverse('platform_admin:console_section', args=['accounts']),
            {'action': 'deactivate_account', 'user_id': dir_user.pk},
        )
        dir_user.refresh_from_db()
        self.assertFalse(dir_user.is_active)

        self.client.post(
            reverse('platform_admin:console_section', args=['accounts']),
            {'action': 'activate_account', 'user_id': dir_user.pk},
        )
        dir_user.refresh_from_db()
        self.assertTrue(dir_user.is_active)

        # 4. Abonnement + Facture + Paiement d'abonnement SaaS
        plan = SaaSPlan.objects.create(code='pro', name='Offre Pro')
        pv = SaaSPlanVersion.objects.create(plan=plan, version_number=1, price_xof=100000, max_students=1200)
        sub = SchoolSubscription.objects.create(institute=new_school, plan_version=pv, status=SchoolSubscription.STATUS_TRIAL)
        inv = SaaSInvoice.objects.create(institute=new_school, subscription=sub, amount_xof=100000, status=SaaSInvoice.STATUS_ISSUED)

        self.client.post(
            reverse('platform_admin:console_section', args=['finance']),
            {
                'action': 'record_saas_payment',
                'invoice_id': inv.pk,
                'provider': 'mobile_money',
                'provider_reference': 'OM-2026-999',
            },
        )
        inv.refresh_from_db()
        sub.refresh_from_db()
        self.assertEqual(inv.status, SaaSInvoice.STATUS_PAID)
        self.assertEqual(sub.status, SchoolSubscription.STATUS_ACTIVE)
        self.assertTrue(SaaSPayment.objects.filter(provider_reference='OM-2026-999', status=SaaSPayment.STATUS_CONFIRMED).exists())

        # 5. Intégration API SMS
        self.client.post(
            reverse('platform_admin:console_section', args=['integrations']),
            {
                'action': 'upsert_integration',
                'category': 'sms',
                'name': 'Orange SMS API CI',
                'environment': 'production',
                'endpoint_url': 'https://api.orange.com/smsmessaging/v1/outbound',
                'is_configured': 'on',
            },
        )
        cfg = IntegrationConfig.objects.get(name='Orange SMS API CI')
        self.assertEqual(cfg.category, 'sms')
        self.assertTrue(cfg.is_configured)

    def test_google_sheet_csv_import_idempotent_filtering_and_ssrf_guard(self):
        from django.core.exceptions import ValidationError
        from django_school_management.platform_admin.services_import import (
            import_schools_from_google_sheet,
            normalize_google_sheet_csv_url,
        )

        # Anti-SSRF : bloquer une URL non-Google Sheets
        with self.assertRaises(ValidationError):
            normalize_google_sheet_csv_url('http://127.0.0.1:8000/secret.csv')

        sample_csv = (
            "DRENA,COMMUNE,CODE ETAB.,ETABLISSEMENT,TYPE ETAB.\n"
            "ABENGOUROU,ABENGOUROU,000190,COLLEGE CATHOLIQUE KIRMANN ABENGOUROU,PRIVE\n"
            "ABENGOUROU,AGNIBILEKROU,000195,COLLEGE MODERNE NANAN BOA KOUASSI III,PUBLIC\n"
            "ABIDJAN 1,COCODY,000210,LYCEE SAINTE MARIE COCODY,PUBLIC\n"
        )

        # 1. Dry-run preview avec filtre DRENA
        prev = import_schools_from_google_sheet(
            actor=self.superadmin,
            csv_text=sample_csv,
            drena_filter='ABENGOUROU',
            dry_run=True,
        )
        self.assertEqual(prev['total_csv_rows'], 3)
        self.assertEqual(prev['matched_count'], 2)

        # 2. Import réel : le code d'accès 4 chiffres est DISTINCT du Code Étab. MENA
        rep1 = import_schools_from_google_sheet(
            actor=self.superadmin,
            csv_text=sample_csv,
            default_active=True,
        )
        self.assertEqual(rep1['created_count'], 3)
        self.assertEqual(rep1['updated_count'], 0)
        kirmann = InstituteProfile.objects.get(name='COLLEGE CATHOLIQUE KIRMANN ABENGOUROU')
        self.assertEqual(len(kirmann.school_code), 4)
        self.assertTrue(kirmann.school_code.isdigit())
        self.assertNotEqual(kirmann.school_code, '000190')
        self.assertIn('Code MENA: 000190', kirmann.description)
        self.assertIn('DRENA ABENGOUROU', kirmann.motto)
        self.assertTrue(
            SchoolAccessCode.objects.filter(institute=kirmann, access_code=kirmann.school_code).exists()
        )
        codes = list(InstituteProfile.objects.filter(description__contains='Code MENA').values_list('school_code', flat=True))
        self.assertEqual(len(codes), len(set(codes)))

        # 3. Ré-importation idempotente (détection par Code MENA) -> 0 doublon créé
        rep2 = import_schools_from_google_sheet(
            actor=self.superadmin,
            csv_text=sample_csv,
        )
        self.assertEqual(rep2['created_count'], 0)
        self.assertEqual(rep2['skipped_count'], 3)

        # 3b. Normalisation d'un ancien import qui utilisait le Code Étab. (6 chiffres) comme code d'accès
        from django_school_management.platform_admin.services_import import normalize_all_access_codes_to_4_digits
        legacy = InstituteProfile.objects.create(
            name='ANCIEN IMPORT 6 CHIFFRES', school_code='000999',
            description='Code MENA: 000999 | DRENA: N/A | Commune: N/A | Type: PRIVE',
        )
        SchoolAccessCode.objects.create(institute=legacy, access_code='000999')
        fixed = normalize_all_access_codes_to_4_digits(self.superadmin)
        self.assertGreaterEqual(fixed, 1)
        legacy.refresh_from_db()
        self.assertEqual(len(legacy.school_code), 4)
        self.assertEqual(SchoolAccessCode.objects.get(institute=legacy).access_code, legacy.school_code)
        self.assertIn('Code MENA: 000999', legacy.description)

        # 4. Endpoint REST API /api/v1/platform/tenants/import-google-sheet/
        self.client.force_login(self.superadmin)
        api_resp = self.client.post(
            '/api/v1/platform/tenants/import-google-sheet/',
            {'csv_text': sample_csv, 'dry_run': True},
            content_type='application/json',
        )
        self.assertEqual(api_resp.status_code, 200)
        self.assertEqual(api_resp.json()['matched_count'], 3)
