from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from .classes_ecole import par_ordre
from .school_setup import SchoolConfiguration, SchoolForm, closing_refusal

from .models import SchoolPolicy
from .workspace import workspace


class PolicyForm(forms.ModelForm):
    class Meta:
        model = SchoolPolicy
        fields = ('sector', 'official_code', 'region', 'finance_mode', 'contact')

    def clean_official_code(self):
        code = self.cleaned_data['official_code'].strip().upper()
        if code and SchoolPolicy.objects.filter(official_code__iexact=code).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Ce code officiel est déjà utilisé.')
        return code


def logo_ecole(request, key):
    logo = get_object_or_404(SchoolConfiguration.objects.only('logo_png'),
                             logo_key=f'institute/identite/{key.hex}.png', institute__active=True)
    return HttpResponse(bytes(logo.logo_png), content_type='image/png',
                        headers={'Cache-Control': 'public, max-age=3600', 'X-Content-Type-Options':'nosniff'})


@never_cache
@login_required
def configure(request):
    space = workspace(request)
    post = request.method == 'POST'
    readonly = bool(space.permissions and not space.permissions.can_edit)
    if not space.school or not space.configure or (post and readonly):
        raise PermissionDenied
    legacy = post and 'sector' in request.POST and 'action' not in request.POST
    if post and not legacy and request.POST.get('ecole') != str(space.school.pk):
        raise PermissionDenied
    form = SchoolForm(space, request.POST if post and not legacy else None, request.FILES if post else None)
    if legacy:
        # Avant le formulaire, qui modifie déjà l'objet lu ici.
        refusal = closing_refusal(space, request.POST.get('finance_mode'))
        policy = PolicyForm(request.POST, instance=space.policy)
        if refusal:
            policy.add_error('finance_mode', refusal)
            messages.error(request, refusal)
        if policy.is_valid():
            policy.instance.updated_by = request.user
            policy.save()
            messages.success(request, 'Configuration enregistrée.')
            return redirect('school_modules:configuration')
        messages.error(request, 'Vérifiez les informations administratives et financières.')
    elif post and form.is_valid():
        try:
            form.apply()
        except forms.ValidationError as exc:
            form.add_error(None, exc)
        except IntegrityError:
            form.add_error(None, 'Conflit de configuration. Rechargez la page avant de réessayer.')
        else:
            request.session.pop('skip_onboarding', None)
            messages.success(request, 'Configuration enregistrée. Les classes s’ouvriront à l’inscription des élèves.')
            if form.new_year and space.offre.trimestres:
                messages.info(request, f'Année {form.cleaned_data["annee"]}-{form.cleaned_data["annee"] + 1} en cours : les '
                                       f'trimestres sont {form.new_year}. Vérifiez leurs dates.')
            return redirect('school_modules:' + ('preparer_annee' if space.management else 'configuration'))
    return render(request, 'school_modules/configuration.html', {
        'classes': par_ordre(space.school.departments.all()), 'form': form, 'space': space, 'readonly': readonly})
