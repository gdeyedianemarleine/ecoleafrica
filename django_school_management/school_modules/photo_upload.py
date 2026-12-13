"""Validation et normalisation des photos de dossier et des captures webcam."""
from base64 import b64decode
from binascii import Error
from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps


def portrait(upload, capture):
    limit = 5 * 1024 * 1024
    try:
        if upload:
            if upload.size > limit:
                raise ValueError
            raw = upload.read(limit + 1)
        else:
            prefix, data = capture.split(',', 1)
            if prefix not in ('data:image/jpeg;base64', 'data:image/png;base64') or len(data) > 7 * 1024**2:
                raise ValueError
            raw = b64decode(data, validate=True)
        if len(raw) > limit:
            raise ValueError
        with Image.open(BytesIO(raw), formats=['JPEG', 'PNG']) as source:
            if source.width * source.height > 16000000 or getattr(source, 'is_animated', False):
                raise ValueError
            image = ImageOps.exif_transpose(source).convert('RGB')
            image.thumbnail((1200, 1200))
            result = BytesIO()
            image.save(result, 'JPEG', quality=90)
            return ContentFile(result.getvalue())
    except (ValueError, OSError, SyntaxError, Error, Image.DecompressionBombError) as exc:
        raise ValidationError('Sélectionnez une photo JPEG ou PNG de 5 Mo et 16 mégapixels maximum.') from exc
