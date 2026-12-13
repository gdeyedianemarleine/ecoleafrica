"""Portraits persistants dans la base privée, accessibles par la vue authentifiée."""
from uuid import UUID, uuid4

from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.urls import reverse

from .models import PrivatePortrait
from django_school_management.school_modules.photo_upload import portrait


class SchoolStorage(FileSystemStorage):
    logos = 'institute/identite/'

    def _logos(self, name):
        from django_school_management.school_modules.models import SchoolConfiguration
        return SchoolConfiguration.objects.filter(logo_key=name)

    prefix = 'students/applicant/'
    private = prefix + 'private/'

    def _save(self, name, content):
        if not name.startswith(self.prefix):
            return super()._save(name, content)
        content.seek(0)
        normalized = portrait(content, '')
        key = self.private + uuid4().hex + '.jpg'
        PrivatePortrait.objects.create(name=key, image=normalized.read())
        return key

    def _open(self, name, mode='rb'):
        if name.startswith(self.logos):
            data = self._logos(name).values_list('logo_png', flat=True).first()
            if not data or mode != 'rb':
                raise FileNotFoundError(name)
            return ContentFile(bytes(data), name=name)
        if not name.startswith(self.private):
            return super()._open(name, mode)
        if mode != 'rb':
            raise ValueError('Lecture binaire uniquement.')
        try:
            return ContentFile(bytes(PrivatePortrait.objects.get(pk=name).image), name=name)
        except PrivatePortrait.DoesNotExist:
            raise FileNotFoundError(name) from None

    def url(self, name):
        if name.startswith(self.logos):
            return reverse('logo_ecole', args=[UUID(name[len(self.logos):-4])])
        if name.startswith(self.private):
            return reverse('school_modules:portrait', args=[UUID(name[len(self.private):-4])])
        return super().url(name)

    def exists(self, name):
        if name.startswith(self.logos):
            return self._logos(name).exists()
        if name.startswith(self.private):
            return PrivatePortrait.objects.filter(pk=name).exists()
        return super().exists(name)

    def delete(self, name):
        if name.startswith(self.logos):
            return
        if name.startswith(self.private):
            PrivatePortrait.objects.filter(pk=name).delete()
        else:
            super().delete(name)

    def size(self, name):
        if name.startswith((self.private, self.logos)):
            with self.open(name) as image:
                return image.size
        return super().size(name)
