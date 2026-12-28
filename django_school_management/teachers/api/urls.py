from rest_framework.routers import SimpleRouter

from django_school_management.school_modules.api.reading import TeacherViewSet

router = SimpleRouter()
router.register('', TeacherViewSet, basename='teacher')

app_name = 'teachers_api'

urlpatterns = router.urls
