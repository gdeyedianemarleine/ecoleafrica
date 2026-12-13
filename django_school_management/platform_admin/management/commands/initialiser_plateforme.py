"""Initialiser une seule fois le compte de plateforme, avec un mot de passe déjà haché."""
import base64
import os
import re

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.db import connection, transaction
from django.db.models import Q

from ...services import log_platform_audit


class Command(BaseCommand):
    help = "Créer uniquement le premier Super-Admin à partir de deux variables privées."

    @transaction.atomic
    def handle(self, **options):
        User = get_user_model()
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_xact_lock(724364, 811904)')
        if User.objects.filter(is_superuser=True).exists():
            self.stdout.write('Super-Admin déjà présent. Aucun changement.')
            return
        email = os.environ.get('ECOLE_INITIAL_ADMIN_EMAIL', '').strip()
        username = 'admin_plateforme'
        try:
            validate_email(email)
            encoded = base64.b64decode(os.environ.get('ECOLE_INITIAL_ADMIN_HASH', ''), validate=True).decode('ascii')
            if len(email) > 254 or not re.fullmatch(
                r'pbkdf2_sha256\$[1-9][0-9]{5,6}\$[a-zA-Z0-9]{20,32}\$[a-zA-Z0-9+/]{43}=', encoded
            ):
                raise ValueError
        except (ValidationError, ValueError):
            raise CommandError('Vérifiez les deux variables privées d’initialisation.') from None
        if User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email) |
                               Q(username__iexact=username) | Q(email__iexact=username)).exists():
            raise CommandError('Identifiant déjà utilisé. Aucun compte existant ne sera modifié.')
        admin = User.objects.create_superuser(username=username, email=email, password=None,
                                               approval_status='a', is_active=True)
        admin.password = encoded
        admin.save(update_fields=['password'])
        log_platform_audit(admin, 'platform.bootstrap')
        self.stdout.write('Initialisation terminée. Retirez les variables ECOLE_INITIAL_ADMIN_* de Vercel.')
