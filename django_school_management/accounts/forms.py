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


class UserCreateFormDashboard(forms.UserCreationForm):
    class Meta:
        model = User
        fields = (
            'username', 'email', 'password1', 'password2',
            'requested_role', 'approval_status', 'is_staff')


class UserChangeFormDashboard(forms.UserChangeForm):
    password = None

    class Meta(forms.UserChangeForm.Meta):
        model = User
        fields = (
            'username', 'email',
            'first_name', 'last_name',
            'requested_role', 'approval_status',
            'is_staff',
        )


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


class ProfileCompleteForm(djform.ModelForm):
    class Meta:
        model = User
        fields = [
            'employee_or_student_id',
            'requested_role',
            'email',
            'approval_extra_note']


class ApprovalProfileUpdateForm(djform.ModelForm):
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