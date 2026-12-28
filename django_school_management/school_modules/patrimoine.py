"""Patrimoine de l'école : bâtiments, salles, équipements et inventaire."""
from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Q, QuerySet, Sum
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.institute.models import InstituteProfile
from .models import TimetableSlot
from .patrimoine_models import Asset, Building, Condition, Room, room_key
from .planning import selected
from .planning_salles import used_rooms
from .services import export_tabular_response
from .workspace import workspace


class SchoolModelForm(forms.ModelForm):
    """Les listes ne proposent que les bâtiments et salles de l'école active."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, model in (('building', Building), ('room', Room)):
            if name in self.fields:
                self.fields[name].queryset = model.objects.filter(institute=self.instance.institute)
                self.fields[name].empty_label = 'Non précisé'


class BuildingForm(SchoolModelForm):
    class Meta:
        model = Building
        fields = ['name', 'condition', 'note']


class RoomForm(SchoolModelForm):
    class Meta:
        model = Room
        fields = ['name', 'building', 'kind', 'capacity', 'condition', 'note']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.before = self.instance.name

    def lessons(self):
        """Cours qui utilisent la salle sous son ancien nom."""
        key = room_key(self.before)
        school = TimetableSlot.objects.filter(department__institute=self.instance.institute).exclude(room='')
        return [pk for pk, name in school.values_list('pk', 'room') if key and room_key(name) == key]

    def clean_name(self):
        name = ' '.join(self.cleaned_data['name'].split())
        if self.instance.pk and room_key(name) != room_key(self.before) and room_key(name) in used_rooms(
                self.instance.institute):
            raise ValidationError(f'« {name} » figure déjà dans l’emploi du temps. Choisissez un autre nom.')
        return name

    def save(self, commit=True):
        lessons = self.lessons() if self.instance.pk else []
        room = super().save(commit)
        if lessons and room.name != self.before:
            # Seul le libellé change : aucune nouvelle réservation, donc aucun nouveau conflit.
            QuerySet(TimetableSlot).filter(pk__in=lessons).update(room=room.name)
        return room


class AssetForm(SchoolModelForm):
    class Meta:
        model = Asset
        fields = ['name', 'quantity', 'condition', 'room', 'acquired_on', 'unit_value', 'note']
        widgets = {'acquired_on': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})}

    def clean_acquired_on(self):
        day = self.cleaned_data['acquired_on']
        if day and day > timezone.localdate():
            raise ValidationError('La date d’acquisition ne peut pas être future.')
        return day


class RetireForm(forms.Form):
    quantity = forms.IntegerField(label='Quantité réformée', min_value=1)
    retired_on = forms.DateField(label='Date', widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    reason = forms.CharField(label='Motif', max_length=200)

    def __init__(self, *args, asset, **kwargs):
        super().__init__(*args, initial={'quantity': asset.quantity, 'retired_on': timezone.localdate()}, **kwargs)
        self.asset = asset
        self.fields['quantity'].widget.attrs['max'] = asset.quantity

    def clean(self):
        data = super().clean()
        if (data.get('quantity') or 0) > self.asset.quantity:
            self.add_error('quantity', f'Il reste {self.asset.quantity} unité(s) sur cette ligne.')
        day = data.get('retired_on')
        if day and day > timezone.localdate():
            self.add_error('retired_on', 'La date de réforme ne peut pas être future.')
        elif day and self.asset.acquired_on and day < self.asset.acquired_on:
            self.add_error('retired_on', 'La réforme ne peut pas précéder l’acquisition.')
        return data

    def save(self, user):
        asset, data = self.asset, self.cleaned_data
        rest = asset.quantity - data['quantity']
        if rest:
            # Réforme partielle : les unités restantes gardent leur ligne, les autres sont tracées à part.
            Asset.objects.filter(pk=asset.pk).update(quantity=rest)
            asset.pk, asset._state.adding = None, True
        asset.quantity = data['quantity']
        asset.retired_on, asset.retired_reason, asset.retired_by = data['retired_on'], data['reason'], user
        asset.save()


def shown(value):
    return f'{value:%d/%m/%Y}' if isinstance(value, date) else value


def _open(request):
    space = workspace(request)
    if not space.patrimoine:
        raise PermissionDenied
    return space


def _export(space, name, headers, rows):
    if not space.can_export:
        raise PermissionDenied
    return export_tabular_response(name, headers, [[shown(value) for value in row] for row in rows])


def _save(request, space, records, form_class, route):
    """Ajout ou modification d'une fiche de l'école. Renvoie une réponse, ou le contexte du formulaire."""
    action = request.POST.get('action')
    if action not in (None, 'add_item', 'edit_item'):
        raise PermissionDenied
    key = request.POST.get('item') if action == 'edit_item' else (None if action else request.GET.get('modifier'))
    item = selected(records, key) if key or action == 'edit_item' else None
    can_save = space.can_edit if item else space.can_create
    if action and not can_save:
        raise PermissionDenied
    form = form_class(request.POST if action else None, instance=item or records.model(institute=space.school))
    if action and form.is_valid():
        saved = form.save()
        messages.success(request, f'« {saved.name} » enregistré.')
        if isinstance(saved, Room) and saved.condition == Condition.OUT:
            count = len(RoomForm(instance=saved).lessons())
            if count:
                messages.warning(request, f'{count} cours utilisent encore cette salle. Déplacez-les.')
        return redirect(route)
    return {'form': form, 'editing': item if can_save else None, 'can_save': can_save,
            'open_form': bool(action or item)}


def page(view):
    """Accès, puis verrou de l'école pour toute écriture."""
    @login_required
    @never_cache
    @require_http_methods(['GET', 'POST'])
    def wrapped(request):
        space = _open(request)
        with transaction.atomic():
            if request.method == 'POST':
                InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
            return view(request, space)
    return wrapped


@page
def buildings(request, space):
    records = Building.objects.filter(institute=space.school)
    if 'export' in request.GET:
        return _export(space, 'batiments', ['Bâtiment', 'Salles', 'État', 'Observation'], (
            (b.name, b.total, b.get_condition_display(), b.note)
            for b in records.annotate(total=Count('rooms')).order_by('name')))
    state = _save(request, space, records, BuildingForm, 'school_modules:patrimoine_batiments')
    if not isinstance(state, dict):
        return state
    return render(request, 'school_modules/patrimoine.html', {
        **state, 'space': space, 'kind': 'batiments', 'title': 'Bâtiments', 'one': 'un bâtiment',
        'items': records.annotate(total=Count('rooms')).order_by('name'),
    })


@page
def rooms(request, space):
    records = Room.objects.filter(institute=space.school)
    used = used_rooms(space.school)
    missing = {key: name for key, name in used.items() if key not in set(records.values_list('key', flat=True))}
    if request.POST.get('action') == 'add_known':
        if not space.can_create:
            raise PermissionDenied
        for name in missing.values():
            Room.objects.create(institute=space.school, name=name)
        messages.success(request, f'{len(missing)} salle(s) reprise(s) de l’emploi du temps. Complétez leur capacité.')
        return redirect('school_modules:patrimoine_salles')
    listed = records.select_related('building').annotate(
        items=Count('assets', filter=Q(assets__retired_on=None)))
    if 'export' in request.GET:
        return _export(space, 'salles', ['Salle', 'Bâtiment', 'Type', 'Capacité', 'État', 'Observation'], (
            (r.name, r.building.name if r.building else '', r.get_kind_display(), r.capacity,
             r.get_condition_display(), r.note) for r in listed))
    state = _save(request, space, records, RoomForm, 'school_modules:patrimoine_salles')
    if not isinstance(state, dict):
        return state
    return render(request, 'school_modules/patrimoine.html', {
        **state, 'space': space, 'kind': 'salles', 'title': 'Salles', 'one': 'une salle', 'items': listed,
        'missing': missing.values(), 'places': records.filter(kind=Room.Kind.CLASSROOM).aggregate(n=Sum('capacity'))['n'],
    })


@page
def assets(request, space):
    records = Asset.objects.filter(institute=space.school)
    active = records.filter(retired_on=None)
    route = 'school_modules:patrimoine_equipements'
    retiring, retire_form = None, None
    if request.POST.get('action') == 'retire':
        if not space.can_edit:
            raise PermissionDenied
        retiring = selected(active, request.POST.get('item'))
        retire_form = RetireForm(request.POST, asset=retiring)
        if retire_form.is_valid():
            retire_form.save(request.user)
            messages.success(request, f'Réforme de « {retiring.name} » enregistrée. La ligne reste dans l’inventaire.')
            return redirect(route)
    elif request.GET.get('reformer') and space.can_edit:
        retiring = selected(active, request.GET['reformer'])
        retire_form = RetireForm(asset=retiring)

    view = request.GET.get('etat', '')
    listed = records.exclude(retired_on=None) if view == 'reformes' else records if view == 'tous' else active
    school_rooms = Room.objects.filter(institute=space.school)
    room = selected(school_rooms, request.GET['salle']) if request.GET.get('salle') else None
    if room:
        listed = listed.filter(room=room)
    query = request.GET.get('q', '').strip()[:100]
    if query:
        listed = listed.filter(name__icontains=query)
    listed = listed.select_related('room__building', 'retired_by')
    if 'export' in request.GET:
        return _export(space, 'inventaire', [
            'Désignation', 'Quantité', 'État', 'Bâtiment', 'Salle', 'Date d’acquisition', 'Valeur unitaire (FCFA)',
            'Valeur totale (FCFA)', 'Observation', 'Date de réforme', 'Motif de réforme', 'Réformé par',
        ], [(
            a.name, a.quantity, a.get_condition_display(),
            a.room.building.name if a.room and a.room.building else '', a.room.name if a.room else '',
            a.acquired_on, a.unit_value, a.total_value, a.note, a.retired_on, a.retired_reason,
            (a.retired_by.get_full_name() or a.retired_by.username) if a.retired_by else '',
        ) for a in listed])
    if retiring:
        state = {'form': AssetForm(instance=Asset(institute=space.school)), 'can_save': space.can_create}
    else:
        state = _save(request, space, active, AssetForm, route)
    if not isinstance(state, dict):
        return state
    params = request.GET.copy()
    for name in ('page', 'modifier', 'reformer'):
        params.pop(name, None)
    totals = listed.aggregate(units=Sum('quantity'), value=Sum(F('quantity') * F('unit_value')))
    return render(request, 'school_modules/patrimoine.html', {
        **state, 'space': space, 'kind': 'equipements', 'title': 'Équipements et inventaire', 'one': 'un équipement',
        'items': Paginator(listed, 50).get_page(request.GET.get('page')), 'totals': totals,
        'unpriced': listed.filter(unit_value=None).count(),
        'rooms': school_rooms, 'room': room, 'query': query, 'view': view, 'params': params.urlencode(),
        'retiring': retiring, 'retire_form': retire_form,
    })
