from datetime import date

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone

from ..rights import capabilities


def page(request, template, **context):
    return render(request, f'payroll/{template}.html', {'caps': capabilities(request), **context})


def month_of(request, name='mois'):
    raw = request.POST.get(name) or request.GET.get(name) or ''
    if not raw:
        return timezone.localdate().replace(day=1)
    try:
        year, month = raw.split('-')[:2]
        value = date(int(year), int(month), 1)
        if not 2000 <= value.year <= 2100:
            raise ValueError
        return value
    except (ValueError, OverflowError):
        raise Http404('Mois incorrect') from None


def day_of(request, name='date'):
    raw = request.POST.get(name)
    if not raw:
        return timezone.localdate()
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValidationError('Date incorrecte.') from None


def attempt(request, success, action, *args, **kwargs):
    """Exécute une action métier et traduit un refus en message lisible."""
    try:
        result = action(*args, request=request, **kwargs)
    except ValidationError as error:
        for text in error.messages:
            messages.error(request, text)
        return None
    except PermissionDenied as error:
        if not str(error):
            raise
        messages.error(request, str(error))
        return None
    except IntegrityError:
        messages.error(request, 'Cette opération a déjà été enregistrée. Actualisez la page.')
        return None
    messages.success(request, success)
    return result if result is not None else True


def form_errors(request, form):
    for name, errors in form.errors.items():
        label = form.fields[name].label if name in form.fields else ''
        for error in errors:
            messages.error(request, f'{label} : {error}' if label else error)


def back(request, name, *args, **query):
    response = redirect(name, *args)
    if query:
        fragment = query.pop('ancre', '')
        response['Location'] += ('?' + '&'.join(f'{k}={v}' for k, v in query.items()) if query else '') + (
            '#' + fragment if fragment else '')
    return response
