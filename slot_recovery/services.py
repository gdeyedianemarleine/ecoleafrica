from django.core.exceptions import PermissionDenied, ValidationError, ObjectDoesNotExist
from django.core import signing
from django.db import transaction
from django.shortcuts import get_object_or_404
from django_school_management.school_modules.models import TimetableSlot, TeacherUnavailability
from django_school_management.school_modules.forms import TimetableForm
from django_school_management.school_modules.planning import planning_assignments, courses_for
from django_school_management.students.models import Student
from django_school_management.school_modules.school_setup import school_session
from .models import SlotEvent,RoomProfile
from .rules import conflict_pairs, Demand, propose, room_key

SALT='slot-recovery-v3'

def authorize(space,action='view'):
    if not (space.school and space.school.active and space.session and space.can_plan and
            (space.management or space.role in ('academic_officer','directeur_etudes'))):
        raise PermissionDenied
    permissions={'release':'release_slot','assign':'assign_slot','restore':'assign_slot',
                 'generate':'generate_schedule','move':'move_slot'}
    if action in permissions and not space.user.has_perm('slot_recovery.'+permissions[action]):
        raise PermissionDenied
    if action=='release' and not (space.can_edit and (not space.permissions or space.permissions.can_delete)):
        raise PermissionDenied
    if action in ('assign','restore','generate') and not space.can_create_schedule:
        raise PermissionDenied
    if action=='move' and not space.can_edit:
        raise PermissionDenied

def slots(space):
    return TimetableSlot.objects.filter(department__institute=space.school)

def roster(space):
    return Student.objects.filter(ac_session_id=space.session.pk,
        admission_student__choosen_department__institute=space.school,
        is_alumni=False,is_dropped=False)

def residual(space):
    return slots(space).exclude(department_id__in=roster(space).order_by().values('admission_student__choosen_department_id'))

def snapshot(s):
    return dict(id=s.pk,department=s.department_id,department_name=str(s.department),
        teacher=s.teacher_id,teacher_name=str(s.teacher) if s.teacher_id else '',
        subject=s.subject_id,subject_name=str(s.subject),room=s.room,day_of_week=s.day_of_week,
        start_time=s.start_time.isoformat(),end_time=s.end_time.isoformat())

def reason_check(reason):
    reason=(reason or '').strip()
    if not 5<=len(reason)<=500:
        raise ValidationError('Motif obligatoire : 5 à 500 caractères.')
    return reason

def lock(space):
    type(space.school).objects.select_for_update().get(pk=space.school.pk)
    space.school.refresh_from_db()
    if not space.school.active or getattr(school_session(space.school),'pk',None)!=space.session.pk:
        raise ValidationError('Établissement ou année modifié : rechargez.')

def seal(space,action,data):
    return signing.dumps([space.school.pk,space.session.pk,space.user.pk,action,data],salt=SALT)

def unseal(space,action,signed):
    try:
        school,year,user,kind,data=signing.loads(signed,salt=SALT,max_age=900)
    except signing.BadSignature as exc:
        raise ValidationError('Confirmation expirée ou invalide.') from exc
    if (school,year,user,kind)!=(space.school.pk,space.session.pk,space.user.pk,action):
        raise PermissionDenied
    return data

def token(space,s):
    return seal(space,'release',[snapshot(s)])

def log(space,action,reason,before=None,after=None,release=None):
    before=before or {}; after=after or {}
    return SlotEvent.objects.create(school=space.school,session_id_record=space.session.pk,
        source_id=before.get('id') or after['id'],action=action,actor=space.user,
        actor_label=space.user.get_username(),reason=reason,before=before,after=after,release=release)

def conflicts_report(space):
    return list(conflict_pairs(slots(space).select_related('department','teacher','subject')))

def check_dependencies(s):
    for relation in s._meta.related_objects:
        accessor=relation.get_accessor_name()
        if accessor and not relation.hidden:
            try: related=getattr(s,accessor)
            except ObjectDoesNotExist: continue
            if related.exists() if hasattr(related,'exists') else related is not None:
                raise ValidationError('Séance liée à un autre dossier : libération impossible.')

def preview_release(space,ids):
    authorize(space,'release')
    if not ids or len(ids)>100 or len(set(ids))!=len(ids):
        raise ValidationError('Sélectionnez 1 à 100 séances distinctes.')
    rows=list(residual(space).filter(pk__in=ids).select_related('department','teacher','subject'))
    if len(rows)!=len(ids):
        raise ValidationError('Sélection obsolète ou non autorisée.')
    return rows,seal(space,'release',[snapshot(s) for s in rows])

@transaction.atomic
def release_slots(space,signed,reason):
    authorize(space,'release'); reason=reason_check(reason); lock(space)
    snapshots=unseal(space,'release',signed)
    if not snapshots or len(snapshots)>100:
        raise ValidationError('Lot invalide.')
    events=[]
    for old in snapshots:
        s=get_object_or_404(slots(space).select_for_update(),pk=old['id'])
        if snapshot(s)!=old or not residual(space).filter(pk=s.pk).exists():
            raise ValidationError('Séance modifiée ou classe non vide.')
        check_dependencies(s)
        events.append(log(space,'release',reason,before=old))
        s.delete()
    return events

def get_release(space,event_id,locked=False):
    qs=SlotEvent.objects.filter(school=space.school,session_id_record=space.session.pk,action='release')
    if locked: qs=qs.select_for_update()
    event=get_object_or_404(qs,pk=event_id)
    if SlotEvent.objects.filter(release=event).exists():
        raise ValidationError('Créneau déjà utilisé.')
    return event

FIELDS=('department','teacher','subject','day_of_week','start_time','end_time','room')

def payload(data):
    return {key:data[key] for key in FIELDS}

def validate_form(space,data,instance=None):
    form=TimetableForm(data,space=space,instance=instance)
    if not form.is_valid():
        raise ValidationError(' ; '.join(str(e) for errors in form.errors.values() for e in errors))
    room=RoomProfile.objects.filter(school=space.school,key=room_key(form.cleaned_data['room'])).first()
    if room:
        count=roster(space).filter(admission_student__choosen_department=form.cleaned_data['department']).count()
        if not room.active or count>room.capacity:
            raise ValidationError('Salle inactive ou capacité insuffisante.')
    return form

def preview_assignment(space,event_id,data,reason,restore=False):
    action='restore' if restore else 'assign'
    authorize(space,action); reason=reason_check(reason)
    event=get_release(space,event_id)
    values=payload(event.before)
    if not restore:
        values.update({k:data.get(k) for k in ('department','teacher','subject')})
    validate_form(space,values)
    return values,seal(space,action,[event.pk,values,reason,event.before])

@transaction.atomic
def assign_slot(space,signed,restore=False):
    action='restore' if restore else 'assign'
    authorize(space,action); lock(space)
    event_id,data,reason,before=unseal(space,action,signed)
    event=get_release(space,event_id,True)
    if event.before!=before:
        raise ValidationError('Historique modifié.')
    new=validate_form(space,data).save()
    return log(space,action,reason_check(reason),before=event.before,after=snapshot(new),release=event)

def preview_move(space,slot_id,data,reason):
    authorize(space,'move'); reason=reason_check(reason)
    s=get_object_or_404(slots(space),pk=slot_id)
    old=snapshot(s); values=payload(old)
    values.update({k:data.get(k) for k in ('day_of_week','start_time','end_time','room')})
    validate_form(space,values,s)
    return values,seal(space,'move',[old,values,reason])

@transaction.atomic
def move_slot(space,signed):
    authorize(space,'move'); lock(space)
    old,values,reason=unseal(space,'move',signed)
    s=get_object_or_404(slots(space).select_for_update(),pk=old['id'])
    if snapshot(s)!=old:
        raise ValidationError('Séance modifiée.')
    saved=validate_form(space,values,s).save()
    return log(space,'move',reason_check(reason),before=old,after=snapshot(saved))

def preview_generation(space,count,duration,strategy,reason):
    authorize(space,'generate'); reason=reason_check(reason)
    count=int(count); duration=int(duration)
    if not 1<=count<=12 or duration not in (30,45,60,75,90,105,120):
        raise ValidationError('Volume ou durée invalide.')
    courses=courses_for(planning_assignments(space))[:100]
    rooms=list(RoomProfile.objects.filter(school=space.school,active=True).order_by('capacity','pk'))
    demands=[]; no_room=[]
    for c in courses:
        dept=c.department or c.batch.department
        size=roster(space).filter(admission_student__choosen_department=dept).count()
        choices=tuple(r.name for r in rooms if r.capacity>=size)
        if choices: demands.append(Demand(dept.pk,c.teacher_id,c.subject_id,count,duration,choices))
        else: no_room.append((dept.pk,c.teacher_id,c.subject_id))
    occupied=list(slots(space))
    blocks=list(TeacherUnavailability.objects.filter(teacher__in=space.teachers).values_list(
        'teacher_id','day_of_week','start_time','end_time'))
    proposed,missing=propose(demands,occupied,blocks,strategy)
    values=[dict(department=s.department_id,teacher=s.teacher_id,subject=s.subject_id,room=s.room,
        day_of_week=s.day_of_week,start_time=s.start_time.isoformat(),end_time=s.end_time.isoformat()) for s in proposed]
    return values,missing+no_room,seal(space,'generate',[values,reason])

@transaction.atomic
def generate_schedule(space,signed):
    authorize(space,'generate'); lock(space)
    values,reason=unseal(space,'generate',signed)
    if not values or len(values)>300:
        raise ValidationError('Lot vide ou trop volumineux.')
    events=[]
    for data in values:
        saved=validate_form(space,data).save()
        events.append(log(space,'generate',reason_check(reason),after=snapshot(saved)))
    return events
