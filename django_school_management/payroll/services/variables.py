"""Éléments du mois repris des présences et de l’emploi du temps, toujours soumis à validation."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from django_school_management.school_modules.models import TimetableSlot
from django_school_management.school_modules.personnel_models import StaffDay
from ..models import MonthlyVariable, PayrollLine
from .audit import log, snapshot
from .runs import eligible, month_end


def _locked(staff_id, period):
    return PayrollLine.objects.filter(staff=staff_id, run__period=period, status='issued').exists()


@transaction.atomic
def collect(institute, period, user, request=None):
    """Propose des quantités. Une valeur saisie à la main ou déjà validée n’est jamais remplacée."""
    end = month_end(period)
    staff = list(eligible(institute, period))
    by_user = {s.user_id: s for s in staff if s.user_id}
    by_teacher = {s.teacher_id: s for s in staff if s.teacher_id}
    found = defaultdict(dict)

    days = Counter()
    for record in StaffDay.objects.filter(institute=institute, date__range=(period, end), user__in=by_user):
        days[record.user_id, record.status] += 1
    for (user_id, status), count in days.items():
        if status == 'present':
            found[by_user[user_id].pk]['days'] = (count, 'attendance', '')
        elif status == 'leave':
            found[by_user[user_id].pk]['paid_leave'] = (count, 'attendance', 'Congés relevés dans les présences.')
        # Une absence n’est jamais transformée en retenue : la RH la saisit avec son motif.

    weekdays = Counter()
    absent = {(r.user_id, r.date) for r in StaffDay.objects.filter(
        institute=institute, date__range=(period, end), status__in=('absent', 'leave'))}
    dates = [period + timedelta(days=i) for i in range((end - period).days + 1)]
    for day in dates:
        weekdays[day.isoweekday()] += 1
    hours = defaultdict(Decimal)
    for slot in TimetableSlot.objects.filter(teacher__in=by_teacher, department__institute=institute):
        person = by_teacher[slot.teacher_id]
        length = datetime.combine(period, slot.end_time) - datetime.combine(period, slot.start_time)
        missed = sum(d.isoweekday() == slot.day_of_week and (person.user_id, d) in absent for d in dates)
        hours[person.pk] += Decimal(length.seconds) / 3600 * (weekdays[slot.day_of_week] - missed)
    for pk, total in hours.items():
        found[pk]['course'] = (total.quantize(Decimal('0.01')), 'timetable',
                               'Heures prévues à l’emploi du temps, jours d’absence déduits. Retirer fériés et vacances.')

    existing = {(v.staff_id, v.kind): v for v in MonthlyVariable.objects.filter(institute=institute, period=period)}
    changed = 0
    for staff_id, items in found.items():
        if _locked(staff_id, period):
            continue
        for kind, (value, source, note) in items.items():
            old = existing.get((staff_id, kind))
            if old and (old.source == 'manual' or old.status == 'validated' or old.value == value):
                continue
            item = old or MonthlyVariable(institute=institute, staff_id=staff_id, period=period, kind=kind)
            item.value, item.source, item.note, item.status, item.created_by = value, source, note, 'draft', user
            item.save()
            changed += 1
    if changed:
        log(institute, user, 'reprise des présences et heures', after={'mois': period.isoformat(), 'éléments': changed},
            request=request)
    return changed


@transaction.atomic
def record(item, user, request=None):
    """Enregistre une saisie manuelle et la remet en attente de validation."""
    if _locked(item.staff_id, item.period):
        raise ValidationError('Le bulletin de ce mois est déjà émis.')
    old = MonthlyVariable.objects.select_for_update().filter(staff=item.staff, period=item.period, kind=item.kind).first()
    before = snapshot(old)
    if old:
        item.pk, item.created = old.pk, old.created
    item.status, item.source, item.created_by, item.validated_by, item.validated_at = 'draft', 'manual', user, None, None
    item.full_clean(exclude=['created_by', 'validated_by'], validate_constraints=False)
    item.save()
    log(item.institute, user, 'variable mensuelle', item, before=before, request=request)
    return item


@transaction.atomic
def decide(items, user, capabilities, approved, request=None):
    done = 0
    for item in items.select_for_update():
        if item.status != 'draft' or item.capability not in capabilities or _locked(item.staff_id, item.period):
            continue
        if approved and item.source == 'timetable' and item.note.startswith('Heures prévues') and item.value == 0:
            continue
        before = snapshot(item)
        item.status, item.validated_by, item.validated_at = 'validated' if approved else 'rejected', user, timezone.now()
        item.save()
        log(item.institute, user, 'validation de variable' if approved else 'refus de variable', item, before=before, request=request)
        done += 1
    return done
