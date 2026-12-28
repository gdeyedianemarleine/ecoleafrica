"""Mot de passe oublié : demande, courriel, nouveau mot de passe."""
import logging

from django import forms
from django.conf import settings
from django.contrib.auth import views
from django.contrib.auth.forms import PasswordResetForm
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache

from .views_school_auth import check_rate_limit, get_client_ip

logger = logging.getLogger(__name__)
WINDOW = 900
PER_EMAIL, PER_ADDRESS = 5, 30  # toute une école partage souvent la même connexion


def mail_ready():
    """Sans serveur d'envoi, il faut le dire au lieu d'annoncer un courriel qui ne partira pas."""
    backend = settings.EMAIL_BACKEND
    if backend.endswith('dummy.EmailBackend'):
        return False
    return not backend.endswith('smtp.EmailBackend') or bool(
        settings.EMAIL_HOST_USER or settings.EMAIL_HOST not in ('', 'localhost'))


class ResetForm(PasswordResetForm):
    email = forms.EmailField(label='Adresse e-mail', max_length=254,
                             widget=forms.EmailInput(attrs={'autocomplete': 'email', 'class': 'form-control'}))

    def get_users(self, email):
        # Un compte de la plateforme ne se récupère pas depuis l'espace des écoles.
        return (user for user in super().get_users(email) if not user.is_superuser)


@method_decorator(never_cache, name='dispatch')
class RequestReset(views.PasswordResetView):
    form_class = ResetForm
    template_name = 'account/password/password_reset.html'
    email_template_name = 'account/password/password_reset_email.txt'
    subject_template_name = 'account/password/password_reset_subject.txt'
    success_url = reverse_lazy('password_reset_done')

    def get_context_data(self, **kwargs):
        return super().get_context_data(mail_ready=mail_ready(), **kwargs)

    def form_valid(self, form):
        if not mail_ready():
            form.add_error(None, 'L’envoi de courriels n’est pas encore activé. Adressez-vous à la direction.')
            return self.form_invalid(form)
        email = form.cleaned_data['email'].casefold()
        if not all([check_rate_limit('reset', key, limit, WINDOW)[0]
                    for key, limit in ((get_client_ip(self.request), PER_ADDRESS), (email, PER_EMAIL))]):
            form.add_error(None, 'Trop de demandes. Réessayez dans quinze minutes.')
            return self.form_invalid(form)
        try:
            form.save(
                # Le domaine du module « sites » n'est pas celui de l'application.
                domain_override=self.request.get_host(), use_https=self.request.is_secure(), request=self.request,
                email_template_name=self.email_template_name, subject_template_name=self.subject_template_name,
            )
        except Exception:
            # Même réponse que pour une adresse inconnue : ne pas révéler l'existence d'un compte.
            logger.exception('Envoi du lien de réinitialisation impossible')
        return views.FormView.form_valid(self, form)


reset_done = views.PasswordResetDoneView.as_view(template_name='account/password/password_reset_done.html')
reset_confirm = views.PasswordResetConfirmView.as_view(template_name='account/password/password_reset_confirm.html')
reset_complete = views.PasswordResetCompleteView.as_view(template_name='account/password/password-reset-complete.html')
password_change = views.PasswordChangeView.as_view(success_url=reverse_lazy('account:password_change_done'))
password_change_done = views.PasswordChangeDoneView.as_view()
