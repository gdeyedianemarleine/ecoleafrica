from ckeditor_uploader import views as ckeditor_views
from django.contrib import admin
from django.contrib.auth.decorators import user_passes_test
from django.http import HttpResponseGone
from django.urls import path, include, re_path
from django.views.generic import RedirectView
from django.shortcuts import redirect
from django.conf import settings
from django.conf.urls.static import static
from tinymce.views import compressor

from django_school_management.institute.models import InstituteProfile
from django_school_management.accounts import password_views
from django_school_management.accounts.views import dashboard
from django_school_management.accounts.views_school_auth import super_admin_login_view
from django_school_management.school_modules import pointeuses
from django_school_management.school_modules.configuration import logo_ecole
from django_school_management.utils.views import health_view

admin.site.site_header = 'Django Administration'
admin.site.site_title = 'Django Site Admin'
admin.site.index_title = 'Django Administration'


def _super_admin_only_has_permission(request):
    """Administration Django = espace Super-Admin uniquement.

    Cloisonnement école / Super-Admin : même un personnel école avec
    `is_staff=True` ne peut pas entrer dans l'administration Django.
    """
    return bool(
        request.user.is_authenticated and request.user.is_superuser
    )


admin.site.has_permission = _super_admin_only_has_permission

# L'opérateur de la plateforme gère les écoles, les comptes et les référentiels communs. Élèves, notes, absences,
# versements et salaires n'appartiennent qu'à l'école : ils ne s'ouvrent pas dans l'administration Django.
PLATFORM_APPS = {'platform_admin', 'accounts', 'auth', 'sites', 'curriculum'}
PLATFORM_MODELS = {
    'institute.instituteprofile', 'institute.textwidget', 'institute.listwidget', 'institute.widgetlistitem',
    'institute.city', 'institute.educationboard', 'academics.academicsession', 'academics.semester',
    'academics.subject', 'teachers.designation', 'school_modules.schoolmodulesettings',
    'school_modules.schoolaccesscode', 'school_modules.userschoolmembership', 'school_modules.schoolinvitation',
    'school_modules.quartier',
}
for _model in list(admin.site._registry):
    if _model._meta.app_label not in PLATFORM_APPS and _model._meta.label_lower not in PLATFORM_MODELS:
        admin.site.unregister(_model)

DJANGO_ADMIN_URL = settings.DJANGO_ADMIN_URL + '/'

operator = user_passes_test(lambda user: user.is_superuser)


def retired_page(request, page=''):
    return HttpResponseGone("Cette page a été retirée.", content_type="text/plain; charset=utf-8")


urlpatterns = [
    path('identite/<uuid:key>.png', logo_ecole, name='logo_ecole'),
    # Health check for load balancers / k8s
    path('health/', health_view),
    # Prometheus is available only on deployments with a private scrape endpoint.
    *([path('', include('django_prometheus.urls'))] if getattr(settings, 'EXPOSE_METRICS', True) else []),
    # admin_honeypot doesn't support Django 4
    # path('admin/', include('admin_honeypot.urls', namespace='admin_honeypot')),
    path(DJANGO_ADMIN_URL, admin.site.urls),
    path('super-admin/', super_admin_login_view, name='super_admin_portal'),
    path('', include('django_school_management.pages.urls')),
    # La connexion passe par la page de l'école, qui contrôle le code et l'établissement.
    path('api-auth/<path:page>', lambda request, page: redirect('index_view')),
    path('api/', include('django_school_management.api.urls')),
    # Pointeuses ZKTeco : adresses fixées par l'appareil, avec ou sans barre finale, sans redirection.
    re_path(r'^iclock/cdata/?$', pointeuses.cdata, name='iclock_cdata'),
    re_path(r'^iclock/(?:getrequest|devicecmd)/?$', pointeuses.heartbeat, name='iclock_heartbeat'),
    path('dashboard/', dashboard, name='index_view'),
    # Seule la demande liée à un établissement est ouverte au public.
    path('accounts/signup/', retired_page),
    re_path(r'^accounts/password/reset/', RedirectView.as_view(pattern_name='password_reset')),
    re_path(r'^accounts/password/(change|set)/$', RedirectView.as_view(url='/account/auth/password_change/')),
    path('accounts/email/', RedirectView.as_view(pattern_name='school_modules:espace_personnel')),
    path('accounts/', include('allauth.urls')),
    # Éditeur de l'administration Django : ses images sont communes, aucun compte d'école ne les parcourt.
    path('ckeditor/upload/', operator(ckeditor_views.upload), name='ckeditor_upload'),
    path('ckeditor/browse/', operator(ckeditor_views.browse), name='ckeditor_browse'),
    path('account/', include('django_school_management.accounts.urls')),
    path('academics/', include('django_school_management.academics.urls')),
    path('students/', include('django_school_management.students.urls')),
    # Le navigateur de fichiers et les pages statiques de TinyMCE ne sont pas installés.
    path('tinymce/compressor/', compressor, name='tinymce-compressor'),
    path('tinymce/filebrowser/', retired_page, name='tinymce-filebrowser'),
    path('tinymce/flatpages_link_list/', retired_page, name='tinymce-linklist'),
    path('teachers/', include('django_school_management.teachers.urls')),
    path('result/', include('django_school_management.result.urls')),
    path('institute/', include('django_school_management.institute.urls')),
    path('password-reset/', password_views.RequestReset.as_view(), name='password_reset'),
    path('password-reset/envoye/', password_views.reset_done, name='password_reset_done'),
    path('password-reset-confirm/<uidb64>/<token>/', password_views.reset_confirm, name='password_reset_confirm'),
    path('password-reset-complete/', password_views.reset_complete, name='password_reset_complete'),
    path('dashboard/payments/', include('django_school_management.payments.urls')),
    path('parents/', include('django_school_management.school_modules.parent_urls')),
    path('preinscription/', include('django_school_management.school_modules.preinscription_famille_urls')),
    path('modules/', include('django_school_management.school_modules.urls')),
    path('documents-financiers/', include('django_school_management.financial_documents.urls')),
    path('paie-rh/', include('django_school_management.payroll.urls')),
    path('platform/', include('django_school_management.platform_admin.urls')),
    # Aucun écran n'utilise plus cet envoi de fichiers, ouvert à tout visiteur.
    path('upload/<path:page>', retired_page),
]

urlpatterns += static(
    settings.MEDIA_URL,
    document_root=settings.MEDIA_ROOT
)
urlpatterns += static(
    settings.STATIC_URL,
    document_root=settings.STATIC_ROOT
)

if "debug_toolbar" in settings.INSTALLED_APPS:
    import debug_toolbar

    urlpatterns = [
        path("__debug__/", include(debug_toolbar.urls))
    ] + urlpatterns
