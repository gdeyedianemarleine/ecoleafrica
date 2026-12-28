import json
from argparse import ArgumentParser, SUPPRESS
from pathlib import Path
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from ...configuration import PolicyForm
from ...school_setup import SchoolForm, LEVELS
from ...workspace import SESSION_SCHOOL_ID_KEY, workspace


class Command(BaseCommand):
    help = "Applique la configuration de l’école sélectionnée d’un compte habilité."

    def add_arguments(self, parser: ArgumentParser):
        parser.add_argument('--utilisateur', required=True)
        parser.add_argument('--ecole', required=True, type=int)
        parser.add_argument('--fichier', type=Path, help='Fichier de configuration JSON en français')
        parser.add_argument('--simuler', action='store_true', help='Vérifier sans enregistrer')
        for key in PolicyForm.Meta.fields:
            parser.add_argument('--' + key.replace('_', '-'), help=SUPPRESS)

    def handle(self, **options):
        user = get_user_model().objects.filter(username=options['utilisateur'], is_active=True).first()
        if not user:
            raise CommandError('Compte ou établissement invalide.')
        space = workspace(SimpleNamespace(user=user, session={SESSION_SCHOOL_ID_KEY: options['ecole']}))
        if not space.school or space.school.pk != options['ecole'] or not space.configure or (space.permissions and not space.permissions.can_edit):
            raise CommandError('Droits de configuration nécessaires.')
        if options['fichier']:
            if any(options[k] is not None for k in PolicyForm.Meta.fields):
                raise CommandError('Utilisez uniquement le fichier pour la configuration complète.')
            try:
                return self.configure(space, Path(options['fichier']), options['simuler'])
            except (OSError, ValueError, TypeError, ValidationError, IntegrityError) as error:
                raise CommandError('Impossible de lire ou appliquer la configuration. Vérifiez les valeurs et le logo.') from error
        if not any(options[k] is not None for k in PolicyForm.Meta.fields):
            raise CommandError('Indiquez le fichier de configuration avec --fichier.')
        data = {key: options[key] if options[key] is not None else getattr(space.policy, key)
                for key in PolicyForm.Meta.fields}
        form = PolicyForm(data, instance=space.policy)
        if not form.is_valid():
            raise CommandError(form.errors.as_text())
        if options['simuler']:
            self.stdout.write('Configuration valide. Aucune modification.')
            return
        form.instance.updated_by = user
        form.save()
        self.stdout.write(self.style.SUCCESS(f'Configuration enregistrée pour {space.school.name}.'))

    def configure(self, space, path, simulate):
        raw = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(raw, dict) or not raw:
            raise CommandError('Objet JSON non vide attendu.')
        initial = SchoolForm(space)
        data = {key: initial[key].value() for key in initial.fields if key != 'logo'}
        files = {}
        logo = raw.pop('logo', None)
        if logo:
            name = path.parent / logo
            if name.stat().st_size > 2097152:
                raise CommandError('Le logo dépasse 2 Mo.')
            files['logo'] = SimpleUploadedFile(name.name, name.read_bytes())
        if 'classes' in raw:
            counts = raw.pop('classes')
            if not isinstance(counts, dict) or set(counts) - set(LEVELS):
                raise CommandError('Vérifiez les noms des niveaux dans « classes ».')
            self.stdout.write('Clé « classes » ignorée : les classes s’ouvrent à l’inscription des élèves.')
        if 'enseignement' in raw and 'types_enseignement' not in raw:
            data['types_enseignement'] = []
        for key, value in raw.items():
            if key not in data:
                raise CommandError(f'Champ inconnu : {key}')
            if key in ('niveaux_programme', 'types_enseignement'):
                if not isinstance(value, list):
                    raise CommandError(f'Liste attendue pour {key}.')
            elif isinstance(value, (list, dict, bool)):
                raise CommandError(f'Valeur incorrecte pour {key}.')
            data[key] = value
        form = SchoolForm(space, data, files)
        if not form.is_valid():
            raise CommandError(form.errors.as_text())
        if simulate:
            self.stdout.write('Configuration valide. Aucune modification.')
        else:
            form.apply()
            self.stdout.write(self.style.SUCCESS('École configurée.'))
