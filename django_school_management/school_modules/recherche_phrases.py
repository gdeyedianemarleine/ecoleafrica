"""Demander en français : des règles fixes lisent la phrase, sans service externe ni devinette.

Chaque critère compris est affiché. Un critère fermé au compte, ou une tournure ambiguë, donne une explication et
aucun résultat, jamais une liste approximative.
"""
import re
import unicodedata
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .assistant import CLASSROOM, TERMS, Assistant, available, blank, day, decimal, money, page
from .classes_ecole import ORDRE, classes_de, decouper, libelle, libelle_eleve, par_ordre
from .enseignements import PRESCHOOL, PRIMARY
from .models import DailyAttendance
from .planning import school_assignments
from .role_policy import LIMITS
from .school_setup import CYCLES
from .workspace import workspace

EXAMPLES = (
    ('Élèves', ('élèves de {classe} sans photo', 'filles de {classe}', 'redoublants', 'élèves sans matricule',
                'élèves sans contact', 'élèves sans date de naissance', 'non affectés de {classe}', 'élèves nommés Koné')),
    ('Vie scolaire', ('absents aujourd’hui', 'absents hier en {classe}', 'retards cette semaine')),
    ('Résultats', ('élèves à suivre', 'moyenne sous 10 au trimestre 1', 'moyenne de 15 ou plus en {classe}')),
    ('Finances', ('impayés {classe}',)),
    ('Technique et professionnel', ('élèves sans filière', 'élèves sans stage')),
    ('Professeurs', ('professeurs de {classe}', 'professeurs de mathématiques')),
    ('Examens', ('candidats au BEPC incomplets', 'candidats au BAC incomplets', 'candidats au CEPE incomplets')),
)
FILLER = set("""eleve eleves liste des de du d l la le les en qui sont ont est un une au aux a dans classe classes niveau
    montre montrer affiche afficher moi donne donner voir trouve trouver cherche chercher quels quelles quel quelle combien
    y il ayant avec et nomme nommee nommes nommees appele appelee tous toutes tout leur leurs enfants enfant pour svp
    veux je ecole cette annee""".split())
SPOKEN = ((r'\bsixiemes?\b|\b6\s*e\b', '6eme'), (r'\bcinquiemes?\b|\b5\s*e\b', '5eme'),
          (r'\bquatriemes?\b|\b4\s*e\b', '4eme'), (r'\btroisiemes?\b|\b3\s*e\b', '3eme'),
          (r'\bsecondes?\b|\b2de\b', '2nde'), (r'\bpremieres?\b|\b1re\b', '1ere'),
          (r'\bterminales?\b|\bterm\b', 'tle'), (r'\b([3-6])\s+eme\b', r'\1eme'), (r'\b([3-6])emes\b', r'\1eme'),
          (r'\b(c[pem])\s+([12])\b', r'\1\2'))
CYCLE_WORDS = {'maternelle': PRESCHOOL, 'prescolaire': PRESCHOOL, 'primaire': PRIMARY, 'college': CYCLES['Collège'],
               'lycee': CYCLES['Lycée']}


def fold(text):
    text = unicodedata.normalize('NFKD', text.replace('œ', 'oe')).encode('ascii', 'ignore').decode().casefold()
    return ' '.join(re.sub(r'[^a-z0-9,.<>=]+', ' ', text).split())


def spoken(text):
    """Texte replié. « 1er » et « 2e trimestre » sont lus avant les classes."""
    text = fold(text.replace('’', ' ').replace("'", ' '))
    text = re.sub(r'\b([123])\s*(?:er|ere|e|eme|nd|nde)?\s+trimestre\b', r'trimestre \1', text)
    text = re.sub(r'\bt([123])\b', r'trimestre \1', text)
    for pattern, value in SPOKEN:
        text = re.sub(pattern, value, text)
    return text


class Refused(Exception):
    """Phrase comprise mais sans réponse possible : le message est affiché tel quel."""


class Demand:
    def __init__(self, space, phrase):
        self.space, self.rest = space, ' ' + spoken(phrase) + ' '
        self.understood, self.kind, self.notes = [], 'eleves', {}
        self.assistant = Assistant(space)

    def take(self, pattern):
        """Lire puis retirer une tournure de la phrase."""
        found = re.search(rf'(?<= )(?:{pattern})(?= )', self.rest)
        if found:
            self.rest = f'{self.rest[:found.start()]} {self.rest[found.end():]}'
            self.rest = f' {" ".join(self.rest.split())} '
        return found

    def need(self, right, what):
        if not right:
            raise Refused(f'Votre compte n’a pas accès à : {what}.')

    # --- Lecture ---

    def run(self):
        space = self.space
        students = (self.assistant.pupils if space.role == 'teacher' else space.current_students.select_related(None))
        self.students = students.filter(is_dropped=False, is_alumni=False)
        if self.take(r'professeurs?|profs?|enseignants?|enseignantes?|maitres?|maitresses?'):
            return self.teachers()
        for rule in (self.exams, self.unpaid, self.follow, self.average, self.attendance, self.files, self.tracks,
                     self.profile, self.classroom):
            rule()
        self.names()
        if not self.understood:
            raise Refused('Aucun critère reconnu. Essayez l’une des formulations ci-dessous.')
        return self.students

    def keep(self, label, rule):
        self.understood.append(label)
        self.students = self.students.filter(rule)

    def exams(self):
        found = self.take(r'(?:candidats?|dossiers?)(?: (?:au|du|de))? (?P<exam>bepc|bac|baccalaureat|cepe)')
        if not found:
            return
        from .assistant_enseignements import cepe_rows, exam_gaps
        exam = 'BAC' if found['exam'].startswith('bac') else found['exam'].upper()
        only = bool(self.take(r'incomplets?|a completer|manquants?'))
        if exam == 'CEPE':
            self.need(self.space.can_grade, 'dossiers du CEPE')
            rows = cepe_rows(self.space)
        else:
            self.need(self.space.management and 'fiches_examens' not in self.space.denied, 'candidatures aux examens')
            rows = exam_gaps(self.space, [exam])
        rows = [row for row in rows if row['missing'] or not only]
        self.notes = {row['student'].pk: 'manque : ' + ', '.join(row['missing']) if row['missing'] else 'dossier complet'
                      for row in rows}
        self.keep(f'candidats au {exam}' + (' au dossier incomplet' if only else ''), Q(pk__in=self.notes))

    def unpaid(self):
        if not self.take(r'(?:eleves? )?(?:qui )?n ont (?:pas|rien) (?:encore )?paye|(?:en )?retards? de paiement|impayes?|'
                         r'debiteurs?|(?:qui )?doivent(?: de l argent)?'):
            return
        self.need(self.space.finance, 'paiements')
        from .suivi_eleves import owed
        debts = owed(self.space)
        self.notes = {pk: f'{money(amount)} en retard' for pk, amount in debts.items()}
        self.keep('en retard de paiement', Q(pk__in=list(debts)))

    def term(self):
        found = self.take(r'(?:au |du |le )?trimestre (?P<n>[123])')
        return int(found['n']) if found else self.assistant.term

    def follow(self):
        if not self.take(r'a suivre|en difficultes?|a risque'):
            return
        self.need(self.assistant.can_follow, 'élèves à suivre')
        term = self.term()
        found = self.assistant.watch(term)
        self.notes = {item['pk']: ' ; '.join(item['reasons']) for item in found}
        self.keep(f'à suivre au {TERMS[term]}', Q(pk__in=self.notes))

    def average(self):
        number = r'(?P<n>\d{1,2}(?:[.,]\d{1,2})?)(?: sur 20)?'
        low = r'(?:inferieures? a|sous|en dessous de|moins de|au dessous de|<)'
        high = r'(?:superieures? a|plus de|au dessus de|>)'
        found = self.take(rf'moyennes? (?:est |de |sont )?(?:(?P<low>{low})|(?P<high>{high})) {number}')
        at_least = None if found else self.take(rf'moyennes? (?:de |d )?(?:au moins )?{number}(?: ou plus| et plus)')
        found = found or at_least
        if not found:
            return
        self.need(self.space.can_grade, 'moyennes')
        if not self.space.offre.trimestres:
            raise Refused('Votre école note par compositions sur 10. Ouvrez « Élèves à suivre » ou le résultat annuel.')
        limit, term = Decimal(found['n'].replace(',', '.')), self.term()
        if limit > 20:
            raise Refused('Indiquez une moyenne entre 0 et 20.')
        values = {pk: row[term] for pk, row in self.assistant.averages([term]).items() if term in row}
        if at_least:
            kept, words = {pk: v for pk, v in values.items() if v >= limit}, 'd’au moins'
        elif found['low']:
            kept, words = {pk: v for pk, v in values.items() if v < limit}, 'inférieure à'
        else:
            kept, words = {pk: v for pk, v in values.items() if v > limit}, 'supérieure à'
        mine = ' dans vos matières' if self.assistant.teacher else ''
        self.notes = {pk: f'moyenne {decimal(value)}{mine}' for pk, value in kept.items()}
        self.keep(f'moyenne{mine} {words} {decimal(limit)} au {TERMS[term]}', Q(pk__in=self.notes))

    def attendance(self):
        found = self.take(r'(?P<late>(?:en )?retards?|retardataires?)|absents?|absentes?|absences?')
        if not found:
            return
        self.need(self.space.academic, 'appel et absences')
        today = self.assistant.today
        monday = today - timedelta(days=today.weekday())
        for pattern, start, end, label in (
                (r'avant hier', today - timedelta(days=2), today - timedelta(days=2), 'avant-hier'),
                (r'hier', today - timedelta(days=1), today - timedelta(days=1), 'hier'),
                (r'(?:de )?(?:la|cette) semaine', monday, today, 'cette semaine'),
                (r'(?:de )?(?:ce|du) mois(?: ci)?', today.replace(day=1), today, 'ce mois-ci'),
                (r'(?:d )?aujourd hui|ce jour', today, today, 'aujourd’hui')):
            if self.take(pattern):
                break
        late = bool(found['late'])
        status = [DailyAttendance.Status.LATE] if late else [
            DailyAttendance.Status.ABSENT, DailyAttendance.Status.EXCUSED]
        records = DailyAttendance.objects.filter(institute=self.space.school, day__range=(start, end), status__in=status)
        dates = {}
        for pk, moment in records.filter(student__in=self.students.values('pk')).order_by('day').values_list(
                'student_id', 'day'):
            dates.setdefault(pk, []).append(moment)
        self.notes = {pk: ('retard' if late else 'absence') + ' : ' + ', '.join(map(day, days[-5:]))
                      for pk, days in dates.items()}
        self.keep(('en retard ' if late else 'absents ') + label + ' selon l’appel', Q(pk__in=self.notes))

    def files(self):
        contact = blank('guardian_mobile', 'admission_student__guardian_mobile_number', *(
            'extended_profile__' + name for name in (
                'contact_pere', 'contact_mere', 'contact_tuteur', 'whatsapp_correspondant')))
        gaps = ((r'photos?', 'photo', blank('admission_student__photo')),
                (r'matricules?', 'matricule', blank('registration_number')),
                (r'contacts?(?: des)?(?: parents?)?|telephones?|numeros?(?: de telephone)?', 'contact parent', contact),
                (r'dates? de naissance', 'date de naissance', Q(admission_student__date_of_birth=None)))
        for pattern, label, rule in gaps:
            found = self.take(rf'(?P<w>sans|avec) (?:de |leur )?(?:{pattern})')
            if found:
                absent = found['w'] == 'sans'
                self.keep(f'{found["w"]} {label}', rule if absent else ~rule)

    def tracks(self):
        if self.take(r'sans (?:filieres?|specialites?)'):
            from .assistant_enseignements import track_map, trained
            known = track_map(self.space.school)
            orphans = [pk for pk, level in trained(self.assistant).items() if level.casefold() not in known]
            self.keep('sans filière (classes techniques et professionnelles)', Q(**{CLASSROOM + '__in': orphans}))
        if self.take(r'sans stages?'):
            from .assistant_enseignements import missing_internships
            self.need(self.space.enrollment, 'stages')
            rows = missing_internships(self.space, self.assistant.classes)
            self.keep('sans stage, alors que leur filière en prévoit un', Q(pk__in=rows.values('pk')))

    def profile(self):
        if self.take(r'filles?'):
            self.keep('filles', Q(admission_student__gender__iexact='F'))
        elif self.take(r'garcons?'):
            self.keep('garçons', Q(admission_student__gender__iexact='M'))
        found = self.take(r'(?P<no>non |pas )?redoublante?s?')
        if found:
            rule = Q(extended_profile__est_redoublant=True)
            self.keep('non redoublants' if found['no'] else 'redoublants', ~rule if found['no'] else rule)
        found = self.take(r'(?P<no>non |pas )?affectee?s?')
        if found:
            self.keep('non affectés' if found['no'] else 'affectés',
                      Q(extended_profile__statut_affecte='Non Affecté' if found['no'] else 'Affecté'))

    def places(self, options):
        """Classes et niveaux nommés. `options` : classes visibles {value, label}."""
        labels = sorted(((spoken(row['label']), row) for row in options), key=lambda pair: -len(pair[0]))
        levels = {spoken(level): level for level in ORDRE}
        levels.update({spoken(decouper(row['label'])[0]): decouper(row['label'])[0] for row in options})
        chosen, names = [], []
        while True:
            for text, row in labels:
                if self.take(re.escape(text)):
                    chosen.append(row)
                    names.append(row['label'])
                    break
            else:
                for text in sorted(levels, key=len, reverse=True):
                    if self.take(re.escape(text)):
                        name = levels[text]
                        chosen += [row for row in options if spoken(decouper(row['label'])[0]) == text]
                        names.append(name)
                        break
                else:
                    found = self.take(r'(?P<grade>2nde|1ere|tle)') or self.take('|'.join(CYCLE_WORDS))
                    if not found:
                        break
                    word = found[0]
                    chosen += [row for row in options if (
                        decouper(row['label'])[0] in CYCLE_WORDS[word] if word in CYCLE_WORDS
                        else spoken(row['label']).split()[0] == word)]
                    names.append({'2nde': '2nde', '1ere': '1ère', 'tle': 'Terminale'}.get(word, word))
            self.take(r'et|ou|,')
        return chosen, names

    def classroom(self):
        chosen, names = self.places(classes_de(self.space.current_students if self.space.role != 'teacher'
                                               else self.assistant.pupils))
        if not names:
            return
        rule = Q(pk__in=[])
        for row in chosen:
            pk, _, section = row['value'].partition(':')
            place = Q(**{CLASSROOM: int(pk)})
            if ':' in row['value']:
                place &= Q(extended_profile__classe_indice=section) if section else (
                    Q(extended_profile=None) | Q(extended_profile__classe_indice=''))
            rule |= place
        self.keep('en ' + ', '.join(dict.fromkeys(names)) + ('' if chosen else ' (aucune classe ouverte)'), rule)

    def names(self):
        """Ce qui reste est cherché dans les noms, et le dit."""
        words = re.findall(r'[a-z0-9]+', self.rest)
        if set(words) & {'pas', 'sauf', 'ni', 'hors', 'ou', 'non', 'sans', 'moins', 'plus'}:
            raise Refused('Cette tournure n’est pas comprise en entier : « ' + self.rest.strip() + ' ». '
                          'Séparez votre demande ou reprenez une formulation ci-dessous.')
        words = [word for word in words if word not in FILLER]
        if words:
            from .views_stats_inscription import student_matches
            matches = student_matches(' '.join(words))
            found = [s.pk for s in self.students.select_related('admission_student').only(
                'registration_number', 'temporary_id', 'roll', 'admission_student__name').iterator(chunk_size=500)
                if matches(s)]
            self.keep(f'nom ou matricule contenant « {" ".join(words)} »', Q(pk__in=found))
        elif not self.understood and self.rest.split() and {'eleve', 'eleves'} & set(self.rest.split()):
            self.understood.append('tous les élèves de l’année')

    def teachers(self):
        """Professeurs par classe et par matière, d'après les affectations."""
        self.kind = 'professeurs'
        space = self.space
        self.need(space.management and 'profs' not in space.denied, 'professeurs')
        departments = list(par_ordre(space.populated_departments()))
        options = [dict(value=d.pk, label=libelle(d.name)) for d in departments]
        chosen, names = self.places(options)
        links = school_assignments(space.school).filter(Q(batch=None) | Q(batch__year=space.session))
        label = 'professeurs'
        if names:
            ids = [row['value'] for row in chosen]
            links = links.filter(Q(department__in=ids) | Q(department=None, batch__department__in=ids))
            label += ' de ' + ', '.join(dict.fromkeys(names)) + ('' if ids else ' (aucune classe ouverte)')
        words = [w for w in re.findall(r'[a-z0-9]+', self.rest) if w not in FILLER]
        found = {}
        wanted = ' '.join(words)
        from .disciplines import identify
        target = identify(wanted) if wanted else None
        for item in links:
            entry = identify(item.subject.name)
            if wanted and not (target and entry == target) and wanted not in fold(item.subject.name) and (
                    wanted not in fold(item.teacher.name)):
                continue
            row = found.setdefault(item.teacher_id, dict(name=item.teacher.name, courses=set()))
            place = item.department or (item.batch and item.batch.department)
            row['courses'].add(item.subject.name + (f' ({place.nom_classe})' if place else ''))
        if wanted:
            label += f', matière ou nom contenant « {wanted} »'
        self.understood.append(label)
        return sorted((dict(name=row['name'], note=', '.join(sorted(row['courses'])), url=page('profs_hub'))
                       for row in found.values()), key=lambda row: row['name'])


def can_ask(space):
    """Menu fermé par la direction : fermé ici aussi. Un professeur n'a jamais ce menu mais garde sa recherche."""
    return available(space) and ('recherche' not in space.denied or space.role in LIMITS)


def examples(space):
    """Formulations utiles à ce compte et à cette école."""
    offre = space.offre
    shown = {'Finances': space.finance, 'Vie scolaire': space.academic, 'Examens': space.management and offre.examens,
             'Résultats': space.can_grade, 'Professeurs': space.management and 'profs' not in space.denied,
             'Technique et professionnel': offre.technique or offre.professionnel}
    names = [name for name in space.populated_departments().values_list('name', flat=True)[:1]]
    sample = libelle(names[0]) if names else offre.exemple
    for title, phrases in EXAMPLES:
        if not shown.get(title, True):
            continue
        kept = [text for text in phrases if not (
            ('BEPC' in text or 'BAC' in text) and not any(exam in text for exam in offre.fiches)
            or 'CEPE' in text and not offre.primaire or 'moyenne' in text and not offre.trimestres
            or 'à suivre' in text and not (space.management or space.role == 'teacher')
            or 'mathématiques' in text and not offre.trimestres)]
        if kept:
            yield title, [text.format(classe=sample) for text in kept]


@login_required
@never_cache
@require_GET
def demander(request):
    space = workspace(request)
    if not can_ask(space):
        raise PermissionDenied
    phrase = ' '.join(request.GET.get('q', '').split())[:200]
    context = dict(space=space, phrase=phrase, examples=list(examples(space)))
    if phrase:
        demand = Demand(space, phrase)
        try:
            results = demand.run()
        except Refused as exc:
            context['refused'] = str(exc)
        else:
            if demand.kind == 'eleves':
                results = results.select_related(CLASSROOM, 'extended_profile').order_by('admission_student__name', 'pk')
            rows = Paginator(results, 25).get_page(request.GET.get('page'))
            opens = space.academic or space.enrollment
            lines = rows if demand.kind != 'eleves' else [dict(
                name=s.admission_student.name, classe=libelle_eleve(s), number=s.registration_number,
                note=demand.notes.get(s.pk, ''),
                url=page('student_dossier', s.pk) if opens else page('student_statement', s.pk)) for s in rows]
            context.update(page_obj=rows, lines=lines, count=rows.paginator.count, kind=demand.kind)
        context['understood'] = demand.understood
    return render(request, 'school_modules/enseignements/demander.html', context)
