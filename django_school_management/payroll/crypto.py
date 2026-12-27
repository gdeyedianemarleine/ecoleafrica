"""Chiffrement des coordonnées bancaires, des identités et des pièces jointes.

La clé provient de PAYROLL_ENCRYPTION_KEYS (liste séparée par des virgules, la première
sert à chiffrer) puis, à défaut, de SECRET_KEY.
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings


class DecryptionError(Exception):
    pass


def _box():
    keys = [k.strip() for k in getattr(settings, 'PAYROLL_ENCRYPTION_KEYS', '').split(',') if k.strip()]
    keys.append(settings.SECRET_KEY)
    return MultiFernet([
        Fernet(base64.urlsafe_b64encode(hashlib.sha256(b'ecole-paie:' + key.encode()).digest())) for key in keys
    ])


def encrypt(value):
    return _box().encrypt(value.encode()).decode() if value else ''


def decrypt(token):
    if not token:
        return ''
    try:
        return _box().decrypt(token.encode()).decode()
    except InvalidToken:
        raise DecryptionError('Donnée chiffrée illisible. Vérifiez PAYROLL_ENCRYPTION_KEYS.') from None


def encrypt_bytes(value):
    return _box().encrypt(value)


def decrypt_bytes(token):
    try:
        return _box().decrypt(bytes(token))
    except InvalidToken:
        raise DecryptionError('Pièce chiffrée illisible. Vérifiez PAYROLL_ENCRYPTION_KEYS.') from None


def mask(value):
    return '•••• ' + value[-4:] if len(value) > 4 else '••••' if value else ''
