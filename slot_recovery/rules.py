"""Règles indépendantes de Django."""
from collections import defaultdict, Counter
from dataclasses import dataclass
from datetime import time

def room_key(room):
    return ' '.join((room or '').split()).casefold()

def overlap(a,b):
    if a.day_of_week != b.day_of_week or a.start_time >= b.end_time or b.start_time >= a.end_time:
        return []
    return [label for label,match in (
        ('Classe',a.department_id == b.department_id),
        ('Enseignant',bool(a.teacher_id and a.teacher_id == b.teacher_id)),
        ('Salle',bool(room_key(a.room) and room_key(a.room)==room_key(b.room))),
    ) if match]

def conflict_pairs(rows):
    active = defaultdict(list)
    for row in sorted(rows,key=lambda x:(x.day_of_week,x.start_time,x.pk)):
        day=row.day_of_week
        active[day]=[old for old in active[day] if old.end_time>row.start_time]
        for old in active[day]:
            kinds=overlap(old,row)
            if kinds:
                yield old,row,', '.join(kinds)
        active[day].append(row)

def safe_cell(value):
    value=str(value if value is not None else '')
    return "'" + value if value.lstrip().startswith(('=','+','-','@')) or value.startswith(('\t','\r','\n')) else value

@dataclass(frozen=True)
class Lesson:
    department_id: int
    teacher_id: int
    subject_id: int
    room: str
    day_of_week: int
    start_time: time
    end_time: time

@dataclass(frozen=True)
class Demand:
    department_id: int
    teacher_id: int
    subject_id: int
    count: int
    duration: int
    rooms: tuple

def minutes(t):
    return t.hour*60+t.minute

def windows(day,duration):
    for start,end in ([(480,720)] if day==6 else [(480,720),(840,1020)]):
        for m in range(start,end-duration+1,15):
            yield time(*divmod(m,60)),time(*divmod(m+duration,60))

def propose(demands, existing, unavailable, strategy='balanced'):
    """Greedy bounded heuristic: unmet requirements are returned explicitly."""
    if strategy not in ('balanced','compact'):
        raise ValueError('Stratégie inconnue.')
    existing=list(existing)
    occupied=list(existing)
    loads=Counter((x.department_id,x.day_of_week) for x in occupied)
    teacher_load=Counter((x.teacher_id,x.day_of_week) for x in occupied)
    counts=Counter((x.department_id,x.teacher_id,x.subject_id) for x in occupied)
    subject_days=Counter((x.department_id,x.subject_id,x.day_of_week) for x in occupied)
    proposals=[]; missing=[]
    demands=list(demands)
    if len(demands)>100 or sum(d.count for d in demands)>300:
        raise ValueError('Lot trop volumineux.')
    for d in sorted(demands,key=lambda d:(len(d.rooms),-d.duration,d.department_id,d.subject_id,d.teacher_id)):
        if d.duration not in (30,45,60,75,90,105,120) or not 1<=d.count<=12 or not d.rooms:
            raise ValueError('Volume, durée ou salle invalide.')
        key=(d.department_id,d.teacher_id,d.subject_id)
        for _ in range(max(0,d.count-counts[key])):
            def rank(day):
                load=loads[d.department_id,day]+teacher_load[d.teacher_id,day]
                return (subject_days[d.department_id,d.subject_id,day],day==6,
                        load if strategy=='balanced' else -load,day)
            found=None
            for day in sorted(range(1,7),key=rank):
                for start,end in windows(day,d.duration):
                    if any(t==d.teacher_id and j==day and a<end and b>start for t,j,a,b in unavailable):
                        continue
                    for room in d.rooms:
                        candidate=Lesson(*key,room,day,start,end)
                        if not any(overlap(candidate,old) for old in occupied):
                            found=candidate; break
                    if found: break
                if found: break
            if not found:
                missing.append(key); continue
            occupied.append(found); proposals.append(found)
            loads[d.department_id,found.day_of_week]+=1
            teacher_load[d.teacher_id,found.day_of_week]+=1
            subject_days[d.department_id,d.subject_id,found.day_of_week]+=1
    return proposals,missing

def statistics(rows):
    rooms=Counter(); teachers=Counter(); classes=Counter()
    for s in rows:
        duration=max(0,minutes(s.end_time)-minutes(s.start_time))
        if room_key(s.room): rooms[room_key(s.room)]+=duration
        if s.teacher_id: teachers[s.teacher_id]+=duration
        classes[s.department_id]+=duration
    return {'rooms':dict(rooms),'teachers':dict(teachers),'classes':dict(classes)}
