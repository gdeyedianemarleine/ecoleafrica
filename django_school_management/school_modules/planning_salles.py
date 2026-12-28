"""Plages horaires et salles : ce que l'école a défini, ce qui reste libre, ce qui mérite une alerte."""
from collections import Counter
from datetime import time

from .models import TimetableSlot
from .patrimoine_models import Condition, Room, TimetablePeriod, room_key
from .services_reinscription import class_headcount

DEFAULT_STARTS = (7, 8, 9, 10, 11, 14, 15, 16, 17)


def minutes(value):
    return value.hour * 60 + value.minute


def school_periods(school):
    """Plages de l'école. Sans réglage, de simples repères d'une heure, jamais enregistrés."""
    return list(TimetablePeriod.objects.filter(institute=school)) or [
        TimetablePeriod(label=f'Séance {i}', start_time=time(h), end_time=time(h + 1))
        for i, h in enumerate(DEFAULT_STARTS, 1)
    ]


def teaching_windows(school):
    """Intervalles continus de cours et débuts possibles, en minutes."""
    windows = []
    for period in TimetablePeriod.objects.filter(institute=school):
        if not period.teaching:
            continue
        start, end = minutes(period.start_time), minutes(period.end_time)
        if windows and windows[-1][1] == start:
            windows[-1][1] = end
            windows[-1][2].append(start)
        else:
            windows.append([start, end, [start]])
    if windows or TimetablePeriod.objects.filter(institute=school).exists():
        return windows
    return [[480, 720, range(480, 720, 15)], [840, 1020, range(840, 1020, 15)]]


def lesson_durations(school):
    """Durées proposées, celle des plages de l'école en premier choix."""
    lengths = Counter(
        minutes(p.end_time) - minutes(p.start_time)
        for p in TimetablePeriod.objects.filter(institute=school) if p.teaching
    )
    usual = lengths.most_common(1)[0][0] if lengths else 60
    return [str(n) for n in sorted({45, 60, 90, 120, usual * 2 if lengths else 120, *lengths})], str(usual)


def closed_room(school, name):
    key = room_key(name)
    if key and Room.objects.filter(institute=school, key=key, condition=Condition.OUT).exists():
        return f'La salle {name} est hors service. Choisissez une autre salle.'
    return ''


def used_rooms(school):
    """Noms de salles saisis dans les cours, par forme comparable."""
    names = TimetableSlot.objects.filter(department__institute=school).exclude(room='').order_by(
        'room').values_list('room', flat=True).distinct()
    return {room_key(name): ' '.join(name.split()) for name in reversed(names) if room_key(name)}


def free_rooms(school, department, headcount, day, start, end, exclude=None):
    """Salles libres : la salle habituelle de la classe, puis celles qui contiennent tout l'effectif."""
    busy = {room_key(name) for name in TimetableSlot.objects.filter(
        department__institute=school, day_of_week=day, start_time__lt=end, end_time__gt=start,
    ).exclude(pk=exclude).values_list('room', flat=True)}
    habit = Counter(room_key(name) for name in TimetableSlot.objects.filter(
        department=department).exclude(room='').values_list('room', flat=True))
    rooms = [room for room in Room.objects.filter(institute=school, kind__in=Room.TEACHING).exclude(
        condition=Condition.OUT) if room.key not in busy]
    for room in rooms:
        room.usual = bool(habit[room.key])
        room.small = room.capacity is not None and room.capacity < headcount
    return sorted(rooms, key=lambda room: (room.small, -habit[room.key], room.capacity or 9999, room.name))


def add_warnings(school, session, week):
    """Signaler sans bloquer : salle trop petite, cours sur une récréation ou une pause."""
    rooms = {room.key: room for room in Room.objects.filter(institute=school)}
    breaks = [p for p in TimetablePeriod.objects.filter(institute=school) if not p.teaching]
    counts = {}
    found = []
    for slot in week:
        slot.warnings = []
        room = rooms.get(room_key(slot.room))
        if room and room.capacity is not None:
            if slot.department_id not in counts:
                counts[slot.department_id] = class_headcount(slot.department, session)
            size = counts[slot.department_id]
            if size > room.capacity:
                slot.warnings.append(
                    f'{room.name} : capacité {room.capacity}, effectif {size} pour {slot.department.name}.')
        slot.warnings += [
            f'Ce cours déborde sur « {p.label} » ({p.start_time:%H:%M} – {p.end_time:%H:%M}).'
            for p in breaks if slot.start_time < p.end_time and slot.end_time > p.start_time
        ]
        found += slot.warnings
    return list(dict.fromkeys(found))
