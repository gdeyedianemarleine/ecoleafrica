"""Calendrier des échéances officielles, saisi par l'école d'après les circulaires reçues."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils import timezone

from .echeances_commun import FicheForm, can_delete, ecran, exiger
from .echeances_models import OfficialDeadline
from .planning import selected
from .services import export_tabular_response


def manages(space):
    return bool(space.school and space.enrollment)


def split(school, today):
    """(en retard, à rappeler, plus tard) parmi les échéances à faire."""
    late, soon, later = [], [], []
    for item in OfficialDeadline.objects.filter(institute=school, done_on=None):
        item.days = (item.due_on - today).days
        (late if item.days < 0 else soon if item.days <= item.remind_days else later).append(item)
    return late, soon, later


class DeadlineForm(FicheForm):
    class Meta:
        model = OfficialDeadline
        fields = ['title', 'kind', 'due_on', 'reference', 'remind_days', 'note']


@ecran(manages)
def echeances(request, space):
    records, today = OfficialDeadline.objects.filter(institute=space.school), timezone.localdate()
    action = request.POST.get('action')
    if action in ('done', 'undo'):
        exiger(space.can_edit)
        item = selected(records, request.POST.get('item'))
        item.done_on, item.done_by = (today, request.user) if action == 'done' else (None, None)
        item.save()
        messages.success(request, f'« {item.title} » : {"fait" if item.done_on else "de nouveau à faire"}.')
        return redirect('school_modules:echeances')
    if action == 'delete_item':
        exiger(can_delete(space))
        item = selected(records.filter(done_on=None), request.POST.get('item'))
        item.delete()
        messages.success(request, f'« {item.title} » supprimée du calendrier.')
        return redirect('school_modules:echeances')
    if action not in (None, 'add_item', 'edit_item'):
        raise PermissionDenied
    key = request.POST.get('item') if action == 'edit_item' else None if action else request.GET.get('modifier')
    item = selected(records.filter(done_on=None), key) if key or action == 'edit_item' else None
    can_save = space.can_edit if item else space.can_create
    if action:
        exiger(can_save)
    form = DeadlineForm(request.POST if action else None, instance=item or OfficialDeadline(
        institute=space.school, created_by=request.user))
    if action and form.is_valid():
        form.save()
        messages.success(request, f'« {form.instance.title} » enregistrée.')
        return redirect('school_modules:echeances')
    if 'export' in request.GET:
        exiger(space.can_export)
        return export_tabular_response('echeances-officielles', [
            'Date limite', 'Intitulé', 'Démarche', 'Référence', 'Fait le', 'Observation'],
            [[d.due_on, d.title, d.get_kind_display(), d.reference, d.done_on, d.note] for d in records], 'Échéances')
    late, soon, later = split(space.school, today)
    return render(request, 'school_modules/echeances.html', {
        'space': space, 'form': form, 'editing': item if can_save else None, 'can_save': can_save,
        'open_form': bool(action or item), 'can_delete': can_delete(space), 'groups': [
            ('En retard', late, 'bad'), ('À faire bientôt', soon, 'wait'), ('Plus tard', later, 'info')],
        'empty': not (late or soon or later),
        'done': records.exclude(done_on=None).select_related('done_by').order_by('-done_on', '-pk')[:50],
    })
