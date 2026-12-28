from rest_framework.routers import DefaultRouter

from django_school_management.school_modules.api.reading import AbsenceViewSet, ClassViewSet, ReportCardViewSet

router = DefaultRouter()
router.register('classes', ClassViewSet, basename='class')
router.register('absences', AbsenceViewSet, basename='absence')
router.register('report-cards', ReportCardViewSet, basename='report-card')

app_name = 'academics_api'

urlpatterns = router.urls
