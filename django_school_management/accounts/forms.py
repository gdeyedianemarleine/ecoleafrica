from crispy_forms.helper import FormHelper

from django import forms as djform
from django.contrib.auth import get_user_model, forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

User = get_user_model()

from django_school_management.accounts.services.user_creation import (  # noqa: E402
    FONCTIONS,
    MATIERES,
    NATIONALITES,
    QUARTIERS,
)


class UserChangeForm(forms.UserChangeForm):
    class Meta(forms.UserChangeForm.Meta):
        model = User
        fields = ('requested_role', )


class UserChangeFormDashboard(forms.UserChangeForm):
    password = None

    class Meta(forms.UserChangeForm.Meta):
        model = User
        fields = (
            'username', 'email',
            'first_name', 'last_name',
            'requested_role', 'approval_status',
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # La direction ne se nomme pas depuis cette fiche ; le rôle actuel reste proposé tel quel.
        allowed = {*REQUEST_ROLES, self.instance.requested_role}
        self.fields['requested_role'].choices = [
            (key, label) for key, label in User.REQUESTED_ACCOUNT_TYPE_CHOICES if key in allowed]


class UserRegistrationForm(forms.UserCreationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.template_pack = 'tailwind'

    error_message = forms.UserCreationForm.error_messages.update(
        {
            "duplicate_username": _(
                "Ce nom d'utilisateur est déjà pris."
            )
        }
    )

    class Meta:
        model = User
        fields = (
            'username', 'email', 'password1', 'password2',
            'requested_role', 'approval_status', 'is_staff', 'is_superuser',)

    def clean_username(self):
        username = self.cleaned_data["username"]

        try:
            User.objects.get(username=username)
        except User.DoesNotExist:
            return username

        raise ValidationError(
            self.error_messages["duplicate_username"]
        )

    def clean_password2(self):
        cd = self.cleaned_data
        if cd['password1'] != cd['password2']:
            raise forms.ValidationError('Les mots de passe ne correspondent pas !')
        return cd['password2']


# Les rôles de direction sont attribués par l’établissement uniquement.
REQUEST_ROLES = ('student', 'parent', 'teacher', 'educateur', 'academic_officer',
                 'directeur_etudes', 'secretaire', 'caissiere', 'comptable', 'econome', 'informaticien')
ROLE_LABELS = dict(User.REQUESTED_ACCOUNT_TYPE_CHOICES)


def role_field():
    return djform.ChoiceField(
        label='Rôle demandé',
        choices=[('', 'Choisir un rôle')] + [(key, ROLE_LABELS[key]) for key in REQUEST_ROLES],
        error_messages={'required': 'Choisissez votre rôle.', 'invalid_choice': 'Ce rôle ne peut pas être demandé.'},
    )


class ProfileCompleteForm(djform.ModelForm):
    requested_role = role_field()
    employee_or_student_id = djform.CharField(label='Matricule ou identifiant', max_length=50, required=False)
    email = djform.EmailField(label='Adresse e-mail', max_length=254)
    approval_extra_note = djform.CharField(label='Précisions pour l’administration', max_length=1000,
                                          required=False, widget=djform.Textarea(attrs={'rows': 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['email'].disabled = bool(self.instance.email)

    def clean_email(self):
        email = self.cleaned_data['email']
        if not self.instance.email and User.objects.exclude(pk=self.instance.pk).filter(email__iexact=email).exists():
            raise ValidationError('Cette adresse est déjà associée à un compte.')
        return email

    class Meta:
        model = User
        fields = ['employee_or_student_id', 'requested_role', 'email', 'approval_extra_note']


class ApprovalProfileUpdateForm(djform.ModelForm):
    requested_role = role_field()

    class Meta:
        model = User
        fields = ['requested_role']


class StaffAccountCreationForm(djform.Form):
    fonction = djform.ChoiceField(
        label='Fonction',
        choices=[('', '— Sélectionner —')] + [
            (slug, label) for slug, label in FONCTIONS
        ],
    )
    nom = djform.CharField(label='Nom', max_length=50)
    prenoms = djform.CharField(label='Prénoms', max_length=150)
    jour = djform.CharField(label='Jour', max_length=2)
    mois = djform.CharField(label='Mois', max_length=2)
    annee = djform.CharField(label='Année', max_length=4)
    lieu_naissance = djform.CharField(
        label='Lieu de naissance', max_length=50
    )
    sexe = djform.ChoiceField(
        label='Sexe',
        choices=[('', '— Sélectionner —'), ('M', 'Masculin'), ('F', 'Féminin')],
    )
    civilite = djform.ChoiceField(
        label='Civilité',
        choices=[
            ('', '— Sélectionner —'),
            ('monsieur', 'Monsieur'),
            ('madame', 'Madame'),
            ('mademoiselle', 'Mademoiselle'),
        ],
    )
    nationalite = djform.ChoiceField(
        label='Nationalité',
        required=False,
        choices=[('', '— Sélectionner —')] + [
            (valeur, valeur) for valeur in NATIONALITES
        ],
    )
    matiere = djform.ChoiceField(
        label='Matière',
        choices=[('', '— Sélectionner —')] + [
            (valeur, valeur) for valeur in MATIERES
        ],
    )
    fonctionnaire = djform.ChoiceField(
        label='Êtes-vous fonctionnaire ?',
        required=False,
        choices=[
            ('', '— Sélectionner —'),
            ('FONCTIONNAIRE', 'Fonctionnaire'),
            ('NON FONCTIONNAIRE', 'Non fonctionnaire'),
        ],
    )
    type_personnel = djform.ChoiceField(
        label='Type de personnel',
        required=False,
        choices=[
            ('', '— Sélectionner —'),
            ('PERMANENT', 'Permanent'),
            ('VACATAIRE', 'Vacataire'),
        ],
    )
    telephone = djform.CharField(
        label='N° téléphone WhatsApp', max_length=20
    )
    telephone_confirmation = djform.CharField(
        label='Resaisir ce n° WhatsApp', max_length=20
    )
    email = djform.EmailField(
        label='E-mail personnel', max_length=100
    )
    email_confirmation = djform.EmailField(
        label='Resaisir cet e-mail', max_length=100
    )
    login = djform.CharField(label='Saisir un login', max_length=50)
    password = djform.CharField(
        label='Saisir un mot de passe',
        max_length=50,
        widget=djform.PasswordInput,
    )
    password_confirmation = djform.CharField(
        label='Retaper ce mot de passe',
        max_length=50,
        widget=djform.PasswordInput,
    )
    matricule = djform.CharField(
        label='Matricule', max_length=50, required=False
    )
    quartier = djform.ChoiceField(
        label='Quartier',
        choices=[('', '— Sélectionner —')] + [
            (valeur, valeur) for valeur in QUARTIERS
        ],
    )

class SchoolRegistrationForm(StaffAccountCreationForm):
    """Saisie publique du personnel, indépendante du formulaire de gestion."""

    jour = mois = annee = None
    date_naissance = djform.DateField(
        label='Date de naissance', input_formats=['%Y-%m-%d', '%d/%m/%Y'],
        widget=djform.DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'autocomplete': 'bday'}),
        error_messages={'invalid': 'Saisissez une date de naissance valide.'},
    )
    quartier = djform.CharField(label='Quartier ou localité de résidence', max_length=80)

    def __init__(self, data=None, **kwargs):
        from django.utils.timezone import localdate
        from .services.user_creation import FONCTIONS_PRIVILEGIEES

        if data is not None and 'date_naissance' not in data:
            # Les anciens onglets ouverts envoient trois champs séparés.
            data = data.copy()
            data['date_naissance'] = '/'.join(data.get(k, '') for k in ('jour', 'mois', 'annee'))
        super().__init__(data, **kwargs)
        fields = self.fields
        fields['date_naissance'].widget.attrs['max'] = localdate().isoformat()
        fields['fonction'].choices = [('', 'Choisissez votre fonction')] + [
            (key, {'caissiere': 'Caissière', 'directeur_etudes': 'Directeur des études',
                   'econome': 'Économe', 'educateur': 'Éducateur', 'secretaire': 'Secrétaire'}
             .get(key, label.capitalize()))
            for key, label in FONCTIONS if key not in FONCTIONS_PRIVILEGIEES
        ]
        for name in ('civilite', 'sexe'):
            fields[name].choices = [('', 'Choisir'), *list(fields[name].choices)[1:]]
        fields['fonction'].error_messages['invalid_choice'] = 'Choisissez une fonction ouverte à l’inscription.'
        fields['matiere'].required = False
        fields['matiere'].choices = [('', 'Choisissez la matière enseignée')] + [
            (m, m) for m in MATIERES if m != 'NEANT'
        ]
        fields['nationalite'].choices = [('', 'Choisissez une nationalité')] + [
            (n, n.capitalize()) for n in NATIONALITES
        ]
        for name, label, example, autocomplete in [
            ('nom', 'Nom de famille', 'Kouadio', 'family-name'),
            ('prenoms', 'Prénoms', 'Marie Aya', 'given-name'),
            ('lieu_naissance', 'Lieu de naissance', 'Bouaké', 'off'),
            ('quartier', 'Quartier ou localité de résidence', 'Cocody, Angré', 'address-level3'),
            ('matricule', 'Matricule professionnel', 'Votre numéro de personnel', 'off'),
            ('telephone', 'Numéro WhatsApp', '07 01 02 03 04', 'tel'),
            ('telephone_confirmation', 'Confirmez votre numéro', 'Répétez le numéro WhatsApp', 'off'),
            ('email', 'Adresse e-mail personnelle', 'marie@exemple.ci', 'email'),
            ('email_confirmation', 'Confirmez votre e-mail', 'Répétez votre adresse e-mail', 'off'),
            ('login', 'Identifiant de connexion', 'marie.kouadio', 'username'),
            ('password', 'Mot de passe', '8 caractères minimum', 'new-password'),
            ('password_confirmation', 'Confirmez votre mot de passe', 'Répétez le mot de passe', 'new-password'),
        ]:
            fields[name].label = label
            fields[name].widget.attrs.update(placeholder=example, autocomplete=autocomplete)
        fields['fonction'].label = 'Fonction dans l’établissement'
        fields['matiere'].label = 'Matière principale'
        fields['fonctionnaire'].label = 'Statut dans la fonction publique'
        for name in ('telephone', 'telephone_confirmation'):
            fields[name].widget.input_type = 'tel'
            fields[name].widget.attrs['inputmode'] = 'tel'
        for name in ('password', 'password_confirmation'):
            fields[name].widget.attrs['minlength'] = 8
        fields['login'].widget.attrs.update(autocapitalize='none', spellcheck='false')
        fields['login'].help_text = 'Lettres sans accent, chiffres et caractères @ . + - _ uniquement.'
        fields['password'].help_text = '8 à 50 caractères, avec au moins un caractère autre qu’un chiffre.'
        for name, field in fields.items():
            field.widget.attrs['aria-describedby'] = 'hint_' + name + ' error_' + name
            field.error_messages['required'] = 'Ce champ est obligatoire.'

    def clean_matiere(self):
        subject = self.cleaned_data['matiere']
        if self.cleaned_data.get('fonction') != 'professeur':
            return 'NEANT'
        if not subject:
            raise ValidationError('Choisissez votre matière principale.')
        return subject

    def clean_password(self):
        value = self.cleaned_data['password']
        if len(value) < 8:
            raise ValidationError('Utilisez au moins 8 caractères.')
        return value

    def clean(self):
        data = super().clean()
        for name in ('telephone', 'telephone_confirmation'):
            if name in data and not all(c in '+-(). ' or c.isdecimal() for c in data[name]):
                self.add_error(name, 'Vérifiez le numéro de téléphone.')
        return data


class ManagedStaffForm(SchoolRegistrationForm):
    """Fiche interne, avec les mêmes contrôles de saisie que le portail école."""

    def __init__(self, data=None, *, administrator=False):
        if data is not None and data.get('matiere') == 'NEANT':
            data = data.copy()
            data['matiere'] = ''
        super().__init__(data)
        fields = self.fields
        if administrator:
            fields['fonction'].choices = [
                *fields['fonction'].choices,
                ('directeur_general', 'Directeur général'), ('fondateur', 'Fondateur'),
            ]
        fields['fonction'].choices = [
            ('', 'Choisir une fonction'), *list(fields['fonction'].choices)[1:]
        ]
        fields['quartier'].widget.attrs['list'] = 'quartiers'
        self.quartiers = QUARTIERS
        self.sections = [
            (title, [self[key] for key in keys.split()])
            for title, keys in [
                ('Fonction et contrat', 'fonction matiere fonctionnaire type_personnel matricule'),
                ('État civil', 'civilite sexe nom prenoms date_naissance lieu_naissance nationalite quartier'),
                ('Coordonnées', 'telephone telephone_confirmation email email_confirmation'),
                ('Connexion', 'login password password_confirmation'),
            ]
        ]
