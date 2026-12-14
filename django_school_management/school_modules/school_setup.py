"""Règles partagées par l’assistant web et la commande configurer_ecole."""
from io import BytesIO
from string import ascii_uppercase
from uuid import uuid4
import re

from PIL import Image, ImageOps
from django import forms
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django_countries import countries

from django_school_management.academics.models import AcademicSession, Batch, Department, Semester
from django_school_management.curriculum.models import Curriculum
from django_school_management.institute.models import InstituteProfile
from .models import SchoolConfiguration, SchoolPolicy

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
     'nom logo devise titre_portail entete creation type_etablissement enseignement secteur code_desps drena inspection directeur fondateur'),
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


def class_plan(school):
    return SchoolConfiguration.objects.filter(institute=school).values('nommage', 'plan').first()


def class_name(level, index):
    return f'{level} {index}'.strip()


def configured_classes(school):
    config = class_plan(school)
    if not config:
        return {}
    return {class_name(level, index): (level, index)
            for level, count in config['plan'].items() for index in indices(config['nommage'], count)}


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


class SchoolForm(forms.ModelForm):
    nom = forms.CharField(label='Nom officiel', max_length=255)
    logo = forms.FileField(label='Logo public · PNG, JPEG ou WebP, 2 Mo maximum', required=False,
                           widget=forms.FileInput(attrs={'accept':'image/jpeg,image/png,image/webp'}))
    titre_portail = forms.CharField(label='Titre du portail', max_length=100, required=False)
    entete = forms.CharField(label='En-tête du portail', max_length=100, required=False)
    devise = forms.CharField(label='Devise', max_length=255, required=False)
    creation = forms.DateField(label='Date de création', required=False)
    type_etablissement = forms.ChoiceField(label='Type d’établissement', choices=[
        ('school','École, collège ou lycée'), ('madrasah','École franco-arabe'), ('polytechnic','Institut polytechnique')])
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
                       nommage=config.nommage or 'lettres', enseignement=config.enseignement or 'general')
        super().__init__(*args, instance=config, initial=initial, **kwargs)
        for field in self.fields.values():
            if isinstance(field, forms.DateField):
                field.widget = forms.DateInput(format='%Y-%m-%d', attrs={'type':'date'})
        for i, level in enumerate(LEVELS):
            self.fields[f'classe_{i}'] = forms.IntegerField(label=level, required=False, min_value=0, max_value=26,
                initial=config.plan.get(level), widget=forms.NumberInput(attrs={'placeholder':'0', 'data-level':level}))

    def sections(self):
        for title, heading, keys in SECTIONS:
            yield title, heading, [self[key] for key in keys.split()]

    def cycles(self):
        for name, levels in CYCLES.items():
            yield name, [self[f'classe_{LEVELS.index(level)}'] for level in levels]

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

    def clean_code_desps(self):
        code = self.cleaned_data['code_desps'].upper()
        if code and SchoolPolicy.objects.filter(official_code__iexact=code).exclude(institute=self.space.school).exists():
            raise forms.ValidationError('Ce code officiel est déjà utilisé.')
        return code

    def clean(self):
        data = super().clean()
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
        if data.get('niveaux_programme') and not data.get('programme'):
            self.add_error('programme','Sélectionnez le programme à charger.')
        self.plan = {level:data[f'classe_{i}'] for i,level in enumerate(LEVELS) if data.get(f'classe_{i}')}
        if self.space.permissions and not self.space.permissions.can_create:
            if self.plan != self.instance.plan or data.get('nommage') != self.instance.nommage or data.get('niveaux_programme'):
                self.add_error('nommage', 'Droit de création requis pour modifier le plan ou charger les matières.')
        if sum(self.plan.values()) > 200:
            self.add_error('nommage', 'Le plan dépasse 200 classes.')
        return data

    def planned_names(self):
        return [class_name(level,i) for level,n in self.plan.items()
                for i in indices(self.cleaned_data['nommage'],n)]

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
        school.current_session, _ = AcademicSession.objects.get_or_create(year=data['annee'], defaults={'created_by':user})
        config.plan, config.updated_by = self.plan, user
        save_logo(school, config, data['logo'])
        config.save()
        SchoolPolicy.objects.update_or_create(institute=school, defaults={
            **{v:data[k] for k,v in POLICY.items()}, 'updated_by':user})
        for n in (1,2,3):
            Semester.objects.get_or_create(number=n, defaults={'created_by':user})
        names = self.planned_names() if not self.space.permissions or self.space.permissions.can_create else []
        existing = set(school.departments.values_list('name',flat=True))
        used = set(Department.objects.filter(name__in=names).values_list('name',flat=True))
        code = Department.objects.aggregate(n=Max('code'))['n'] or 100
        created = 0
        for name in names:
            scoped = f'{name} · {school.pk}'
            if name in existing or scoped in existing:
                continue
            code += 1
            Department.objects.create(name=scoped if name in used else name, institute=school, code=code,
                short_name=re.sub('[^A-Z0-9]', '', name.upper())[:5], created_by=user)
            created += 1
        if data['niveaux_programme']:
            from django_school_management.curriculum.helpers import load_subjects_from_curriculum
            result = load_subjects_from_curriculum(school, school.curriculum, list(map(int,data['niveaux_programme'])), user)
            if result.get('errors'):
                raise forms.ValidationError('Chargement des matières impossible. Vérifiez le programme choisi.')
        school.onboarding_completed = True
        school.save(update_fields=[*PROFILE.values(),'logo','current_session','onboarding_completed'])
        return created
