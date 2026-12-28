"""Formulaires publiés par la DESPS : préremplissage, PDF et suivi des démarches."""
from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from django_school_management.students.models import Student

from .formulaires_models import DemarcheOfficielle as Demarche
from .formulaires_pdf import COLUMNS, FOLDER, YEARS, Unprintable, fill
from .models import AnnualAcademicResult
from .school_profile import SchoolConfiguration
from .workspace import workspace

SITE = 'https://mena-desps.org/static/docs/fne/'
FORMS = {
    'immatriculation': {
        'titre': 'Demande d’immatriculation',
        'resume': 'Pour un élève qui vient d’un système scolaire étranger et n’a pas encore de matricule.',
        'campagne': 'Campagne 2026-2027', 'annee': 2026,
        'source': SITE + 'immatriculation/Fiches_demandes_de_matricules_26_27.pdf',
        'note': 'La DESPS demande une lettre manuscrite. La lettre imprimée sert de modèle à recopier à la main.',
        'pieces': [  # Manuel de procédure 2026-2027, page 3 du document, et liste de la page 1
            'Fiche de demande renseignée', 'Demande manuscrite adressée au ministre', 'Original de l’extrait d’acte de naissance',
            'Photocopie lisible du dernier bulletin 2025-2026 ou document en tenant lieu',
            'Attestation d’inscription (établissement privé)', 'Cursus scolaire certifié sincère',
            'Relevé de notes du CEPE ou document en tenant lieu',
        ],
        'documents': [('dossier', 'Dossier complet', (4, 3, 5, 0, 1)), ('fiche', 'Fiche de demande', (4,)),
                      ('lettre', 'Lettre au ministre', (3,)), ('cursus', 'Cursus scolaire', (5,)),
                      ('pieces', 'Liste des pièces', (0, 1))],
    },
    'renoncement': {
        'titre': 'Renoncement au statut affecté (RAF)',
        'resume': 'Pour un élève affecté de l’État que ses parents inscrivent dans un établissement privé, à leurs frais.',
        'campagne': 'Campagne 2026-2027', 'annee': 2026,
        'source': SITE + 'gen/Demande_RAF_GENERAL_2627.pdf',
        'note': 'Le parent signe, fait signer les deux établissements, puis dépose le dossier à la DRENA ou à la DDENA.',
        'pieces': ['Bulletin de l’année antérieure', 'Photocopie de la CNI du parent',
                   'Relevé du CEPE (ou du BEPC) et fiche d’affectation ou d’orientation'],
        'documents': [('fiche', 'Fiche de renoncement', (0,))],
    },
    'seconde': {
        'titre': 'Inscription en 2nde non orienté (2NO)',
        'resume': 'Pour un élève titulaire du BEPC, non orienté, qui s’inscrit en 2nde dans un établissement privé.',
        'campagne': 'Modèle sans année, joint à l’arrêté n° 0070 du 6 septembre 2017', 'annee': None,
        'source': SITE + 'gen/2no.pdf',
        'note': 'Le modèle renvoie aux textes de rentrée 2018-2019. Vérifiez auprès de la DRENA qu’il est toujours accepté.',
        'pieces': ['Photocopie de la CNI du demandeur', 'Fiche de cursus scolaire', 'Bulletins scolaires',
                   'Relevé de notes au BEPC de l’année écoulée', 'Fiche de calcul de la moyenne d’orientation (SYGDOB)'],
        'documents': [('fiche', 'Demande et arrêté', (0, 1))],
    },
}
# La page publique ne contient que des liens. Ces fiches n'ont pas été lues, elles ne sont pas reproduites.
TRANSFER_PAGE = 'https://mena-desps.org/view/fiche-demande-transfert/'
TRANSFER_LINKS = [(label, f'{SITE}transferts/26_27/{name}.pdf') for label, name in (
    ('Du privé au public', 'TRANSFERT_PV_PC'), ('Du privé au privé', 'TRANSFERT_PV_PV'),
    ('Du public au public', 'TRANSFERT_PUBLIC_PUBLIC'), ('Demande au ministre', 'LETTRE_AU_MINISTRE_2026'),
    ('Attestation de prise en charge', 'ATTESTATION_DE_PRISE_EN_CHARGE_2026_2027'),
    ('Procédure de traitement', 'Procedures_Transfert_DE'))]
# Page 2 du document d'immatriculation. Le manuel, page 3, donne une autre date de fin de traitement (19 novembre).
CALENDAR = [('Constitution des dossiers et saisie en ligne', 'du 24 août au 5 octobre 2026'),
            ('Dépôt et contrôle à la DRENAET ou DDENAET', 'du 31 août au 12 octobre 2026'),
            ('Consultation des matricules sur AGFNE', 'à partir du 20 octobre 2026')]
CLOSING = date(2026, 10, 12)

YES_NO = [('oui', 'Oui'), ('non', 'Non')]
CHECK, CHOICE, DATE = 'check', 'choice', 'date'
IDENTITY = [('nom', 'Nom'), ('prenoms', 'Prénoms')]
# clé, libellé, type, choix
FIELDS = {
    'immatriculation': [
        ('Établissement', [('drena', 'DRENAET'), ('ddena', 'DDENAET'), ('etablissement', 'Établissement'),
                           ('code', 'Code de l’établissement'), ('niveau', 'Niveau'), ('serie', 'Série (second cycle)'),
                           ('classe', 'Nom de la classe')]),
        ('Élève', [('numero', 'Code de la demande en ligne'), *IDENTITY, ('date_naissance', 'Date de naissance', DATE),
                   ('lieu', 'Lieu de naissance (ville, village ou commune)'),
                   ('ville_naissance', 'Sous-préfecture ou ville de naissance'), ('pays_naissance', 'Pays de naissance'),
                   ('acte_lieu', 'Acte de naissance : lieu d’établissement'), ('acte_numero', 'Acte : n° d’enregistrement'),
                   ('acte_date', 'Acte : date', DATE), ('genre', 'Genre', CHOICE, [('F', 'Féminin'), ('M', 'Masculin')]),
                   ('nationalite', 'Nationalité'), ('pere', 'Nom et prénoms du père'), ('mere', 'Nom et prénoms de la mère'),
                   ('contact', 'Contact du parent ou tuteur légal')]),
        ('Scolarité', [('cp1', 'Année d’entrée au CP1'), ('pays_precedent', 'Pays fréquenté en 2025-2026'),
                       ('precedent', 'Établissement fréquenté en 2025-2026'), ('niveau_precedent', 'Niveau en 2025-2026'),
                       ('serie_precedente', 'Série en 2025-2026'), ('redoublant', 'Redoublant cette année', CHOICE, YES_NO),
                       ('redoublees', 'Autres classes redoublées', CHECK,
                        [(n, n) for n in ('6ème', '5ème', '4ème', '3ème', '2nde', '1ère')]),
                       ('bepc', 'Titulaire du BEPC', CHOICE, YES_NO),
                       ('lv2', 'Langue vivante 2', CHOICE, [(n, n) for n in ('Aucune', 'Allemand', 'Espagnol', 'Autre')]),
                       ('lv2_autre', 'Autre langue vivante 2'),
                       ('epreuve', 'Épreuve physique', CHOICE, [('apte', 'Apte'), ('inapte', 'Inapte')])]),
        ('Signature', [('fait_a', 'Fait à')]),
    ],
    'renoncement': [
        ('Demandeur', [('demandeur', 'Nom et prénoms du demandeur'), ('contact', 'Contact'),
                       ('piece', 'Pièce d’identité fournie'), ('lien', 'Lien de parenté')]),
        ('Élève', [*IDENTITY, ('matricule', 'Matricule'), ('niveau', 'Niveau'), ('dfa', 'DFA')]),
        ('Établissements', [('origine', 'Établissement d’affectation ou d’orientation'), ('code_origine', 'Code d’origine'),
                            ('accueil', 'Établissement privé d’accueil'), ('code_accueil', 'Code de l’établissement d’accueil')]),
        ('Pièces et signature', [('pieces', 'Pièces jointes', CHECK, [
            ('bulletin', 'Bulletin de l’année antérieure'), ('cni', 'Photocopie CNI du parent'),
            ('releve', 'Relevé du CEPE ou du BEPC et fiche d’affectation')]), ('fait_a', 'Fait à')]),
    ],
    'seconde': [
        ('Demandeur', [('demandeur', 'Nom et prénoms du demandeur'), ('profession', 'Profession'), ('cni', 'N° de CNI'),
                       ('contact', 'Contact')]),
        ('Élève', [*IDENTITY, ('matricule', 'Matricule'), ('precedent', 'Établissement fréquenté l’année précédente'),
                   ('niveau_precedent', 'Classe précédente'), ('mo', 'Moyenne d’orientation (MO/20)')]),
        ('Établissement d’accueil', [('accueil', 'Établissement privé d’accueil'), ('code_accueil', 'Code'),
                                     ('serie', 'Série'), ('fait_a', 'Fait à')]),
    ],
}
# Rubriques vides sans que ce soit un oubli.
OPTIONAL = {'ddena', 'serie', 'serie_precedente', 'lv2_autre', 'redoublees', 'numero', 'pieces'}


def access(request):
    space = workspace(request)
    if not space.school or not space.desps:
        raise PermissionDenied
    return space


def known(value):
    """L'inscription enregistre « Non renseigné » quand un parent est inconnu."""
    value = str(value or '').strip()
    return '' if value.casefold().startswith('non renseign') or value in ('-', '—') else value


def prefill(space, student, slug, role=''):
    """Valeurs connues de l'école et clés à relire. Une information absente reste vide."""
    from .views_stats_inscription import _division

    school, person = space.school, student.admission_student
    profile = getattr(student, 'extended_profile', None)
    config = SchoolConfiguration.objects.filter(institute=school).first()
    session = student.ac_session or space.session
    year = session.year if session else None
    level, classe = _division(person.choosen_department.name, profile)
    level, _, serie = level.partition(' ')
    code, city = space.policy.official_code, config.ville if config else ''
    nom, _, prenoms = ' '.join(person.name.split()).partition(' ')
    check = {'nom', 'prenoms'}  # le dossier garde le nom complet dans un seul champ
    data = {'nom': nom, 'prenoms': prenoms, 'niveau': level, 'serie': serie, 'fait_a': city,
            'contact': student.guardian_mobile or person.guardian_mobile_number}

    results = {}
    for result in AnnualAcademicResult.objects.filter(
            institute=school, student=student, validation_status__in=['validated', 'corrected'],
    ).select_related('academic_session'):
        results[result.academic_session.year] = result
    last = results.get(year - 1) if year else None
    if last:
        before = {'niveau': last.level_code, 'etablissement': school.name, 'moyenne': last.mga}
    elif profile and year and timezone.localtime(student.created).date() >= date(year, 6, 1):
        # Dossier ouvert pour cette année : la fiche d'inscription décrit bien l'année précédente.
        before = {'niveau': known(profile.classe_anterieure), 'etablissement': known(profile.etablissement_anterieur),
                  'moyenne': profile.moyenne_passee}
        check |= {'precedent', 'niveau_precedent'}
    else:
        before = {}
    data.update(precedent=before.get('etablissement'), niveau_precedent=before.get('niveau'),
                serie_precedente=last.serie if last else '')

    if slug == 'immatriculation':
        demande = Demarche.objects.filter(institute=school, student=student, type=slug).exclude(statut='rejete').first()
        lv2 = profile.lv2 if profile else ''
        data.update(
            drena=space.policy.region, etablissement=school.name, code=code, classe=classe,
            numero=demande.numero if demande else '', date_naissance=person.date_of_birth, genre=person.gender,
            pere=known(person.fathers_name), mere=known(person.mothers_name),
            lieu=known(profile.lieu_naissance) if profile else '', nationalite=profile.nationalite if profile else '',
            # « Non » est la valeur par défaut de la fiche : elle ne prouve rien.
            redoublant='oui' if profile and profile.est_redoublant else '',
            lv2=lv2 if lv2 in ('', 'Allemand', 'Espagnol') else 'Autre',
            lv2_autre=lv2 if lv2 not in ('', 'Allemand', 'Espagnol') else '')
        check.add('nationalite')
        rows = {y: {'niveau': r.level_code, 'etablissement': school.name, 'tutelle': space.policy.region,
                    'moyenne': r.mga, 'ville': city} for y, r in results.items()}
        if year:
            rows.setdefault(year - 1, before)
            rows[year] = {'niveau': level, 'etablissement': school.name, 'tutelle': space.policy.region, 'ville': city}
        for y, row in rows.items():
            for column, value in row.items():
                if y in YEARS and value not in (None, ''):
                    data[f'cursus_{y}_{column}'] = str(value).replace('.', ',') if column == 'moyenne' else value
        if year != FORMS[slug]['annee']:
            # Les libellés imprimés visent 2025-2026 : ne pas y reporter une autre année.
            for key in ('precedent', 'niveau_precedent', 'serie_precedente'):
                data.pop(key)
    else:
        code_known = (student.registration_number or '').strip().upper()
        data['matricule'] = code_known if len(code_known) == 9 else ''
        kind = profile.correspondant_type if profile else ''
        data['demandeur'] = known({'PERE': person.fathers_name, 'MERE': person.mothers_name,
                                   'TUTEUR': profile.nom_tuteur if profile else ''}.get(kind))
        data['lien'] = {'PERE': 'père', 'MERE': 'mère', 'TUTEUR': 'tuteur'}.get(kind) if data['demandeur'] else ''
        data['profession'] = known(getattr(profile, 'profession_' + kind.lower())) if kind else ''
        check |= {'demandeur', 'lien', 'profession'}
        here = ('origine', 'code_origine') if role == 'origine' else ('accueil', 'code_accueil')
        data.update(zip(here, (school.name, code)))
        if slug == 'renoncement' and role != 'origine':
            data['origine'] = before.get('etablissement')
            check.add('origine')
    keys = {f[0] for _, fields in FIELDS[slug] for f in fields}
    data = {k: v for k, v in data.items() if v not in (None, '') and (k in keys or k.startswith('cursus_'))}
    return data, check & data.keys(), year


class AnswersForm(forms.Form):
    def __init__(self, *args, slug, **kwargs):
        super().__init__(*args, **kwargs)
        self.slug = slug
        for _, fields in FIELDS[slug]:
            for key, label, *kind in fields:
                kind, choices = (kind + [None, None])[:2]
                if kind == DATE:
                    field = forms.DateField(widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
                elif kind == CHOICE:
                    field = forms.ChoiceField(choices=[('', 'Laisser vide'), *choices])
                elif kind == CHECK:
                    field = forms.MultipleChoiceField(choices=choices, widget=forms.CheckboxSelectMultiple)
                else:
                    field = forms.CharField(max_length=255)
                field.label, field.required = label, False
                self.fields[key] = field
        if slug == 'immatriculation':
            for year in YEARS:
                for column, *_ in COLUMNS:
                    label = {'niveau': 'Cours ou niveau', 'etablissement': 'École ou établissement', 'tutelle': 'IEPP ou DRENET',
                             'moyenne': 'Moyenne annuelle', 'ville': 'Ville ou pays'}[column]
                    self.fields[f'cursus_{year}_{column}'] = forms.CharField(
                        max_length=255, required=False, widget=forms.TextInput(attrs={'aria-label': f'{label} {year}-{year + 1}'}))

    def sections(self):
        for title, fields in FIELDS[self.slug]:
            yield title, [self[f[0]] for f in fields]

    def cursus(self):
        if self.slug == 'immatriculation':
            for year in YEARS:
                yield f'{year}-{year + 1}', [self[f'cursus_{year}_{c[0]}'] for c in COLUMNS]

    def clean_cp1(self):
        value = self.cleaned_data['cp1']
        if value and not (value.isdigit() and 1980 <= int(value) <= timezone.localdate().year):
            raise ValidationError('Indiquez une année sur quatre chiffres.')
        return value

    def clean_mo(self):
        value = self.cleaned_data['mo'].replace(',', '.')
        try:
            if value and not 0 <= float(value) <= 20:
                raise ValueError
        except ValueError:
            raise ValidationError('La moyenne doit être comprise entre 0 et 20.') from None
        return value.replace('.', ',')

    def clean_matricule(self):
        value = self.cleaned_data['matricule'].upper()
        if value and len(value) != 9:
            raise ValidationError('Le formulaire officiel comporte neuf cases pour le matricule. Corrigez ou laissez vide.')
        return value

    def clean(self):
        data = super().clean()
        for key in ('date_naissance', 'acte_date'):
            if data.get(key) and data[key] > timezone.localdate():
                self.add_error(key, 'Cette date ne peut pas être future.')
        return data


def printed(slug, data, year):
    """Réponses telles qu'elles sont écrites sur le papier."""
    data = dict(data)
    data['eleve'] = f"{data.get('nom', '')} {data.get('prenoms', '')}".strip()
    born = data.pop('date_naissance', None)
    if born:
        today = timezone.localdate()
        data.update(jour=f'{born:%d}', mois=f'{born:%m}', an=f'{born:%Y}',
                    age=today.year - born.year - ((today.month, today.day) < (born.month, born.day)))
    data['date_lieu'] = ' à '.join(v for v in (f'{born:%d/%m/%Y}' if born else '', data.get('lieu')) if v)
    if data.get('acte_date'):
        data['acte_date'] = f"{data['acte_date']:%d/%m/%Y}"
    if data.get('lv2') != 'Autre':
        data.pop('lv2_autre', None)
    if slug == 'renoncement' and year:
        data.update(annee_debut=f'{year % 100:02}', annee_fin=f'{(year + 1) % 100:02}')
    return data


def alerts(slug, student, level, year):
    result = []
    if slug == 'immatriculation' and student.registration_number:
        result.append(f'Cet élève a déjà un matricule dans votre école ({student.registration_number}). '
                      'Cette demande concerne les élèves qui n’en ont pas.')
    if slug != 'immatriculation' and len(student.registration_number or '') != 9:
        result.append('Le matricule du dossier est absent ou ne correspond pas aux neuf cases du formulaire. Il est laissé vide.')
    if slug == 'seconde' and level != '2nde':
        result.append(f'Cet élève est en {level}. Cette demande concerne la 2nde.')
    elif level not in ('6ème', '5ème', '4ème', '3ème', '2nde', '1ère', 'Tle'):
        result.append('Ce formulaire est réservé à l’enseignement secondaire général.')
    expected = FORMS[slug]['annee']
    if expected and year != expected:
        result.append(f'Le modèle concerne l’année {expected}-{expected + 1}. Le dossier de l’élève est sur '
                      f'{f"{year}-{year + 1}" if year else "une année non renseignée"}. Vérifiez avant de l’utiliser.')
    if slug == 'immatriculation' and timezone.localdate() > CLOSING:
        result.append('Les dates de dépôt publiées sont dépassées. Demandez à la DRENAET ou DDENAET si elle accepte encore ce dossier.')
    return result


def _find(space, query):
    from .views_stats_inscription import student_matches

    matches = student_matches(query)
    students = space.current_students.order_by('admission_student__name', 'pk').select_related(None).select_related(
        'admission_student__choosen_department').only(
        'registration_number', 'temporary_id', 'roll', 'admission_student__name',
        'admission_student__choosen_department__name')
    found = []
    for student in students.iterator(chunk_size=500):
        if matches(student):
            found.append(student)
            if len(found) == 20:
                break
    return found


@login_required
@never_cache
@require_GET
def hub(request):
    space = access(request)
    slug = request.GET.get('formulaire', '')
    slug = slug if slug in FORMS else ''
    query = request.GET.get('q', '').strip()[:100]
    demarches = Demarche.objects.filter(institute=space.school, student__in=space.students).select_related(
        'student__admission_student__choosen_department')
    statut = request.GET.get('statut', '')
    if statut in Demarche.Statut.values:
        demarches = demarches.filter(statut=statut)
    return render(request, 'school_modules/formulaires/hub.html', {
        'space': space, 'forms': {key: item for key, item in FORMS.items() if key != 'seconde' or space.offre.secondaire}, 'slug': slug, 'query': query, 'found': _find(space, query) if slug and query else [],
        'transfer_page': TRANSFER_PAGE, 'transfer_links': TRANSFER_LINKS,
        'open_dossier': space.academic or space.enrollment, 'statuts': Demarche.Statut.choices, 'statut': statut,
        'demarches': Paginator(demarches, 25).get_page(request.GET.get('page')),
    })


@login_required
@require_GET
def blank(request, slug):
    access(request)
    if slug not in FORMS:
        raise Http404
    return FileResponse((FOLDER / f'{slug}.pdf').open('rb'), filename=f'desps-{slug}-vierge.pdf',
                        content_type='application/pdf')


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def prepare(request, slug, pk):
    space = access(request)
    if slug not in FORMS:
        raise Http404
    student = get_object_or_404(space.students.select_related('ac_session', 'extended_profile'), pk=pk)
    info = FORMS[slug]
    role = request.GET.get('role')
    if role not in ('origine', 'accueil'):
        profile = getattr(student, 'extended_profile', None)
        role = 'origine' if profile and profile.statut_affecte == 'Affecté' else 'accueil'
    data, check, year = prefill(space, student, slug, role)
    form = AnswersForm(request.POST or None, initial=data, slug=slug)
    if request.method == 'POST':
        if not space.can_print:
            raise PermissionDenied
        chosen = next((d for d in info['documents'] if d[0] == request.POST.get('document')), None)
        if not chosen:
            raise Http404
        if form.is_valid():
            try:
                content = fill(slug, printed(slug, form.cleaned_data, year), chosen[2],
                               f"{info['titre']} - {student.admission_student.name}",
                               f"{info['campagne']}. Modèle DESPS : {info['source']}")
            except Unprintable as error:
                for key, message in error.errors.items():
                    key = {'eleve': 'prenoms', 'date_lieu': 'lieu'}.get(key, key)
                    if message not in form.errors.get(key, []):
                        form.add_error(key if key in form.fields else None, message)
            else:
                response = HttpResponse(content, content_type='application/pdf')
                name = slugify(student.admission_student.name)[:60] or student.pk
                response['Content-Disposition'] = f'attachment; filename="{slug}-{chosen[0]}-{name}.pdf"'
                return response
    labels = {key: field.label for key, field in form.fields.items()}
    main = [f[0] for _, fields in FIELDS[slug] for f in fields]
    return render(request, 'school_modules/formulaires/preparer.html', {
        'space': space, 'student': student, 'slug': slug, 'info': info, 'form': form, 'role': role,
        'missing': [labels[k] for k in main if k not in data and k not in OPTIONAL],
        'check': [labels[k] for k in main if k in check], 'columns': ['Cours ou niveau', 'École ou établissement',
                                                                    'IEPP ou DRENET/DDENET', 'Moyenne annuelle', 'Ville ou pays'],
        'alerts': alerts(slug, student, data.get('niveau') or _level(student), year),
        'calendar': CALENDAR if slug == 'immatriculation' else [], **dossier_context(space, student, slug),
    })


def _level(student):
    from .views_stats_inscription import _division
    return _division(student.admission_student.choosen_department.name,
                     getattr(student, 'extended_profile', None))[0].partition(' ')[0]


class DemarcheForm(forms.ModelForm):
    class Meta:
        model = Demarche
        fields = ('type', 'date', 'numero', 'statut', 'matricule')
        widgets = {'date': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})}

    def clean_date(self):
        if self.cleaned_data['date'] > timezone.localdate():
            raise ValidationError('La date ne peut pas être future.')
        return self.cleaned_data['date']

    def clean_numero(self):
        numero = self.cleaned_data['numero'].strip().upper()
        if numero and Demarche.objects.filter(institute=self.instance.institute, numero=numero).exclude(
                pk=self.instance.pk).exists():
            raise ValidationError('Ce numéro de demande est déjà suivi dans votre école.')
        return numero

    def clean_matricule(self):
        return ''.join(self.cleaned_data['matricule'].split()).upper()

    def clean(self):
        data = super().clean()
        if data.get('matricule') and (data.get('type') != 'immatriculation' or data.get('statut') != 'valide'):
            self.add_error('matricule', 'Le matricule s’enregistre sur une demande d’immatriculation validée.')
        return data


def dossier_context(space, student, kind=None):
    """Bloc affiché dans le dossier de l'élève, pour les comptes autorisés aux démarches DESPS."""
    if not space.desps:
        return {}
    rows = list(Demarche.objects.filter(institute=space.school, student=student))
    for row in rows:
        row.form = DemarcheForm(instance=row, auto_id=f'demarche-{row.pk}-%s')
        row.propose = row.matricule and row.matricule != (student.registration_number or '').upper()
    return {'demarches': rows, 'demarche_form': DemarcheForm(auto_id='demarche-%s', initial={'type': kind}),
            'formulaires': FORMS,
            'can_assign': space.enrollment and space.can_edit}


@login_required
@require_POST
@transaction.atomic
def demarche(request, pk):
    """Ajoute ou modifie une démarche, ou reporte le matricule obtenu sur le dossier."""
    space = access(request)
    student = get_object_or_404(space.students, pk=pk)
    action, row = request.POST.get('action'), None
    if action != 'create':
        identifier = request.POST.get('demarche', '')
        row = get_object_or_404(Demarche.objects.select_for_update(), institute=space.school, student=student,
                                pk=identifier if identifier.isdigit() else 0)
    if not (space.can_edit if row else space.can_create):
        raise PermissionDenied
    # L'informaticien suit les démarches sans avoir accès au dossier scolaire.
    if space.academic or space.enrollment:
        target = redirect('school_modules:student_dossier', pk=pk)
    else:
        target = redirect('school_modules:formulaires_officiels')
    if action == 'matricule':
        if not space.enrollment:
            raise PermissionDenied
        if row.statut != 'valide' or not row.matricule:
            messages.error(request, 'Indiquez d’abord le matricule obtenu sur une demande validée.')
        elif Student._base_manager.exclude(pk=pk).filter(registration_number__iexact=row.matricule).exists():
            messages.error(request, 'Ce matricule est déjà attribué à un autre élève. Vérifiez-le sur AGFNE.')
        else:
            try:
                with transaction.atomic():
                    student.registration_number = row.matricule
                    student.save(update_fields=['registration_number'])
                messages.success(request, f'Matricule {row.matricule} enregistré sur le dossier de l’élève.')
            except IntegrityError:
                messages.error(request, 'Ce matricule vient d’être attribué à un autre élève.')
        return target
    form = DemarcheForm(request.POST, instance=row or Demarche(institute=space.school, student=student))
    if form.is_valid():
        form.instance.updated_by = request.user
        form.save()
        messages.success(request, 'Démarche enregistrée.')
        if form.instance.matricule and form.instance.matricule != (student.registration_number or '').upper():
            messages.info(request, 'Matricule obtenu : enregistrez-le sur le dossier de l’élève avec le bouton prévu.')
    else:
        for errors in form.errors.values():
            messages.error(request, errors[0])
    return target
