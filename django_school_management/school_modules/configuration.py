from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render

from .models import SchoolPolicy
from .workspace import workspace


class PolicyForm(forms.ModelForm):
    class Meta:
        model = SchoolPolicy
        fields = ('sector', 'official_code', 'region', 'finance_mode', 'contact')

    def clean_official_code(self):
        return self.cleaned_data['official_code'].strip().upper()


@login_required
def configure(request):
    space = workspace(request)
    if not space.configure:
        raise PermissionDenied
    form = PolicyForm(request.POST if request.method == 'POST' else None, instance=space.policy)
    if form.is_valid():
        form.instance.updated_by = request.user
        form.save()
        messages.success(request, 'Configuration enregistrée.')
        return redirect('school_modules:configuration')
    return render(request, 'school_modules/configuration.html', {'form': form, 'space': space})
