"""Points « À traiter » propres au préscolaire, au primaire, au secondaire, au technique et au professionnel.

Mêmes principes que `assistant.py` : règles fixes et affichées, nombres comptés en base, un lien pour agir.
"""
from collections import defaultdict
from datetime import timedelta

from django.db.models import Count

from django_school_management.students.models import Student

from . import primaire
from .assistant import CLASSROOM, TERMS, Alert, day, page, person, plural
from .classes_ecole import decouper, libelle
from .enseignements import PRESCHOOL, PRIMARY, kind_of_class
from .models import ClassCouncil, Composition, CompositionMark, PrimarySubject
from .niveaux import parse
from .primaire_models import PERIODS
from .technique_models import Filiere, Stage

DIPLOMAS = {'BEPC': 'BEPC', 'BAC': 'baccalauréat'}


def rules(assistant):
    """Les règles inutiles à l'école ne lancent aucune requête."""
    offre = assistant.space.offre
    if offre.petits:
        yield from (compositions(assistant), scales(assistant))
    if offre.primaire:
        yield cepe(assistant)
    if offre.fiches:
        yield candidates(assistant)
    if offre.trimestres:
        yield councils(assistant)
    if offre.technique or offre.professionnel:
        yield from (tracks(assistant), internships(assistant))


def alert(key, level, rows, one, many, reason, rule, **extra):
    return Alert(key, extra.pop('domain', 'pedagogie'), level, len(rows), one if len(rows) == 1 else many, reason, rule,
                 rows=lambda: rows, **extra)


# --- Préscolaire et primaire --------------------------------------------------------------------------

def small_classes(assistant):
    return primaire.classes(assistant.space)


def previous_month(today):
    return (today.replace(day=1) - timedelta(days=1)).month


def compositions(assistant):
    """Saisies ouvertes mais incomplètes, puis mois écoulé sans composition au primaire."""
    space, today = assistant.space, assistant.today
    groups = small_classes(assistant)
    if not groups:
        return
    delay = assistant.limits.delai_notes
    opened = list(Composition.objects.filter(
        institute=space.school, ac_session=space.session, department__in={g.department_id for g in groups.values()},
    ).annotate(expected=Count('subjects', distinct=True)))
    done = dict(CompositionMark.objects.filter(
        subject__composition__in=opened, student__is_dropped=False, student__is_alumni=False,
    ).order_by().values_list('subject__composition').annotate(total=Count('pk')))
    sizes = class_sizes(space, groups)
    rows = []
    for item in opened:
        group = groups.get(f'{item.department_id}:{item.class_index}')
        if not group or item.published_at or item.held_on > today - timedelta(days=delay):
            continue
        missing = item.expected * sizes[group.key] - done.get(item.pk, 0)
        if missing > 0:
            rows.append(dict(
                title=f'{group.label} · {item.title}', action='Compléter la saisie',
                detail=f'{plural(missing, "case vide", "cases vides")} · du {day(item.held_on)}',
                url=page('primaire_composition', item.pk)))
    yield alert('compositions', 'urgent', rows, 'composition ou bilan incomplet', 'compositions ou bilans incomplets',
                'Les moyennes des élèves concernés ne sont pas calculées.',
                f'Saisies ouvertes depuis plus de {delay} jours, non publiées, où il manque au moins une valeur pour un '
                'élève inscrit. Un élève dispensé se note D.')
    month = previous_month(today)
    if month not in (10, 11, 12, 1, 2, 3, 4, 5):
        return
    seen = {f'{c.department_id}:{c.class_index}' for c in opened if c.period == month}
    label = dict(PERIODS)[month].lower()
    rows = [dict(title=group.label, detail=group.teacher or 'Maître non désigné', action='Ouvrir la composition',
                 url=page('primaire_compositions', classe=key))
            for key, group in groups.items() if not group.preschool and key not in seen]
    yield alert('composition-mois', 'important', rows, f'classe sans composition en {label}',
                f'classes sans composition en {label}',
                'Le résultat annuel s’appuie sur les compositions mensuelles.',
                'Classes du primaire sans composition enregistrée pour le mois écoulé, d’octobre à mai. La circulaire '
                'n°3027/MENAET/DPFC du 11/09/2026 calcule la moyenne annuelle sur les compositions mensuelles, sans en '
                'fixer le nombre. Ignorez ce point si votre école n’a pas composé ce mois-là.')


def class_sizes(space, groups):
    """Effectif par classe suivie, en une requête."""
    totals = defaultdict(int)
    for dept, index, total in primaire._roster(space).order_by().values_list(
            CLASSROOM + '_id', 'extended_profile__classe_indice').annotate(total=Count('pk')):
        key = f'{dept}:{index or ""}'
        totals[key if key in groups else f'{dept}:'] += total
    return totals


def scales(assistant):
    """Barèmes du primaire et domaines du préscolaire : sans eux, aucune saisie ne peut s'ouvrir."""
    groups = small_classes(assistant)
    if not groups or not primaire.is_lead(assistant.space):
        return
    known = defaultdict(lambda: [0, 0])
    for level, scale in PrimarySubject.objects.filter(institute=assistant.school).values_list('level', 'scale'):
        known[level][0] += 1
        known[level][1] += scale is not None
    rows = []
    for level in sorted({g.level for g in groups.values()}, key=primaire.LEVELS.index):
        total, scaled = known[level]
        if level in PRESCHOOL and not total:
            detail = 'Aucun domaine défini'
        elif level in PRIMARY and not scaled:
            detail = 'Aucun barème saisi' if total else 'Aucune matière définie'
        else:
            continue
        rows.append(dict(title=level, detail=detail, action='Renseigner', url=page('primaire_matieres', niveau=level)))
    yield alert('baremes', 'important', rows, 'niveau sans matière ou barème', 'niveaux sans matières ou barèmes',
                'Aucune composition ni aucun bilan ne peut y être ouvert.',
                'Niveaux ayant des élèves cette année, sans matière notée au primaire ou sans domaine au préscolaire. '
                'Aucun barème officiel de classe n’a été trouvé : votre école le fixe.')


def cepe_rows(space):
    """Dossiers des élèves de CM2 visibles par ce compte."""
    groups = {key: g for key, g in primaire.classes(space).items() if g.level == 'CM2'}
    if not groups:
        return []
    students = primaire._roster(space).filter(
        **{CLASSROOM + '__in': {g.department_id for g in groups.values()}},
    ).select_related(CLASSROOM, 'extended_profile').order_by('admission_student__name', 'pk')

    def visible(student):
        dept = student.admission_student.choosen_department_id
        index = getattr(getattr(student, 'extended_profile', None), 'classe_indice', '')
        return groups.get(f'{dept}:{index}') or groups.get(f'{dept}:')

    kept = {s.pk: g for s in students if (g := visible(s))}
    return [dict(row, group=kept[row['student'].pk])
            for row in primaire._cepe_rows(space, [s for s in students if s.pk in kept])]


def cepe(assistant):
    rows = [dict(title=row['student'].admission_student.name, action='Compléter le dossier',
                 detail=f'{row["group"].label} · manque : {", ".join(row["missing"])}',
                 url=page('primaire_cepe', classe=row['group'].key))
            for row in cepe_rows(assistant.space) if row['missing']]
    yield alert('cepe', 'important', rows, 'dossier CEPE incomplet', 'dossiers CEPE incomplets',
                'Une pièce manque pour présenter l’élève au CEPE.',
                'Élèves de CM2 sans matricule, sans extrait de naissance ou sans photo. Vérifiez auprès de votre '
                'inspection la liste des pièces de la session.', domain='scolarite')


# --- Examens et conseils ------------------------------------------------------------------------------

def exam_gaps(space, exams=None):
    """Élèves des classes d'examen (BEPC, BAC) avec ce qui manque à leur candidature."""
    from .views_monecole import _exam_records, _exam_serie, _sits_exam, _this_year

    exams = [name for name in space.offre.fiches if not exams or name in exams]
    names = dict(space.departments.values_list('pk', 'name'))
    ids = [pk for pk, name in names.items() if (found := parse(name)) and not found.professional and found.year == 3
           or kind_of_class(name) == 'secondaire' and decouper(name)[0].startswith(('3ème', 'Tle'))]
    if not exams or not ids:
        return []
    known = defaultdict(set)
    records = _this_year(space, _exam_records(space)[1]).filter(exam_type__in=exams)
    series = {}
    for exam, student, number, serie in records.values_list('exam_type', 'student_id', 'matricule', 'serie_exam'):
        known[exam].update((student, (number or '').upper()))
        series[exam, student] = series[exam, (number or '').upper()] = serie
    rows = []
    students = space.current_students.select_related(None).select_related(CLASSROOM, 'extended_profile').filter(
        is_dropped=False, is_alumni=False, **{CLASSROOM + '__in': ids}).order_by(CLASSROOM + '__name',
                                                                                'admission_student__name', 'pk')
    for student in students:
        exam = next((name for name in exams if _sits_exam(student, name)), None)
        if not exam:
            continue
        info, profile = student.admission_student, getattr(student, 'extended_profile', None)
        number = (student.registration_number or student.temporary_id or f'CAND-{student.pk}').strip().upper()
        listed = bool(known[exam] & {student.pk, number})
        serie = series.get((exam, student.pk)) or series.get((exam, number)) or _exam_serie(info.choosen_department.name)
        missing = [label for label, present in (
            ('matricule', student.registration_number), ('date de naissance', info.date_of_birth),
            ('lieu de naissance', profile and profile.lieu_naissance), ('photo', info.photo),
            ('série', exam != 'BAC' or serie), ('inscription dans la liste des candidats', listed)) if not present]
        rows.append(dict(student=student, exam=exam, missing=missing))
    return rows


def candidates(assistant):
    space = assistant.space
    if not space.management or 'fiches_examens' in space.denied:
        return
    found = exam_gaps(space)
    for exam in space.offre.fiches:
        rows = [person(row['student'], 'manque : ' + ', '.join(row['missing']), action='Compléter', url=(
            page('fiches_examens') + '#candidats' if row['missing'] == ['inscription dans la liste des candidats']
            else page('student_dossier', row['student'].pk))) for row in found if row['exam'] == exam and row['missing']]
        yield alert('candidats-' + exam.lower(), 'important', rows, f'candidat au {DIPLOMAS[exam]} incomplet',
                    f'candidats au {DIPLOMAS[exam]} incomplets', 'La liste de candidature n’est pas prête.',
                    f'Élèves des classes de {"3ème" if exam == "BEPC" else "terminale"} sans matricule, date ou lieu de '
                    f'naissance, photo{", série" if exam == "BAC" else ""}, ou absents de la liste des candidats de '
                    'l’année. Vérifiez les pièces demandées par la DECO pour la session.', domain='scolarite',
                    url=page('fiches_examens'), action='Ouvrir les candidats')


def councils(assistant):
    """Trimestre terminé et classe sans procès-verbal signé."""
    space = assistant.space
    if not space.can_grade or not (space.management or space.role in ('directeur_etudes', 'academic_officer')):
        return
    ended = [n for n, row in assistant.calendar.items() if row.end_date and row.end_date < assistant.today]
    if not ended or not assistant.graded:
        return
    signed = set(ClassCouncil.objects.filter(
        institute=space.school, ac_session=space.session, signed_at__isnull=False,
    ).values_list('department_id', 'section', 'term'))
    sections = sorted({(dept, index or '') for dept, index in Student.objects.filter(
        admission_student__choosen_department__in=assistant.graded, ac_session=space.session,
    ).order_by().values_list(CLASSROOM + '_id', 'extended_profile__classe_indice').distinct()},
        key=lambda row: (assistant.graded[row[0]], row[1]))
    rows = [dict(title=f'{libelle(assistant.graded[dept], index)} · {TERMS[term]}', detail='Aucun procès-verbal signé',
                 action='Préparer le conseil', url=page('conseil_classe', classe=f'{dept}:{index}', trimestre=term))
            for term in ended for dept, index in sections if (dept, index, term) not in signed]
    yield alert('conseils', 'important', rows, 'conseil de classe à tenir', 'conseils de classe à tenir',
                'Les décisions et distinctions attendent le procès-verbal.',
                'Classes ayant des élèves, pour chaque trimestre terminé, sans procès-verbal signé dans l’application.',
                url=page('conseils_classe'), action='Ouvrir les conseils')


# --- Technique et professionnel -----------------------------------------------------------------------

def track_map(school):
    """Niveau en minuscules -> filières actives qui le portent."""
    found = defaultdict(list)
    for track in Filiere.objects.filter(institute=school, active=True).annotate(subjects=Count('matieres')):
        for position, level in enumerate(track.levels, 1):
            found[level.casefold()].append((track, position))
    return found


def trained(assistant):
    """Classes techniques et professionnelles ayant des élèves : {classe: niveau}."""
    return {pk: found.level for pk, name in assistant.classes.items() if (found := parse(name))}


def tracks(assistant):
    space = assistant.space
    levels, known = trained(assistant), track_map(assistant.school)
    if space.management and 'profs' not in space.denied:
        items = list({track.pk: track for found in known.values() for track, _ in found}.values())
        rows = [dict(title=str(track), detail='Aucune matière', action='Ajouter les matières',
                     url=page('filiere', track.pk)) for track in items if not track.subjects]
        yield alert('filieres', 'important', rows, 'filière sans matière', 'filières sans matières',
                    'Le programme de ses classes ne peut pas être préparé.',
                    'Filières proposées à l’inscription et sans aucune matière enregistrée.')
        rows = [dict(title=str(track), detail='Le conseil décide au cas par cas', action='Saisir le seuil',
                     url=page('filieres', modifier=track.pk) + '#edition') for track in items if track.seuil is None]
        yield alert('seuils', 'prevoir', rows, 'filière sans moyenne de passage', 'filières sans moyenne de passage',
                    'Aucune décision ne sera proposée en fin d’année.',
                    'Filières sans moyenne de passage. Aucun seuil officiel n’a été trouvé pour le technique et le '
                    'professionnel : reprenez celui de votre texte, ou laissez le conseil décider.')
    if space.enrollment:
        orphans = [pk for pk, level in levels.items() if level.casefold() not in known]
        students = list(assistant.pupils.filter(**{CLASSROOM + '__in': orphans}).select_related(CLASSROOM).order_by(
            CLASSROOM + '__name', 'admission_student__name', 'pk')) if orphans else []
        rows = [person(s, action='Ouvrir le dossier', url=page('student_dossier', s.pk)) for s in students]
        yield alert('sans-filiere', 'important', rows, 'élève sans filière', 'élèves sans filière',
                    'Leur niveau ne correspond à aucune filière de l’école.',
                    'Élèves d’une classe technique ou professionnelle dont le niveau n’appartient à aucune filière '
                    'proposée. Créez la filière, ou corrigez la classe de l’élève.', domain='scolarite',
                    **(dict(url=page('filieres'), action='Ouvrir les filières')
                       if space.management and 'profs' not in space.denied else {}))


def missing_internships(space, classes):
    """Élèves d'une année où leur filière prévoit un stage, sans stage enregistré cette année."""
    known = track_map(space.school)
    due = [pk for pk, name in classes.items() if (found := parse(name)) and any(
        position in (track.stages_attendus or []) for track, position in known.get(found.level.casefold(), ()))]
    return space.current_students.select_related(None).filter(
        is_dropped=False, is_alumni=False, **{CLASSROOM + '__in': due},
    ).exclude(pk__in=Stage.objects.filter(institute=space.school, ac_session=space.session).values('student_id'))


def internships(assistant):
    space = assistant.space
    if not space.enrollment:
        return
    students = missing_internships(space, assistant.classes)
    count = students.count()
    yield Alert('stages', 'scolarite', 'important', count, 'élève sans stage' if count == 1 else 'élèves sans stage',
                'Leur filière prévoit un stage cette année.',
                'Élèves dont la filière prévoit un stage pour leur année d’études, sans stage enregistré cette année. '
                'Les années concernées se choisissent dans la fiche de la filière.',
                rows=lambda: students.select_related(CLASSROOM).order_by('admission_student__name', 'pk'),
                lines=lambda items: [person(s, action='Enregistrer le stage', url=page('stages')) for s in items],
                url=page('stages'), action='Enregistrer les stages')
    late = Stage.objects.filter(
        institute=space.school, ac_session=space.session, fin__lt=assistant.today, note=None, appreciation='',
    ).select_related('student__admission_student').order_by('fin', 'pk')
    rows = [dict(title=stage.student.admission_student.name, action='Évaluer le stage',
                 detail=f'{stage.classe} · {stage.entreprise} · terminé le {day(stage.fin)}',
                 url=page('stages', modifier=stage.pk)) for stage in late]
    yield alert('stages-evaluation', 'important', rows, 'stage terminé sans évaluation',
                'stages terminés sans évaluation', 'La note ou l’appréciation manque.',
                'Stages de l’année dont la date de fin est passée, sans note ni appréciation.', domain='scolarite',
                due=late[0].fin if rows else None)
