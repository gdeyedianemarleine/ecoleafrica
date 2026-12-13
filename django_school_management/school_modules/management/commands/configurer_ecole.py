from argparse import ArgumentParser
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from ...configuration import PolicyForm
from ...workspace import workspace


class Command(BaseCommand):
    help = "Applique la configuration de l’école principale d’un compte habilité."

    def add_arguments(self, parser: ArgumentParser):
        parser.add_argument('--utilisateur', required=True)
        parser.add_argument('--ecole', required=True, type=int)
        for key in PolicyForm.Meta.fields:
            parser.add_argument('--' + key.replace('_', '-'))

    def handle(self, **options):
        user = get_user_model().objects.filter(username=options['utilisateur'], is_active=True).first()
        if not user or user.institute_id != options['ecole']:
            raise CommandError('Compte ou établissement invalide.')
        space = workspace(SimpleNamespace(user=user, session={}))
        if not space.configure or (space.permissions and not space.permissions.can_edit):
            raise CommandError('Droits de configuration nécessaires.')
        data = {key: options[key] if options[key] is not None else getattr(space.policy, key)
                for key in PolicyForm.Meta.fields}
        form = PolicyForm(data, instance=space.policy)
        if not form.is_valid():
            raise CommandError(form.errors.as_text())
        form.instance.updated_by = user
        form.save()
        self.stdout.write(self.style.SUCCESS(f'Configuration enregistrée pour {space.school.name}.'))
