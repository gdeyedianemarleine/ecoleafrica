import re

from django import forms

from .models import Enrollment, EnrollmentGuardian, EnrollmentDocument
from django_school_management.academics.models import Department, AcademicSession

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


class EnrollmentAcademicForm(forms.ModelForm):
    """Étape scolarité : département, niveau, batch, semestre."""

    class Meta:
        model = Enrollment
        labels = {'department': 'Classe', 'level': 'Niveau', 'batch': 'Groupe', 'semester': 'Période'}
        fields = ['department', 'level', 'batch', 'semester']

    def __init__(self, *args, **kwargs):
        self.institute = kwargs.pop('institute', None)
        self.academic_session = kwargs.pop('academic_session', None)
        super().__init__(*args, **kwargs)
        if self.institute:
            self.fields['department'].queryset = Department.objects.filter(
                institute=self.institute)
        else:
            self.fields['department'].queryset = Department.objects.none()
        self.fields['department'].required = True
        self.fields['level'].required = True
        self.fields['batch'].queryset = self.fields['batch'].queryset.filter(
            department__in=self.fields['department'].queryset, year=self.academic_session)
        self.fields['batch'].required = False
        self.fields['semester'].required = False

    def clean(self):
        data = super().clean()
        department = data.get('department')
        batch = data.get('batch')
        if department and batch and batch.department_id != department.id:
            raise forms.ValidationError('Le groupe ne correspond pas à la classe choisie.')
        if department and data.get('level'):
            from django_school_management.school_modules.fee_rules import level_code
            code = level_code(department.name)
            expected = next((level for level in ('6eme','5eme','4eme','3eme','2nde','1ere','Tle')
                             if code.startswith(level)), None)
            if expected and expected != data['level']:
                self.add_error('level', 'Le niveau ne correspond pas à la classe choisie.')
        return data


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


class DuplicateCheckForm(forms.Form):
    """Formulaire de détection de doublon avant création d'un dossier."""
    full_name = forms.CharField(max_length=150)
    date_of_birth = forms.DateField(
        widget=forms.TextInput(attrs={'type': 'date'}))
    phone = forms.CharField(max_length=20)
