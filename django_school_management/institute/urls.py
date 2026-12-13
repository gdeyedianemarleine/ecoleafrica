from django.urls import path
from . import views


app_name = 'institute'
urlpatterns = [
    path('onboarding/',
        views.configuration_ecole,
        name='onboarding_step1'
    ),
    path('onboarding/academics/',
        views.configuration_ecole,
        name='onboarding_step2'
    ),
    path('onboarding/load-subjects/',
        views.configuration_ecole,
        name='onboarding_step3'
    ),
    path('onboarding/review/',
        views.configuration_ecole,
        name='onboarding_step4'
    ),

    path('dashboard/settings/institute-profiles/',
        views.configuration_ecole,
        name='institute_profile_list'
    ),
    path('dashboard/settings/setup-school/',
        views.configuration_ecole,
        name='setup_school'
    ),
    path('dashboard/settings/<int:institute_pk>/',
        views.configuration_ecole,
        name='institute_config'
    ),
    path('dashboard/settings/detail/<int:institute_pk>/',
        views.configuration_ecole,
        name='institute_detail'
    ),
    path('dashboard/settings/<int:institute_pk>/set-default/',
        views.configuration_ecole,
        name='set_default_institute'
    ),
]