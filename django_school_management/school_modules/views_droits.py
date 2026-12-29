"""« Rôles et droits » : ce que chaque rôle peut faire dans l'école, puis les exceptions par personne."""
from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .classes_ecole import decouper, libelle, par_ordre
from .droits import ACTION_LABELS, person_space, role_space
from .models import AccessRight, AccessRightLog, Department, StaffAccess, UserMenuPermission, UserModulePermission
from .role_policy import (
    ACTIONS, DESCRIPTIONS, MENUS, SCOPED_ROLES, STAFF_ROLES, actions_of, canonical, extensible, in_profile, module_names,
)
from .views_rights import ROLE_LABELS, members, protected
from .workspace import management_required

# Ordre du tableau, du quotidien aux réglages.
GROUPS = (
    ('Élèves', 'inscription notes communication emploi_du_temps photos statistiques recherche'),
    ('Documents', 'impressions fiches_examens controle_desps exports_excel'),
    ('Finances', 'comptabilite caisse payroll sms'),
    ('Personnel', 'personnel profs staff_time'),
    ('Réglages', 'parametrage etablissement trimestres coefficients dates_profs historique_connexions autres_actions'),
)


class AccessForm(forms.Form):
    ends_on = forms.DateField(label='Dernier jour d’accès à l’école', required=False,
                              widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    levels = forms.MultipleChoiceField(label='Niveaux entiers', required=False, widget=forms.CheckboxSelectMultiple)
    departments = forms.ModelMultipleChoiceField(label='Classes précises', queryset=None, required=False,
                                                 widget=forms.CheckboxSelectMultiple)

    def __init__(self, *args, school, access, **kwargs):
        super().__init__(*args, **kwargs)
        self.access = access
        self.fields['departments'].queryset = par_ordre(Department.objects.filter(institute=school))
        self.fields['departments'].label_from_instance = lambda item: libelle(item.name)
        levels = list(dict.fromkeys(decouper(item.name)[0] for item in self.fields['departments'].queryset))
        # Un niveau sans classe ouverte reste visible s'il était déjà choisi.
        levels += [level for level in (access.levels if access else []) if level not in levels]
        self.fields['levels'].choices = [(level, level) for level in levels]

    def clean_ends_on(self):
        day = self.cleaned_data['ends_on']
        # Une date passée déjà enregistrée peut rester ; pour couper un accès maintenant, on désactive le compte.
        if day and day < timezone.localdate() and day != (self.access.ends_on if self.access else None):
            raise forms.ValidationError('Choisissez aujourd’hui ou une date à venir.')
        return day


def log(request, summary, role='', user=None):
    AccessRightLog.objects.create(institute=request.space.school, author=request.user, role=role, user=user,
                                  summary=summary, ip_address=request.META.get('REMOTE_ADDR', '')[:45])


def cells(role, current, lock):
    """Tableau modules × actions. `lock(module, action)` : motif d'une case non modifiable."""
    groups = []
    labels = dict(MENUS, **module_names(role))
    # Une école primaire n'a ni trimestres ni coefficients : ses réglages éventuels restent intacts.
    absent = () if current.offre.trimestres else ('trimestres', 'coefficients')
    for title, keys in GROUPS:
        rows = []
        for module in keys.split():
            if module in absent:
                continue
            # La paie se retire ici, mais s'accorde seulement par une habilitation de paie.
            if not in_profile(role, module) and not extensible(role, module):
                continue
            allowed = actions_of(module, role) if module != 'payroll' else ('view',)
            row = [dict(action=action, label=label, shown=action in allowed, checked=current.can(module, action),
                        locked=lock(module, action), name=f'{module}:{action}') for action, label in ACTIONS]
            rows.append(dict(module=module, label=labels[module], cells=row, extra=not in_profile(role, module)))
        if rows:
            groups.append((title, rows))
    return groups


def save_table(request, role, habitual, table, user=None, ends_on=None):
    """N'enregistrer que les écarts avec les droits habituels ; un écart annulé supprime la ligne."""
    space = request.space
    checked = set(request.POST.getlist('droits'))
    owner = dict(institute=space.school, role='' if user else role, user=user)
    old = {(row.module, row.action): row for row in AccessRight.objects.select_for_update().filter(**owner)}
    changes = []
    for _, rows in table:
        for row in rows:
            module = row['module']
            opened = f'{module}:view' in checked
            for cell in row['cells']:
                action, key = cell['action'], (module, cell['action'])
                if not cell['shown'] or cell['locked']:
                    continue
                # Module fermé : seul « Voir » compte, les autres actions reprennent leur valeur habituelle.
                usual = habitual.can(module, action)
                want = cell['name'] in checked if opened or action == 'view' else usual
                saved = old.pop(key, None)
                if want == usual:
                    if saved:
                        saved.delete()
                        changes.append(f'{row["label"]} : {cell["label"].lower()}, retour au droit habituel')
                    continue
                day = ends_on if want else None
                if saved and (saved.granted, saved.ends_on) == (want, day):
                    continue
                AccessRight.objects.update_or_create(**owner, module=module, action=action, defaults=dict(
                    granted=want, ends_on=day, updated_by=request.user))
                until = f' jusqu’au {day:%d/%m/%Y}' if day else ''
                changes.append(f'{row["label"]} : {cell["label"].lower()} {"autorisé" if want else "refusé"}{until}')
    if changes:
        log(request, ' ; '.join(changes), role='' if user else role, user=user)
    return changes


def legacy_limited(school, users):
    """Comptes encore limités par les anciens réglages (profil du compte ou droits par menu)."""
    following = StaffAccess.objects.filter(institute=school, follow_role=True).values('user_id')
    denied = UserMenuPermission.objects.filter(institute=school, granted=False).values('user_id')
    return users.filter(Q(pk__in=denied) | (
        Q(pk__in=UserModulePermission.objects.values('user_id')) & ~Q(pk__in=following)))


def follow_role(request, user):
    """Lever les anciennes limites dans cette école : le profil du compte y est ignoré, les refus par menu sont levés."""
    UserMenuPermission.objects.filter(institute=request.space.school, user=user, granted=False).update(granted=True)
    StaffAccess.objects.update_or_create(
        institute=request.space.school, user=user, defaults=dict(follow_role=True, updated_by=request.user))


def staff(school):
    """Agents de l'école avec leur rôle ici ; ni la direction, ni les élèves et parents."""
    roles, users = members(school)
    found = [(user, canonical(roles.get(user.pk, user.requested_role))) for user in users]
    return roles, users, [(user, role) for user, role in found if role in STAFF_ROLES]


def _target(request, users, roles, raw):
    if not str(raw).isdecimal() or len(str(raw)) > 18:
        raise PermissionDenied
    user = get_object_or_404(users, pk=int(raw))
    role = canonical(roles.get(user.pk, user.requested_role))
    # Ni soi-même, ni la direction : personne n'augmente ses propres droits, et la direction garde les siens.
    if protected(request.user, user, roles):
        raise PermissionDenied('Les droits de la direction et votre propre compte ne se modifient pas ici.')
    if role not in STAFF_ROLES:
        raise PermissionDenied('Ce compte n’a pas de rôle d’agent dans cette école.')
    return user, role


def _back(**params):
    from urllib.parse import urlencode
    return redirect(reverse('school_modules:roles_droits') + '?' + urlencode(params))


def role_rows(school, role):
    return list(AccessRight.objects.filter(institute=school, role=role, user=None))


def role_table(school, role):
    current = role_space(school, role, role_rows(school, role))
    usual = role_space(school, role)

    def lock(module, action):
        if action == 'export' and 'exports_excel' in usual.denied and not extensible(role, 'exports_excel'):
            return 'Aucun export pour ce rôle'
        return ''
    return usual, current, cells(role, current, lock)


def person_table(school, user, role):
    current = person_space(school, user)
    usual = person_space(school, user, own=False)
    model = role_space(school, role, role_rows(school, role))
    old = set(UserMenuPermission.objects.filter(
        user=user, granted=False, institute=school).values_list('menu_item', flat=True))
    platform = set(UserMenuPermission.objects.filter(
        user=user, granted=False, institute=None).values_list('menu_item', flat=True))

    def lock(module, action):
        if module == 'payroll' and not usual.can('payroll'):
            return 'S’accorde par une habilitation de paie'
        if (module, action) in model.settings.refused or (module, 'view') in model.settings.refused:
            return 'Refusé à tout le rôle'
        if module in platform:
            return 'Refusé par la plateforme'
        if module in old:
            return 'Ancien refus : utilisez « Revenir aux droits du rôle »'
        if action == 'export' and 'exports_excel' in model.denied:
            return 'Aucun export pour ce rôle'
        return ''
    table = cells(role, current, lock)
    differences = []
    for _, rows in table:
        for row in rows:
            for cell in row['cells']:
                cell['changed'] = cell['shown'] and cell['checked'] != model.can(row['module'], cell['action'])
                if cell['changed']:
                    differences.append(f'{row["label"]} · {cell["label"].lower()} : '
                                       + ('ajouté' if cell['checked'] else 'retiré'))
    return usual, current, table, differences


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def roles_droits(request):
    space, school = request.space, request.space.school
    space.require('droits')
    editable = space.allows('droits', 'edit')
    roles, users, agents = staff(school)
    if request.method == 'POST':
        if not editable:
            raise PermissionDenied
        return _save(request, roles, users)

    context = {'space': space, 'editable': editable, 'actions': ACTIONS, 'today': timezone.localdate(),
               'roles': [(key, ROLE_LABELS[key]) for key in STAFF_ROLES], 'agents': agents, 'title': 'Rôles et droits'}
    history = AccessRightLog.objects.filter(institute=school).select_related('author', 'user')
    if request.GET.get('personne'):
        user, role = _target(request, users, roles, request.GET['personne'])
        _, current, table, differences = person_table(school, user, role)
        access = StaffAccess.objects.filter(institute=school, user=user).first()
        until = AccessRight.objects.filter(
            institute=school, user=user, granted=True, ends_on__gte=timezone.localdate()).values_list('ends_on', flat=True).first()
        context.update(
            person=user, role=role, table=table, differences=differences, access=access, current=current,
            until=until,
            limited=legacy_limited(school, users.filter(pk=user.pk)).exists(),
            access_form=AccessForm(school=school, access=access, initial=dict(
                ends_on=access.ends_on, levels=access.levels, departments=access.departments.all()) if access else {}),
            scoped=role in SCOPED_ROLES, history=history.filter(user=user)[:20])
    else:
        role = canonical(request.GET.get('role', '')) or 'secretaire'
        if role not in STAFF_ROLES:
            raise PermissionDenied
        _, current, table = role_table(school, role)
        people = [user for user, held in agents if held == role]
        context.update(
            role=role, table=table, people=people, history=history.filter(user=None, role=role)[:20],
            custom=bool(current.settings),
            limited=list(legacy_limited(school, users.filter(pk__in=[user.pk for user in people]))))
    context.update(role_label=ROLE_LABELS[role], description=DESCRIPTIONS.get(role, ''))
    return render(request, 'school_modules/droits/roles.html', context)


def _save(request, roles, users):
    school, action = request.space.school, request.POST.get('action')
    if request.POST.get('ecole') != str(school.pk):
        raise PermissionDenied('L’école sélectionnée a changé. Rouvrez la page « Rôles et droits ».')
    if action in ('save_role', 'reset_role', 'align_role'):
        role = request.POST.get('role')
        if role not in STAFF_ROLES:
            raise PermissionDenied
        label = ROLE_LABELS[role]
        if action == 'save_role':
            _complete(request)
            usual, _, table = role_table(school, role)
            changes = save_table(request, role, usual, table)
            messages.success(request, f'Droits du rôle {label} enregistrés ({len(changes)} changement(s)).' if changes
                             else 'Aucun changement à enregistrer.')
        elif action == 'reset_role':
            if AccessRight.objects.filter(institute=school, role=role, user=None).delete()[0]:
                log(request, 'Retour aux droits habituels du rôle', role=role)
            messages.success(request, f'Le rôle {label} retrouve ses droits habituels.')
        else:
            _, _, agents = staff(school)
            people = legacy_limited(school, users.filter(pk__in=[user.pk for user, held in agents if held == role]))
            count = 0
            for user in people:
                if not protected(request.user, user, roles):
                    follow_role(request, user)
                    log(request, 'Anciennes limites du compte levées : droits du rôle', user=user)
                    count += 1
            messages.success(request, f'{count} compte(s) suivent maintenant les droits du rôle {label}.')
        return _back(role=role)

    user, role = _target(request, users.select_for_update(), roles, request.POST.get('user_id', ''))
    name = user.get_full_name() or user.username
    if request.POST.get('role') != role:
        raise PermissionDenied('Le rôle de cette personne a changé. Rouvrez sa fiche.')
    if action == 'save_person':
        _complete(request)
        try:
            day = forms.DateField(required=False).clean(request.POST.get('until'))
            if day and day < timezone.localdate():
                raise forms.ValidationError('')
        except forms.ValidationError:
            messages.error(request, 'La date de fin doit être aujourd’hui ou une date à venir. Rien n’a été enregistré.')
            return _back(personne=user.pk)
        usual, _, table, _ = person_table(school, user, role)
        changes = save_table(request, role, usual, table, user=user, ends_on=day)
        messages.success(request, f'Droits de {name} enregistrés ({len(changes)} changement(s)).' if changes
                         else 'Aucun changement à enregistrer.')
    elif action == 'reset_person':
        AccessRight.objects.filter(institute=school, user=user).delete()
        if legacy_limited(school, users.filter(pk=user.pk)).exists():
            follow_role(request, user)
        log(request, 'Retour aux droits du rôle', user=user)
        messages.success(request, f'{name} retrouve les droits du rôle {ROLE_LABELS[role]}.')
    elif action == 'save_access':
        access = StaffAccess.objects.filter(institute=school, user=user).first()
        form = AccessForm(request.POST, school=school, access=access)
        if not form.is_valid():
            messages.error(request, ' '.join(error for errors in form.errors.values() for error in errors))
            return _back(personne=user.pk)
        data = form.cleaned_data
        scoped = role in SCOPED_ROLES
        access, _ = StaffAccess.objects.update_or_create(institute=school, user=user, defaults=dict(
            ends_on=data['ends_on'], levels=data['levels'] if scoped else [], updated_by=request.user))
        access.departments.set(data['departments'] if scoped else [])
        names = [*data['levels'], *(libelle(item.name) for item in data['departments'])] if scoped else []
        end = f'Accès jusqu’au {data["ends_on"]:%d/%m/%Y}' if data['ends_on'] else 'Accès sans date de fin'
        log(request, end + (f' ; classes suivies : {", ".join(names) or "toutes"}' if scoped else ''), user=user)
        messages.success(request, f'Accès de {name} enregistré.')
    else:
        raise PermissionDenied
    return _back(personne=user.pk)


def _complete(request):
    # Dernier champ du tableau : un envoi coupé ne doit pas passer pour une suppression de droits.
    if request.POST.get('fin') != 'oui':
        raise PermissionDenied('Le tableau reçu est incomplet. Rien n’a été enregistré : recommencez.')


@management_required
@never_cache
@require_GET
def apercu(request, pk):
    """Menus et actions d'une personne, calculés par les règles réelles, sans ouvrir sa session."""
    from .navigation import menu
    space, school = request.space, request.space.school
    space.require('droits')
    roles, users, _ = staff(school)
    user = get_object_or_404(users, pk=pk)
    seen = person_space(school, user)
    rows = []
    if seen.school:
        labels = dict(MENUS, **module_names(seen.role))
        for title, keys in GROUPS:
            for module in keys.split():
                if seen.can(module):
                    rows.append((labels[module], [ACTION_LABELS[a] for a in actions_of(module, seen.role) if seen.can(module, a)]))
    return render(request, 'school_modules/droits/apercu.html', {
        'person': user, 'seen': seen, 'sections': menu(seen.request)['sections'], 'rows': rows, 'space': space,
        'classes': [libelle(d.name) for d in par_ordre(seen.departments)] if seen.school and seen.scope is not None else None,
        'editable': not protected(request.user, user, roles) and canonical(seen.role) in STAFF_ROLES,
        'person_id': str(user.pk), 'title': 'Ce que voit cette personne',
    })
