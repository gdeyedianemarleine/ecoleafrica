"""« Préparer l'année » : les seules étapes utiles à cette école, avancement calculé sur ses données."""
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import primaire
from .assistant import Assistant, day, page, plural
from .assistant_enseignements import cepe_rows, exam_gaps, track_map
from .classes_ecole import decouper, par_ordre
from .enseignements import PRESCHOOL, kind_of_class
from .fee_rules import level_code
from .models import FeeConfig, FeeSchedule, GradeDeadline, PrimarySubject
from .niveaux import parse
from .technique_models import Filiere
from .workspace import management_required


def step(key, title, done, total, rule, url, action, detail='', waiting=''):
    """`waiting` : ce qui manque avant de pouvoir commencer l'étape."""
    state = ('attente' if waiting else 'fait' if total and done >= total else 'cours' if done else 'faire')
    return dict(key=key, title=title, done=done, total=total, rule=rule, url=url, action=action, detail=waiting or detail,
                state=state, label={'attente': 'En attente', 'fait': 'Fait', 'cours': 'En cours', 'faire': 'À faire'}[state],
                percent=round(100 * done / total) if total else 0)


def steps(space):
    school, offre, assistant = space.school, space.offre, Assistant(space)
    config = getattr(school, 'configuration_ecole', None)
    populated = {d.pk: d.name for d in par_ordre(space.populated_departments())}
    levels = list(dict.fromkeys(decouper(name)[0] for name in populated.values()))
    pupils = '' if populated else 'Inscrivez d’abord des élèves : les classes s’ouvrent à l’inscription.'
    graded = {pk: name for pk, name in populated.items() if kind_of_class(name) not in ('prescolaire', 'primaire')}

    def allowed(menu):
        return menu not in space.denied

    if allowed('parametrage'):
        done = [bool(school.onboarding_completed), bool(school.current_session_id)]
        yield step('annee', 'Année et types d’enseignement', sum(done), 2,
                   'Configuration enregistrée et année scolaire en cours choisie.', page('configuration'),
                   'Ouvrir la configuration', f'{space.session or "Année à choisir"} · {", ".join(offre.labels)}')
    if offre.trimestres and allowed('trimestres'):
        dated = [n for n, row in assistant.calendar.items() if row.start_date and row.end_date]
        shared = any(not row.institute_id for n, row in GradeDeadline.calendar(school).items() if n in dated)
        yield step('calendrier', 'Calendrier des trimestres', len(dated), 3,
                   'Trimestres de l’année en cours ayant un début et une fin.', page('grade_deadlines'), 'Fixer les dates',
                   'Calendrier commun de l’application, à vérifier pour votre école.' if shared else '')
    elif not offre.trimestres and allowed('parametrage'):
        dates = [getattr(config, 'rentree', None), getattr(config, 'fin', None)]
        yield step('calendrier', 'Dates de l’année', sum(map(bool, dates)), 2, 'Rentrée et fin d’année renseignées.',
                   page('configuration'), 'Fixer les dates', ' au '.join(day(d) for d in dates if d))
    if (offre.technique or offre.professionnel) and allowed('profs'):
        tracks = {t.pk: t for found in track_map(school).values() for t, _ in found}.values()
        yield step('filieres', 'Filières', sum(bool(t.subjects) for t in tracks), len(tracks),
                   'Filières proposées ayant au moins une matière.', page('filieres'), 'Ouvrir les filières',
                   plural(len(tracks), 'filière proposée', 'filières proposées') if tracks else 'Aucune filière décrite')
    if allowed('inscription'):
        yield step('niveaux', 'Niveaux et classes', len(levels), len(levels) or 1,
                   'Niveaux ayant au moins un élève cette année. Une classe s’ouvre à l’inscription de son premier élève.',
                   page('inscription_hub'), 'Inscrire des élèves',
                   f'{plural(len(populated), "classe ouverte", "classes ouvertes")} : {", ".join(levels)}' if levels else
                   'Niveaux proposés : ' + ', '.join(offre.levels[:12]) + ('…' if len(offre.levels) > 12 else ''))
    if offre.petits:
        small = [level for level in levels if level in primaire.LEVELS]
        known = {}
        for level, scale in PrimarySubject.objects.filter(institute=school).values_list('level', 'scale'):
            known[level] = known.get(level) or scale is not None or level in PRESCHOOL
        if allowed('notes'):
            yield step('baremes', 'Matières et barèmes du primaire' if offre.primaire else 'Domaines du préscolaire',
                       sum(bool(known.get(level)) for level in small), len(small),
                       'Niveaux avec au moins une matière notée, ou un domaine observé au préscolaire. Votre école fixe '
                       'les barèmes.', page('primaire_matieres'), 'Saisir les barèmes',
                       'Il manque : ' + ', '.join(level for level in small if not known.get(level))
                       if any(not known.get(level) for level in small) else '',
                       waiting='' if small else pupils or 'Aucun élève au primaire ou au préscolaire pour le moment.')
            groups = primaire.classes(space).values()
            yield step('maitres', 'Maîtres des classes', sum(bool(g.teacher) for g in groups), len(groups),
                       'Classes du préscolaire et du primaire ayant un maître désigné.', page('profs_hub'),
                       'Désigner les maîtres', waiting='' if groups else pupils or 'Aucun élève dans ces niveaux.')
    if offre.trimestres:
        nobody = '' if graded else pupils or 'Aucun élève dans une classe à moyennes trimestrielles.'
        programme = [row for row in assistant.programme if row[0] in graded]
        planned = {row[0] for row in programme}
        if allowed('profs'):
            missing = [name for pk, name in graded.items() if pk not in planned]
            yield step('matieres', 'Matières', len(planned), len(graded), 'Classes ayant au moins une matière au programme.',
                       page('matieres'), 'Ajouter les matières', 'Il manque : ' + ', '.join(missing[:8]) if missing else '',
                       waiting=nobody)
        empty = nobody or ('' if programme else 'Ajoutez d’abord les matières des classes.')
        if allowed('coefficients'):
            wanted = {(decouper(graded[dept])[0], subject) for dept, subject, _, _ in programme}
            fixed = {(decouper(graded[dept])[0], subject) for dept, subject, _, _ in programme
                     if (dept, subject) in assistant.weights}
            yield step('coefficients', 'Coefficients', len(fixed), len(wanted),
                       'Matières de chaque niveau ayant un coefficient enregistré. Sans réglage, une matière compte pour 1.',
                       page('subject_coefficients'), 'Fixer les coefficients', waiting=empty)
        if allowed('profs'):
            covered = {(dept, subject, term) for dept, _, subject, _, term in assistant.services}
            courses = {}
            for dept, subject, _, term in programme:
                courses.setdefault((dept, subject), []).append(
                    bool({(dept, subject, None), (dept, subject, term)} & covered))
            yield step('professeurs', 'Professeurs', sum(all(v) for v in courses.values()), len(courses),
                       'Matières de classe ayant un professeur affecté pour tous leurs trimestres.', page('pilotage'),
                       'Répartir les professeurs', waiting=empty)
    if space.finance:
        codes = {level: level_code(level) for level in levels}
        priced = set(FeeSchedule.objects.filter(
            institute=school, academic_session=space.session, status='active').values_list('level', flat=True))
        for name, label in FeeConfig.objects.filter(department__institute=school).values_list(
                'department__name', 'niveau_label'):
            priced.add(level_code(label or name))
        gaps = [level for level, code in codes.items() if code not in priced]
        yield step('frais', 'Frais de scolarité', len(codes) - len(gaps), len(codes),
                   'Niveaux ouverts ayant au moins un tarif enregistré.', page('fee_config'), 'Fixer les frais',
                   'Il manque : ' + ', '.join(gaps) if gaps else '', waiting=pupils)
    yield from exams(space, levels)


def exams(space, levels):
    """Une ligne par examen dont l'école a des candidats cette année."""
    if space.offre.primaire and 'CM2' in levels and 'notes' not in space.denied:
        rows = cepe_rows(space)
        yield step('cepe', 'Candidats au CEPE', sum(not row['missing'] for row in rows), len(rows),
                   'Élèves de CM2 ayant matricule, extrait de naissance et photo.', page('primaire_cepe'),
                   'Compléter les dossiers')
    if 'fiches_examens' not in space.denied:
        found = exam_gaps(space)
        for exam, title in (('BEPC', 'Candidats au BEPC'), ('BAC', 'Candidats au baccalauréat')):
            rows = [row for row in found if row['exam'] == exam]
            if rows:
                yield step(exam.lower(), title, sum(not row['missing'] for row in rows), len(rows),
                           'Élèves dont la fiche est complète et qui figurent dans la liste des candidats.',
                           page('fiches_examens'), 'Ouvrir les candidats')
    final = [level for level in levels if (item := parse(level)) and item.professional and any(
        t.levels[-1].casefold() == level.casefold() for t in Filiere.objects.filter(institute=space.school, active=True))]
    if final:
        row = step('diplomes', 'Examens professionnels', 0, 0, 'L’application ne tient pas encore de liste de candidats au '
                   'CAP, BEP, BT ou BP : aucun modèle officiel n’a été trouvé.', page('student_directory'),
                   'Voir les élèves', waiting='Classes de fin de formation : ' + ', '.join(final) + '. Suivez leur '
                   'inscription auprès de votre direction régionale.')
        yield row


@management_required
@never_cache
@require_GET
def preparer_annee(request):
    space = request.space
    rows = list(steps(space))
    return render(request, 'school_modules/enseignements/preparer.html', dict(
        space=space, steps=rows, done=sum(row['state'] == 'fait' for row in rows),
        next=next((row for row in rows if row['state'] in ('faire', 'cours')), None)))
