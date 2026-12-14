"""Compléter uniquement les matières communes, sans rattacher de classe ou de professeur."""
from django.db import transaction
from django.db.models import Q

from django_school_management.academics.models import Subject
from django_school_management.curriculum.models import SubjectTemplate
from .disciplines import DISCIPLINES, identify


@transaction.atomic
def populate_subjects():
    shared = Subject.objects.filter(instructor=None).filter(
        Q(created_by__institute=None) | Q(subject_template__isnull=False)
    ).order_by('pk')
    existing = {}
    for subject in shared:
        entry = identify(subject.name)
        if entry:
            existing.setdefault(entry.name, subject)

    missing = [d for d in DISCIPLINES if d.name not in existing]
    if not missing:
        return existing, 0

    used = set(Subject.objects.values_list('subject_code', flat=True))
    codes = [d.template_code for d in missing]
    templates = SubjectTemplate.objects.in_bulk(codes, field_name='code')
    SubjectTemplate.objects.bulk_create([
        SubjectTemplate(code=d.template_code, name=d.name, description=d.full, display_order=d.code,
                        default_theory_marks=20, default_practical_marks=0)
        for d in missing if d.template_code not in templates
    ])
    templates = SubjectTemplate.objects.in_bulk(codes, field_name='code')
    additions = []
    for d in missing:
        template = templates[d.template_code]
        if identify(template.name) != d:
            raise ValueError(f'Code de modèle déjà occupé · {d.template_code}')
        code = d.code
        while code in used:
            code += 100
        used.add(code)
        additions.append(Subject(name=d.name, subject_code=code, subject_template=template,
                                 theory_marks=20, practical_marks=0))
    Subject.objects.bulk_create(additions)
    existing.update((s.name, s) for s in Subject.objects.filter(subject_code__in=[a.subject_code for a in additions]))
    return existing, len(missing)
