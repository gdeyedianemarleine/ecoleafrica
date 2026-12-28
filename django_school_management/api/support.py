"""Comportements communs à toute l'API : erreurs, filtres, pagination et accès à la documentation."""
from collections.abc import Mapping

from django import forms
from django.core.exceptions import ValidationError as ModelError
from django.db import DataError, IntegrityError
from django.db.models import ForeignKey, OneToOneField, ProtectedError
from django.http import Http404
from django_filters import rest_framework as filters
from rest_framework import permissions, status
from rest_framework.exceptions import APIException, ParseError, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.views import exception_handler

LARGEST_ID = 2 ** 63 - 1


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'Cet élément est lié à d’autres données ou existe déjà.'
    default_code = 'conflict'


def handle(exc, context):
    """Une saisie refusée par un modèle ou par la base reste une erreur du client, jamais une erreur 500."""
    if isinstance(exc, ModelError):
        exc = ValidationError(exc.message_dict if hasattr(exc, 'error_dict') else exc.messages)
    elif isinstance(exc, (ProtectedError, IntegrityError)):
        exc = Conflict()
    elif isinstance(exc, (OverflowError, DataError)):
        keys = (str(value) for value in (context.get('kwargs') or {}).values())
        unknown = any(key.isdecimal() and int(key) > LARGEST_ID for key in keys)
        exc = Http404() if unknown else ValidationError('Valeur hors limites.')
    return exception_handler(exc, context)


def body(request):
    """Corps de la requête, refusé proprement s'il ne s'agit pas d'un objet JSON ou d'un formulaire."""
    if not isinstance(request.data, Mapping):
        raise ParseError('Un objet JSON est attendu.')
    return request.data


class Pagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class IdField(forms.IntegerField):
    def __init__(self, **kwargs):
        super().__init__(**{**kwargs, 'min_value': 1, 'max_value': LARGEST_ID})


class IdFilter(filters.NumberFilter):
    field_class = IdField

    def get_max_validator(self):
        return None


class SchoolFilterSet(filters.FilterSet):
    """Filtrer les relations par numéro : une liste de choix révélerait les données des autres écoles."""
    FILTER_DEFAULTS = {
        **filters.FilterSet.FILTER_DEFAULTS,
        ForeignKey: {'filter_class': IdFilter},
        OneToOneField: {'filter_class': IdFilter},
    }


class SchoolFilterBackend(filters.DjangoFilterBackend):
    filterset_base = SchoolFilterSet


class CanReadDocs(permissions.BasePermission):
    """La description complète de l'API est réservée à la direction d'une école et à la plateforme."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        from django_school_management.platform_admin.api_permissions import is_operator
        from django_school_management.school_modules.workspace import workspace
        return is_operator(user) or bool(workspace(request).school and workspace(request).management)
