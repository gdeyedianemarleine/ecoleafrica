import re

from django import forms

from .models import VOCATIONAL_LEVELS, Enrollment, EnrollmentGuardian, EnrollmentDocument
from django_school_management.academics.models import AcademicSession

MAX_UPLOAD_SIZE_MB = 5
ALLOWED_DOC_EXTENSIONS = ['pdf', 'jpg', 'jpeg', 'png']


class EnrollmentIdentityForm(forms.ModelForm):
    """Étape 1 : Informations de l'élève (identité, photo, naissance, contact)."""

    class Meta:
        model = Enrollment
        labels = {
            'full_name': 'Nom et prénoms', 'fathers_name': 'Nom du père', 'mothers_name': 'Nom de la mère',
            'gender': 'Sexe', 'date_of_birth': 'Date de naissance', 'place_of_birth': 'Lieu de naissance',
            'nationality': 'Nationalité', 'current_address': 'Adresse actuelle', 'permanent_address': 'Adresse permanente',
            'mobile_number': 'Téléphone de l’élève', 'previous_school': 'Établissement précédent',
            'previous_level': 'Niveau précédent', 'gpa': 'Moyenne annuelle sur 20', 'ssc_roll': 'Numéro de diplôme',
            'ssc_registration': 'Numéro d’inscription au diplôme', 'is_scholarship': 'Bourse',
            'orphan_status': 'Situation familiale', 'assigned_status': 'Affectation',
            'has_sibling': 'Frère ou sœur dans l’école', 'sibling_name': 'Nom du frère ou de la sœur',
        }
        fields = [
            # Informations personnelles
            'full_name', 'fathers_name', 'mothers_name', 'gender',
            'date_of_birth', 'place_of_birth', 'nationality',
            'current_address', 'permanent_address', 'mobile_number',
            # Informations scolaires
            'matricule', 'previous_school', 'previous_level', 'gpa',
            'ssc_roll', 'ssc_registration',
            # Statuts
            'is_scholarship', 'orphan_status', 'assigned_status',
            # Options supplémentaires
            'has_sibling', 'sibling_name',
        ]
        widgets = {
            'medical_notes': forms.Textarea(attrs={'rows': 3}),
            'current_address': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Commune, Quartier, Rue...'}),
            'permanent_address': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Adresse permanente...'}),
            'date_of_birth': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
        }

    def __init__(self, *args, **kwargs):
        self.institute = kwargs.pop('institute', None)
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self.fields['full_name'].required = True
        self.fields['gender'].choices = [('', 'Sélectionner'), ('F', 'Féminin'), ('M', 'Masculin')]
        self.fields['gender'].required = False
        self.fields['date_of_birth'].required = False
        self.fields['previous_school'].required = False
        self.fields['previous_level'].required = False
        self.fields['gpa'].required = False
        self.fields['mobile_number'].required = False


class EnrollmentGuardianFormSetHelper:
    """Placeholder guardian form used with a formset-like POST handling."""
    pass


class EnrollmentGuardianForm(forms.ModelForm):
    """Formulaire d'un responsable légal (père, mère, tuteur)."""

    class Meta:
        model = EnrollmentGuardian
        labels = {'full_name': 'Nom et prénoms', 'relation': 'Lien avec l’élève', 'phone': 'Téléphone',
                  'email': 'Adresse e-mail', 'address': 'Adresse', 'is_primary': 'Responsable principal',
                  'receives_invoice': 'Destinataire des factures'}
        fields = ['full_name', 'relation', 'phone', 'email', 'profession',
                  'address', 'is_primary', 'receives_invoice']
        widgets = {
            'phone': forms.TextInput(attrs={'placeholder': '+225 07 XX XX XX XX'}),
            'email': forms.EmailInput(attrs={'placeholder': 'email@example.com'}),
        }

    def clean_phone(self):
        value = re.sub(r'[ .-]', '', self.cleaned_data.get('phone', ''))
        if value and not re.match(r'^(\+225)?[0-9]{10}$', value):
            raise forms.ValidationError(
                "Numéro de téléphone ivoirien invalide (ex: +225 07 XX XX XX XX).")
        return value


class EnrollmentDocumentForm(forms.ModelForm):
    """Formulaire d'une pièce justificative."""

    class Meta:
        model = EnrollmentDocument
        labels = {'document_type': 'Type de pièce', 'file': 'Fichier', 'note': 'Observation'}
        fields = ['document_type', 'file', 'note']
        widgets = {
            'note': forms.TextInput(attrs={'placeholder': 'Observation (optionnel)'}),
        }

    def clean_file(self):
        f = self.cleaned_data.get('file')
        if f:
            if hasattr(f, 'size') and f.size > MAX_UPLOAD_SIZE_MB * 1024 * 1024:
                raise forms.ValidationError(
                    f"Le fichier doit faire moins de {MAX_UPLOAD_SIZE_MB} Mo.")
            ext = f.name.rsplit('.', 1)[-1].lower() if '.' in f.name else ''
            if ext not in ALLOWED_DOC_EXTENSIONS:
                raise forms.ValidationError(
                    f"Extensions autorisées : {', '.join(ALLOWED_DOC_EXTENSIONS)}.")
        return f


def offered_levels(institute, choices, current=''):
    """Les années professionnelles n’apparaissent que dans les écoles qui les proposent."""
    from django_school_management.school_modules.niveaux import parse
    from django_school_management.school_modules.school_setup import levels_for
    found = [parse(level) for level in levels_for(institute)]
    offered = {f'{item.diploma}{item.year}' for item in found if item and item.professional} | {current}
    hidden = {code for code, _ in VOCATIONAL_LEVELS} - offered
    return [item for item in choices if item[0] not in hidden]


class EnrollmentAcademicForm(forms.ModelForm):
    """Étape scolarité : niveau et indice. La classe est ouverte si elle n'existe pas encore."""
    niveau_label = forms.ChoiceField(label='Niveau', widget=forms.Select(attrs={'data-niveau': ''}))
    classe_indice = forms.CharField(label='Indice de la classe', required=False,
                                    widget=forms.Select(attrs={'data-indice': ''}))

    class Meta:
        model = Enrollment
        labels = {'semester': 'Période'}
        fields = ['semester']

    field_order = ['niveau_label', 'classe_indice', 'semester']

    def __init__(self, *args, institute, academic_session, user, **kwargs):
        from django_school_management.school_modules.classes_ecole import ChoixClasse, decouper
        super().__init__(*args, **kwargs)
        self.user = user
        self.choix_classe = ChoixClasse(institute, academic_session)
        self.fields['niveau_label'].choices = [('', 'Choisir le niveau')] + [
            (cycle, [(level, level) for level in levels]) for cycle, levels in self.choix_classe.cycles.items()]
        self.fields['semester'].required = False
        level, index = decouper(self.instance.department.name) if self.instance.level else ('', '')
        self.fields['classe_indice'].widget.choices = [('', 'Choisir d’abord le niveau')] + [
            (value, value) for value in (self.choix_classe.indices_de(level) if level else self.choix_classe.indices) if value]
        self.initial.update(niveau_label=level, classe_indice=index)

    def clean(self):
        data = super().clean()
        if data.get('niveau_label'):
            try:
                data['classe'] = self.choix_classe.lire(data['niveau_label'], data.get('classe_indice'))
            except forms.ValidationError as error:
                self.add_error('classe_indice', error)
        return data

    def save(self, commit=True):
        from django_school_management.institute.models import InstituteProfile
        from django_school_management.school_modules.classes_ecole import niveau_dossier, ouvrir_classe
        level, index = self.cleaned_data['classe']
        InstituteProfile.objects.select_for_update().get(pk=self.choix_classe.school.pk)
        department = ouvrir_classe(self.choix_classe.school, self.user, level, index, self.choix_classe.year)
        if self.instance.batch_id and self.instance.batch.department_id != department.pk:
            self.instance.batch = None
        self.instance.department, self.instance.level = department, niveau_dossier(level)
        return super().save(commit)


class EnrollmentFinancialForm(forms.ModelForm):
    """Étape informations financières : transport, cantine, etc."""

    class Meta:
        model = Enrollment
        labels = {'transport_needed': 'Transport scolaire', 'canteen_needed': 'Cantine', 'medical_notes': 'Observations médicales'}
        fields = ['transport_needed', 'canteen_needed', 'medical_notes']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['transport_needed'].required = False
        self.fields['canteen_needed'].required = False
        self.fields['medical_notes'].required = False


class EnrollmentReviewForm(forms.ModelForm):
    """Étape de révision / validation du dossier avant soumission."""

    class Meta:
        model = Enrollment
        fields = ['status']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['status'].widget = forms.HiddenInput()
        self.fields['status'].required = False


class EnrollmentAdminReviewForm(forms.ModelForm):
    """Formulaire de validation/rejet par l'administration."""

    class Meta:
        model = Enrollment
        fields = ['status', 'rejection_reason']
        widgets = {
            'rejection_reason': forms.Textarea(attrs={'rows': 3}),
        }

    def clean(self):
        data = super().clean()
        status = data.get('status')
        rejection_reason = data.get('rejection_reason')
        if status == 'rejected' and not rejection_reason:
            raise forms.ValidationError(
                "Un motif de rejet est obligatoire quand le dossier est rejeté.")
        return data


class EnrollmentSearchForm(forms.Form):
    """Formulaire de recherche multicritère des dossiers d'inscription."""
    q = forms.CharField(
        required=False, label='Recherche',
        widget=forms.TextInput(attrs={'placeholder': 'Nom, matricule, responsable...'}))
    status = forms.ChoiceField(
        required=False, label='Statut',
        choices=[('', 'Tous')] + Enrollment.STATUS_CHOICES)
    level = forms.ChoiceField(
        required=False, label='Niveau',
        choices=[('', 'Tous')] + Enrollment.LEVEL_CHOICES)
    enrollment_type = forms.ChoiceField(
        required=False, label='Type',
        choices=[('', 'Tous')] + Enrollment.ENROLLMENT_TYPE_CHOICES)
    academic_session = forms.ModelChoiceField(
        required=False, label='Année académique',
        queryset=AcademicSession.objects.all())
    # Nouveaux filtres demandés
    gender = forms.ChoiceField(
        required=False, label='Sexe',
        choices=[('', 'Tous')] + Enrollment.GENDER_CHOICES)
    is_scholarship = forms.ChoiceField(
        required=False, label='Statut boursier',
        choices=[('', 'Tous')] + Enrollment.SCHOLARSHIP_STATUS_CHOICES)
    assigned_status = forms.ChoiceField(
        required=False, label='Affecté',
        choices=[('', 'Tous'), ('Y', 'Affecté'), ('N', 'Non affecté')])
    has_transport = forms.BooleanField(
        required=False, label='Transport', initial=False)
    has_canteen = forms.BooleanField(
        required=False, label='Cantine', initial=False)

    def __init__(self, *args, levels=None, **kwargs):
        """`levels` : niveaux des dossiers de l'école, seuls utiles pour filtrer."""
        super().__init__(*args, **kwargs)
        if levels is not None:
            wanted = {*levels, self.data.get('level', ''), ''}
            self.fields['level'].choices = [item for item in self.fields['level'].choices if item[0] in wanted]


class DuplicateCheckForm(forms.Form):
    """Formulaire de détection de doublon avant création d'un dossier."""
    full_name = forms.CharField(max_length=150)
    date_of_birth = forms.DateField(
        widget=forms.TextInput(attrs={'type': 'date'}))
    phone = forms.CharField(max_length=20)
