"""Règles partagées par l’assistant web et la commande configurer_ecole."""
from io import BytesIO
from string import ascii_uppercase
from uuid import uuid4
import re

from PIL import Image, ImageOps
from django import forms
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django_countries import countries

from django_school_management.academics.models import AcademicSession, Batch, Semester
from django_school_management.curriculum.models import Curriculum
from django_school_management.institute.models import InstituteProfile
from .models import CashRegisterSession, GradeDeadline, SchoolConfiguration, SchoolPolicy
from .niveaux import BAC, GENERAL, LEGACY, TECHNICAL, TYPES, VOCATIONAL, parse, rank

CYCLES = {
    'Préscolaire': ['PS', 'MS', 'GS'],
    'Primaire': ['CP1', 'CP2', 'CE1', 'CE2', 'CM1', 'CM2'],
    'Collège': ['6ème', '5ème', '4ème', '3ème'],
    'Lycée': ['2nde A', '2nde C', '2nde D', '2nde AB', '1ère A', '1ère B', '1ère C', '1ère D',
              'Tle A', 'Tle B', 'Tle C', 'Tle D'],
}
# Conserver les identifiants classe_N déjà utilisés par les formulaires de configuration.
LEVELS = [level for values in CYCLES.values() for level in values if level != '2nde D'] + ['2nde D']
SECTIONS = [
    ('Identité', 'Établissement et administration',
     'nom logo devise titre_portail entete creation type_etablissement types_enseignement secteur code_desps drena inspection directeur fondateur'),
    ('Coordonnées', 'Contact et localisation',
     'pays ville commune adresse boite_postale telephone secondaire email site latitude longitude'),
    ('Scolarité', 'Année scolaire et classes', 'annee rentree fin nommage programme niveaux_programme'),
    ('Juridique', 'Situation juridique et fiscale',
     'raison_sociale forme agrement date_agrement rccm contribuable cnps regime'),
    ('Finances', 'Gestion financière · FCFA',
     'exercice exercice_debut exercice_fin comptable banque titulaire paiement'),
]
PROFILE = dict(nom='name', titre_portail='site_title', entete='site_header', devise='motto', creation='date_of_estashment', type_etablissement='institute_type',
               pays='country', programme='curriculum')
POLICY = dict(secteur='sector', code_desps='official_code', drena='region', email='contact', exercice='finance_mode')


def indices(nommage, nombre):
    return list(ascii_uppercase[:nombre]) if nommage == 'lettres' else [str(n+1) for n in range(nombre)]


def school_session(school):
    if school.current_session_id:
        return school.current_session
    batch = Batch.objects.filter(department__institute=school).select_related('year').order_by('-year__year').first()
    return batch.year if batch else None


def teaching_types(school):
    """Types d’enseignement déclarés. Sans choix explicite, l’ancien réglage reste valable."""
    config = SchoolConfiguration.objects.filter(institute=school).values('types_enseignement', 'enseignement').first()
    if not config:
        return GENERAL
    return config['types_enseignement'] or LEGACY.get(config['enseignement'], GENERAL)


def levels_for(school):
    """Niveaux proposés par l’école : types déclarés, filières actives et classes déjà ouvertes."""
    from .technique_models import Filiere
    from .views_stats_inscription import _division

    types = teaching_types(school)
    cycles = {'prescolaire': ('Préscolaire',), 'primaire': ('Primaire',), 'secondaire': ('Collège', 'Lycée')}
    wanted = {level for key in types for cycle in cycles.get(key, ()) for level in CYCLES[cycle]}
    tracks = list(Filiere.objects.filter(institute=school, active=True))
    if 'technique' in types:
        wanted.update(TECHNICAL)
    if 'professionnel' in types:
        # Les années sans spécialité disparaissent dès que l’école décrit ses filières du même diplôme.
        described = {track.diplome for track in tracks}
        wanted.update(level for level in VOCATIONAL if level.split()[0] not in described)
    for track in tracks:
        if ('professionnel' if track.diplome != BAC else 'technique') in types:
            wanted.update(track.levels)
    opened = {_division(name)[0] for name in school.departments.values_list('name', flat=True)}
    opened.update((class_plan(school) or {}).get('plan', ()))
    wanted.update(level for level in opened if level in LEVELS or parse(level))
    return [level for level in LEVELS if level in wanted] + sorted(wanted.difference(LEVELS), key=rank)


def class_plan(school):
    return SchoolConfiguration.objects.filter(institute=school).values('nommage', 'plan').first()


def class_name(level, index):
    return f'{level} {index}'.strip()


def save_logo(school, config, image):
    if not image:
        return
    from django_school_management.students.portrait_storage import SchoolStorage
    key = 'identite/' + uuid4().hex + '.png'
    config.logo_png = image
    if isinstance(school.logo.storage, SchoolStorage):
        school.logo.name = 'institute/' + key
    else:
        school.logo.save(key, ContentFile(image), save=False)
    config.logo_key = school.logo.name


def closing_refusal(space, mode):
    """Changer la situation de l'exercice relève de la direction et suppose des caisses comptées."""
    if not mode or mode == space.policy.finance_mode:
        return ''
    if not space.management:
        return 'Seule la direction peut clôturer ou rouvrir l’exercice.'
    if mode == 'closed':
        tills = list(CashRegisterSession.objects.filter(institute=space.school, status='open').select_related('opened_by'))
        if tills:
            names = ', '.join(sorted({t.opened_by.get_full_name() or t.opened_by.username for t in tills if t.opened_by}))
            return f'Clôturez d’abord les caisses ouvertes ({names or len(tills)}).'
    return ''


class SchoolForm(forms.ModelForm):
    nom = forms.CharField(label='Nom officiel', max_length=255)
    logo = forms.FileField(label='Logo public · PNG, JPEG ou WebP, 2 Mo maximum', required=False,
                           widget=forms.FileInput(attrs={'accept':'image/jpeg,image/png,image/webp'}))
    titre_portail = forms.CharField(label='Titre du portail', max_length=100, required=False)
    entete = forms.CharField(label='En-tête du portail', max_length=100, required=False)
    devise = forms.CharField(label='Devise', max_length=255, required=False)
    creation = forms.DateField(label='Date de création', required=False)
    type_etablissement = forms.ChoiceField(label='Type d’établissement', choices=[
        ('school','École, collège ou lycée'), ('madrasah','École franco-arabe'),
        ('polytechnic','Établissement technique organisé en deux semestres')])
    types_enseignement = forms.MultipleChoiceField(
        label='Types d’enseignement proposés', choices=TYPES, required=False, widget=forms.CheckboxSelectMultiple)
    secteur = forms.ChoiceField(label='Statut administratif', choices=[('', 'Sélectionner un statut'), *SchoolPolicy._meta.get_field('sector').choices])
    code_desps = forms.CharField(label='Code officiel MENA / DESPS', max_length=32, required=False)
    drena = forms.CharField(label='Direction régionale (DRENA)', max_length=120, required=False)
    email = forms.EmailField(label='Adresse e-mail administrative', required=False, max_length=254)
    pays = forms.ChoiceField(label='Pays', choices=countries)
    annee = forms.IntegerField(label='Année de début', min_value=1900, max_value=2199)
    exercice = forms.ChoiceField(label='Situation financière', choices=SchoolPolicy._meta.get_field('finance_mode').choices)
    programme = forms.ModelChoiceField(label='Programme scolaire', queryset=Curriculum.objects.filter(is_active=True),
                                       required=False, empty_label='Sans programme associé')
    niveaux_programme = forms.MultipleChoiceField(label='Charger les matières du programme pour les niveaux',
        required=False, choices=[(str(n), f'Niveau {n}') for n in range(1,13)], widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = SchoolConfiguration
        exclude = ('institute','plan')

    def __init__(self, space, *args, **kwargs):
        self.space = space
        self.new_year = ''
        school = space.school
        config = SchoolConfiguration.objects.filter(institute=school).first() or SchoolConfiguration(institute=school)
        initial = {k:getattr(school,v) for k,v in PROFILE.items()}
        for key in ('titre_portail', 'entete'):
            if initial[key] == school._meta.get_field(PROFILE[key]).get_default():
                initial[key] = ''
        policy = space.policy
        initial.update({k:getattr(policy,v) for k,v in POLICY.items()})
        today = timezone.localdate()
        session = school_session(school)
        initial.update(pays=str(school.country or 'CI'), type_etablissement=school.institute_type or 'school',
                       annee=session.year if session else today.year-int(today.month<9),
                       nommage=config.nommage or 'lettres', enseignement=config.enseignement or 'general',
                       types_enseignement=teaching_types(school))
        super().__init__(*args, instance=config, initial=initial, **kwargs)
        level = space.offre.exemple.rpartition(' ')[0]
        self.fields['nommage'].choices = [('lettres', f'Lettres · {level} A, {level} B'),
                                          ('chiffres', f'Chiffres · {level} 1, {level} 2')]
        # Ancien choix unique, encore accepté des fichiers de configuration.
        self.fields['enseignement'].required = False
        for field in self.fields.values():
            if isinstance(field, forms.DateField):
                field.widget = forms.DateInput(format='%Y-%m-%d', attrs={'type':'date'})

    def sections(self):
        for title, heading, keys in SECTIONS:
            yield title, heading, [self[key] for key in keys.split()]

    def clean_logo(self):
        upload = self.cleaned_data.get('logo')
        if not upload:
            return None
        if upload.size > 2*1024*1024:
            raise forms.ValidationError('Le logo dépasse 2 Mo.')
        try:
            with Image.open(upload, formats=['PNG','JPEG','WEBP']) as image:
                if image.width * image.height > 12000000:
                    raise ValueError
                image.thumbnail((600,600))
                result = BytesIO()
                ImageOps.exif_transpose(image).convert('RGBA').save(result,'PNG')
                return result.getvalue()
        except (Image.DecompressionBombError, OSError, ValueError, SyntaxError):
            raise forms.ValidationError('Le logo doit être une image valide de 12 mégapixels au maximum.')

    def _clean_types(self, data):
        types, single = data.get('types_enseignement') or [], data.get('enseignement')
        if types:
            data['enseignement'] = (
                'mixte' if 'technique' in types and set(types) & set(GENERAL) else
                'technique' if 'technique' in types else 'professionnel' if 'professionnel' in types else
                next((v for v in (single, self.initial['enseignement']) if v in ('specialise', 'autre')), 'general'))
        elif not single:
            self.add_error('types_enseignement', 'Choisissez au moins un type d’enseignement.')
        elif single == self.initial['enseignement']:
            data['types_enseignement'] = self.instance.types_enseignement

    def clean_code_desps(self):
        code = self.cleaned_data['code_desps'].upper()
        if code and SchoolPolicy.objects.filter(official_code__iexact=code).exclude(institute=self.space.school).exists():
            raise forms.ValidationError('Ce code officiel est déjà utilisé.')
        return code

    def clean(self):
        data = super().clean()
        self._clean_types(data)
        for field in ('telephone','secondaire'):
            value = data.get(field)
            if value and not re.fullmatch(r'\+?[0-9]{7,15}', re.sub(r'[ .()-]', '', value)):
                self.add_error(field, 'Saisissez un numéro de téléphone valide.')
        for key in ('creation','date_agrement'):
            if data.get(key) and data[key] > timezone.localdate():
                self.add_error(key, 'La date ne peut pas être future.')
        for start, end in [('rentree','fin'), ('exercice_debut','exercice_fin')]:
            if data.get(start) and data.get(end) and data[end] <= data[start]:
                self.add_error(end, 'La fin doit être postérieure au début.')
        year = data.get('annee')
        for key in ('rentree','fin'):
            if year and data.get(key) and data[key].year not in (year,year+1):
                self.add_error(key, 'Cette date ne correspond pas à l’année scolaire.')
        if (data.get('latitude') is None) != (data.get('longitude') is None):
            self.add_error('latitude','Renseignez les deux coordonnées GPS ou laissez-les vides.')
        for key, bound in [('latitude',90),('longitude',180)]:
            if data.get(key) is not None and abs(data[key]) > bound:
                self.add_error(key, f'La valeur doit être comprise entre −{bound} et {bound}.')
        refusal = closing_refusal(self.space, data.get('exercice'))
        if refusal:
            self.add_error('exercice', refusal)
        if data.get('niveaux_programme') and not data.get('programme'):
            self.add_error('programme','Sélectionnez le programme à charger.')
        if data.get('niveaux_programme') and not self.space.school.departments.exists():
            self.add_error('niveaux_programme',
                           'Inscrivez d’abord des élèves : les matières se chargent pour les classes ouvertes.')
        if self.space.permissions and not self.space.permissions.can_create:
            if data.get('nommage') != self.instance.nommage or data.get('niveaux_programme'):
                self.add_error('nommage', 'Droit de création requis pour changer l’indice des classes ou charger les matières.')
        return data

    @transaction.atomic
    def apply(self):
        if not self.is_valid():
            raise ValueError('Configuration invalide.')
        data, user = self.cleaned_data, self.space.user
        school = InstituteProfile.objects.select_for_update().get(pk=self.space.school.pk,active=True)
        config = self.save(commit=False)
        for k,v in PROFILE.items():
            value = data[k]
            if k in ('titre_portail', 'entete') and not value:
                value = data['nom'][:100]
            setattr(school, v, value)
        previous = school.current_session_id
        school.current_session, _ = AcademicSession.objects.get_or_create(year=data['annee'], defaults={'created_by':user})
        config.updated_by = user
        save_logo(school, config, data['logo'])
        config.save()
        SchoolPolicy.objects.update_or_create(institute=school, defaults={
            **{v:data[k] for k,v in POLICY.items()}, 'updated_by':user})
        for n in (1,2,3):
            Semester.objects.get_or_create(number=n, defaults={'created_by':user})
        if data['niveaux_programme']:
            from django_school_management.curriculum.helpers import load_subjects_from_curriculum
            result = load_subjects_from_curriculum(school, school.curriculum, list(map(int,data['niveaux_programme'])), user)
            if result.get('errors'):
                raise forms.ValidationError('Chargement des matières impossible. Vérifiez le programme choisi.')
        school.onboarding_completed = True
        school.save(update_fields=[*PROFILE.values(),'logo','current_session','onboarding_completed'])
        if previous and previous != school.current_session_id:
            self.new_year = 'fermés' if GradeDeadline.change_year(school) else 'rouverts'
