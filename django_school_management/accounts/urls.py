from permission_handlers.basic import permission_error
from django.contrib.auth.views import LogoutView
from django.urls import path
from django.views.generic import RedirectView
from . import password_views, views
from . import views_school_auth
from .constants import AccountURLEnums

app_name = 'account'

urlpatterns = [
    path(
        AccountURLEnums.profile_complete.value,
        views.profile_complete,
        name=AccountURLEnums.profile_complete.name
    ),
    # Anciennes adresses de django.contrib.auth : connexion et récupération passent par les pages communes.
    path('auth/login/', RedirectView.as_view(pattern_name='account_login', query_string=True), name='login'),
    path('auth/logout/', LogoutView.as_view(), name='logout'),
    path('auth/password_change/', password_views.password_change, name='password_change'),
    path('auth/password_change/done/', password_views.password_change_done, name='password_change_done'),
    path('auth/password_reset/', RedirectView.as_view(pattern_name='password_reset'), name='password_reset'),
    path('auth/password_reset/done/', RedirectView.as_view(pattern_name='password_reset_done'),
         name='password_reset_done'),
    path('auth/reset/<uidb64>/<token>/', RedirectView.as_view(pattern_name='password_reset_confirm'),
         name='password_reset_confirm'),
    path('auth/reset/done/', RedirectView.as_view(pattern_name='password_reset_complete'),
         name='password_reset_complete'),
    path(
        AccountURLEnums.dashboard.value,
        views.dashboard,
        name=AccountURLEnums.dashboard.name
    ),
    path(
        AccountURLEnums.groups.value,
        views.groups_view,
        name=AccountURLEnums.groups.name
    ),
    path(
        AccountURLEnums.user_requests.value,
        views.user_requests_list,
        name=AccountURLEnums.user_requests.name
    ),
    path(
        AccountURLEnums.permission_error.value,
        permission_error,
        name=AccountURLEnums.permission_error.name
    ),
    path(
        AccountURLEnums.user_approval.value,
        views.user_approval,
        name=AccountURLEnums.user_approval.name
    ),
    path(
        AccountURLEnums.approval_with_modification.value,
        views.user_approval_with_modification,
        name=AccountURLEnums.approval_with_modification.name
    ),
    path(
        AccountURLEnums.user_change.value,
        views.UserUpdateView.as_view(),
        name=AccountURLEnums.user_change.name
    ),
    path(
        AccountURLEnums.profile_picture_upload.value,
        views.profile_picture_upload,
        name=AccountURLEnums.profile_picture_upload.name
    ),
    path(
        AccountURLEnums.all_accounts.value,
        views.accounts_view,
        name=AccountURLEnums.all_accounts.name
    ),
    path(
        AccountURLEnums.add_user.value,
        views.add_user_view,
        name=AccountURLEnums.add_user.name
    ),
    path(
        'create-account/',
        views.create_staff_account_view,
        name='create_staff_account',
    ),
    path(
        'register/',
        views.register_view,
        name='register',
    ),
    path(
        'api/verify-school-code/',
        views_school_auth.verify_school_code_api,
        name='verify_school_code_api',
    ),
    path(
        'school-auth/select/',
        views_school_auth.select_school_step1,
        name='school_auth_select',
    ),
    path(
        'school-auth/reset/',
        views_school_auth.reset_school_selection,
        name='school_auth_reset',
    ),
    path(
        'school-auth/switch/',
        views_school_auth.switch_school_view,
        name='school_auth_switch',
    ),
    path(
        'invite/<str:token>/',
        views_school_auth.accept_invitation_view,
        name='accept_invitation',
    ),
    path(
        'super-admin/login/',
        views_school_auth.super_admin_login_view,
        name='super_admin_login',
    ),
]
