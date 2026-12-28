"""La mise en production n'applique que les migrations listées dans `vercel_build.TARGETS`."""
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase

from vercel_build import TARGETS

# Dernières migrations posées à la création de la base, avant cette liste.
INITIAL = {
    'academics': '0019_subject_subject_template', 'articles': '0025_alter_article_slug',
    'notices': '0007_alter_notice_id_alter_noticedocument_id_and_more',
    'payments': '0004_alter_ssladmissionpaymentverfication_id_and_more', 'platform_admin': '0001_initial',
    'teachers': '0006_teacher_institute',
    # Libellés seulement : aucune table ne change et aucune migration n'en dépend.
    'accounts': '0022_alter_user_approval_status_alter_user_requested_role',
}


class ProductionMigrationTests(SimpleTestCase):
    def setUp(self):
        self.graph = MigrationLoader(None).graph
        self.ours = {config.label for config in apps.get_app_configs()
                     if Path(config.path).is_relative_to(settings.BASE_DIR / 'django_school_management')}

    def test_last_migration_of_each_app_is_deployed(self):
        listed = set(TARGETS)
        for app, name in self.graph.leaf_nodes():
            if app in self.ours:
                self.assertTrue((app, name) in listed or INITIAL.get(app) == name, f'{app}.{name} absente de TARGETS')

    def test_dependencies_come_first(self):
        done = set()
        first = {}
        for app, name in TARGETS:
            first.setdefault(app, name)
        for target in TARGETS:
            for app, name in self.graph.forwards_plan(target):
                if app in first and name >= first[app] and (app, name) != target:
                    self.assertIn((app, name), done, f'{app}.{name} doit précéder {target}')
            done.add(target)
