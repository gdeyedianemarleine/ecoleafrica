from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import ValidationError,PermissionDenied
from django.shortcuts import render,redirect
from django.views.decorators.http import require_http_methods,require_GET
from django.views.decorators.cache import never_cache
from django_school_management.school_modules.workspace import workspace
from django_school_management.school_modules.planning import school_subjects
from .models import SlotEvent,RoomProfile
from .services import (authorize,residual,slots,conflicts_report,preview_release,release_slots,
    preview_assignment,assign_slot,preview_move,move_slot,preview_generation,generate_schedule)
from .rules import safe_cell,statistics

@login_required
@never_cache
@require_http_methods(['GET','POST'])
def dashboard(request):
    space=workspace(request); authorize(space)
    if request.method=='POST':
        action=request.POST.get('action'); reason=request.POST.get('reason')
        try:
            if action=='preview_release':
                rows,signed=preview_release(space,[int(x) for x in request.POST.getlist('ids')])
                return render(request,'slot_recovery/confirm.html',dict(action='release',rows=rows,signed=signed,need_reason=True))
            if action in ('preview_assign','preview_restore'):
                restore=action=='preview_restore'
                values,signed=preview_assignment(space,request.POST.get('event'),request.POST,reason,restore)
                return render(request,'slot_recovery/confirm.html',dict(action='restore' if restore else 'assign',values=[values],signed=signed))
            if action=='preview_move':
                values,signed=preview_move(space,request.POST.get('slot'),request.POST,reason)
                return render(request,'slot_recovery/confirm.html',dict(action='move',values=[values],signed=signed))
            if action=='preview_generate':
                values,missing,signed=preview_generation(space,request.POST.get('count'),request.POST.get('duration'),request.POST.get('strategy'),reason)
                return render(request,'slot_recovery/confirm.html',dict(action='generate',values=values,missing=missing,signed=signed,empty=not values))
            if request.POST.get('confirm')!='yes':
                raise ValidationError('Confirmation obligatoire.')
            signed=request.POST.get('token','')
            if action=='release': release_slots(space,signed,reason)
            elif action in ('assign','restore'): assign_slot(space,signed,action=='restore')
            elif action=='move': move_slot(space,signed)
            elif action=='generate': generate_schedule(space,signed)
            else: raise ValidationError('Action inconnue.')
        except (ValidationError,ValueError,TypeError) as exc:
            messages.error(request,str(exc))
        else:
            messages.success(request,'Opération enregistrée.')
        return redirect('slot_recovery:dashboard')
    history=SlotEvent.objects.filter(school=space.school,session_id_record=space.session.pk)
    schedule=slots(space).select_related('department','teacher','subject')
    return render(request,'slot_recovery/dashboard.html',dict(space=space,
        residual=residual(space).select_related('department','teacher','subject'),
        schedule=schedule,conflicts=conflicts_report(space),history=history[:200],
        available=history.filter(action='release',assignment__isnull=True),
        departments=space.populated_departments(),teachers=space.teachers,subjects=school_subjects(space.school),
        rooms=RoomProfile.objects.filter(school=space.school),stats=statistics(schedule)))

@login_required
@never_cache
@require_GET
def export_history(request):
    import csv
    from django.http import HttpResponse
    space=workspace(request); authorize(space)
    if not space.can_export or not request.user.has_perm('slot_recovery.export_slot_history'):
        raise PermissionDenied
    response=HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition']='attachment; filename="historique-creneaux.csv"'
    response.write('\ufeff')
    writer=csv.writer(response,delimiter=';')
    writer.writerow(['Date','Action','Auteur','Source','Ancienne classe','Nouvelle classe','Motif'])
    for e in SlotEvent.objects.filter(school=space.school,session_id_record=space.session.pk).iterator():
        writer.writerow([safe_cell(v) for v in (e.created.isoformat(),e.get_action_display(),e.actor_label,e.source_id,e.before.get('department_name'),e.after.get('department_name'),e.reason)])
    return response
