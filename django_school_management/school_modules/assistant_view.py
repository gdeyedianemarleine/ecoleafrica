"""Page « À traiter » : toutes les alertes, leur détail et les seuils de l'école."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .assistant import DOMAINS, LEVELS, TERMS, Assistant, available, page
from .assistant_models import AssistantSettings
from .planning import selected
from .workspace import workspace


class SettingsForm(forms.ModelForm):
    class Meta:
        model = AssistantSettings
        exclude = ('institute',)

    def __init__(self, offre, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Seuls les seuils des enseignements de l'école ; les autres gardent leur valeur.
        if not offre.trimestres:
            for name in ('moyenne', 'baisse', 'preavis_notes', 'rappel_cloture'):
                del self.fields[name]
        for name in ('moyenne_primaire', 'baisse_primaire'):
            if offre.primaire:
                self.fields[name].required = False  # vide : valeur inchangée
            else:
                del self.fields[name]
        if not offre.trimestres and offre.primaire:
            self.fields['delai_notes'].label = 'Signaler une composition incomplète après (jours)'
            self.fields['heures_absence'].label = 'ou dont les relevés mensuels de la période atteignent (heures d’absence)'
            self.fields['jours_absence'].label = 'ou absent à l’appel sans justification pendant (jours de la période)'

    def clean(self):
        data = super().clean()
        for name in ('moyenne_primaire', 'baisse_primaire'):
            if name in self.fields and data.get(name) is None and name not in self.errors:
                data[name] = getattr(self.instance, name)
        return data


class BirthForm(forms.Form):
    naissance = forms.DateField(input_formats=['%Y-%m-%d'])

    def clean_naissance(self):
        value = self.cleaned_data['naissance']
        if not 1900 <= value.year or value >= timezone.localdate():
            raise forms.ValidationError('La date de naissance doit être passée.')
        return value


def _rights(space):
    settings = space.management and 'parametrage' not in space.denied and space.can_edit
    return settings, space.enrollment and space.can_edit


def _save_birth(request, space):
    """Seule la date manquante se saisit ici. Une date déjà connue n'est jamais remplacée."""
    form = BirthForm(request.POST)
    with transaction.atomic():
        student = selected(space.current_students.select_related(None).select_related('admission_student'),
                           request.POST.get('eleve'))
        person = type(student.admission_student).objects.select_for_update().get(pk=student.admission_student_id)
        if person.date_of_birth:
            messages.info(request, f'La date de naissance de {person.name} est déjà renseignée.')
        elif not form.is_valid():
            messages.error(request, 'Indiquez une date de naissance passée, au format jour, mois, année.')
        else:
            person.date_of_birth = form.cleaned_data['naissance']
            person.save(update_fields=['date_of_birth', 'modified'])
            messages.success(request, f'Date de naissance de {person.name} enregistrée.')
    return redirect(page('a_traiter', regle='naissance'))


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def a_traiter(request):
    space = workspace(request)
    if not available(space):
        raise PermissionDenied
    can_set, can_complete = _rights(space)
    form = None
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'naissance' and can_complete:
            return _save_birth(request, space)
        if action not in ('seuils', 'defaut') or not can_set:
            raise PermissionDenied
        if action == 'defaut':
            AssistantSettings.objects.filter(institute=space.school).delete()
            messages.success(request, 'Valeurs de l’application rétablies.')
            return redirect('school_modules:a_traiter')
        form = SettingsForm(space.offre, request.POST, instance=AssistantSettings.for_school(space.school))
        if form.is_valid():
            form.instance.updated_by = request.user
            form.save()
            messages.success(request, 'Seuils enregistrés pour votre école.')
            return redirect('school_modules:a_traiter')

    params = request.GET
    term = int(params['trimestre']) if params.get('trimestre') in ('1', '2', '3') else None
    assistant = Assistant(space)
    everything = assistant.alerts(term)
    context = {
        'space': space, 'domains': DOMAINS, 'levels': LEVELS, 'terms': TERMS, 'total': len(everything),
        'domain': params.get('domaine', ''), 'level': params.get('gravite', ''),
        'form': form or (SettingsForm(space.offre, instance=assistant.limits) if can_set else None), 'invalid': bool(form),
        'own_settings': bool(assistant.limits.pk), 'can_complete': can_complete, 'today': timezone.localdate(),
    }
    key = params.get('regle')
    if key:
        alert = next((item for item in everything if item.key == key and item.rows), None)
        if alert:
            rows = Paginator(alert.rows(), 25).get_page(params.get('page'))
            items = list(rows)
            context.update(page_obj=rows, lines=alert.lines(items) if alert.lines else items)
        context.update(alert=alert, detail=True, term=term or (assistant.term if key == 'suivi' else None),
                       followed=key == 'suivi' and assistant.can_follow)
        return render(request, 'school_modules/a_traiter.html', context)
    context['alerts'] = [item for item in everything if context['domain'] in ('', item.domain)
                         and context['level'] in ('', item.level)]
    context['shown_domains'] = {k: v for k, v in DOMAINS.items() if any(item.domain == k for item in everything)}
    return render(request, 'school_modules/a_traiter.html', context)
