from datetime import datetime

from django.urls import path, register_converter
from django.views.generic import RedirectView

from django_school_management.students.constants import StudentsURLEnums

from .views import students_views as views
from .views import applicants
from .views import report_views
from . import enrollment_views
from . import enrollment_exports
from . import enrollment_import

app_name = "students"


class DateConverter:
    # Convert a string passed as date in datetime object
    regex = r"\d{4}-\d{2}-\d{2}"

    def to_python(self, value):
        return datetime.strptime(value, "%Y-%m-%d")

    def to_url(self, value):
        return value


register_converter(DateConverter, "date")


def moved(name):
    """Ancien écran remplacé par une page de l'espace scolaire, qui contrôle elle-même les droits."""
    return RedirectView.as_view(pattern_name='school_modules:' + name)


def state(name):
    return RedirectView.as_view(url='/students/applicants/?etat=' + name)


urlpatterns = [
    path(
        StudentsURLEnums.students_dashboard_index.value,
        moved('inscription_hub'),
        name=StudentsURLEnums.students_dashboard_index.name,
    ),
    # TEST PDF PRINTER
    path(
        StudentsURLEnums.test_pdf.value,
        moved('impressions_hub'),
        name=StudentsURLEnums.test_pdf.name,
    ),
    path(
        StudentsURLEnums.add_student.value,
        moved('inscription_complete'),
        name=StudentsURLEnums.add_student.name,
    ),
    path(
        StudentsURLEnums.all_student.value,
        moved('student_directory'),
        name=StudentsURLEnums.all_student.name,
    ),
    path(
        StudentsURLEnums.student_list.value,
        moved('student_directory'),
        name=StudentsURLEnums.student_list.name,
    ),
    path(
        StudentsURLEnums.alumnus.value,
        views.AlumnusListView.as_view(),
        name=StudentsURLEnums.alumnus.name,
    ),
    path(
        StudentsURLEnums.all_applicants.value,
        applicants.applicant_list,
        name=StudentsURLEnums.all_applicants.name,
    ),
    path(
        StudentsURLEnums.unpaid_registrants.value,
        state('impayees'),
        name=StudentsURLEnums.unpaid_registrants.name,
    ),
    path(
        StudentsURLEnums.mark_as_paid_or_unpaid.value,
        views.mark_as_paid_or_unpaid,
        name=StudentsURLEnums.mark_as_paid_or_unpaid.name,
    ),
    path(
        StudentsURLEnums.add_counseling_data.value,
        views.add_counseling_data,
        name=StudentsURLEnums.add_counseling_data.name,
    ),
    path(
        StudentsURLEnums.admitted_student_list.value,
        applicants.applicant_list,
        {'state': 'admises'},
        name=StudentsURLEnums.admitted_student_list.name,
    ),
    path(
        StudentsURLEnums.admission_confirmation.value,
        applicants.enrol_applicants,
        name=StudentsURLEnums.admission_confirmation.name,
    ),
    path(
        StudentsURLEnums.get_json_batch_data.value,
        views.get_json_batch_data,
        name=StudentsURLEnums.get_json_batch_data.name,
    ),
    path(
        StudentsURLEnums.yearly_graph_api.value,
        report_views.yearly_graph_api,
        name=StudentsURLEnums.yearly_graph_api.name,
    ),
    path(
        StudentsURLEnums.admit_student.value,
        views.admit_student,
        name=StudentsURLEnums.admit_student.name,
    ),
    path(
        StudentsURLEnums.paid_registrants.value,
        state('a-examiner'),
        name=StudentsURLEnums.paid_registrants.name,
    ),
    path(
        StudentsURLEnums.rejected_registrants.value,
        state('rejetees'),
        name=StudentsURLEnums.rejected_registrants.name,
    ),
    path(
        StudentsURLEnums.update_online_registrant.value,
        views.update_online_registrant,
        name=StudentsURLEnums.update_online_registrant.name,
    ),
    path(
        StudentsURLEnums.update_student.value,
        views.StudentUpdateView.as_view(),
        name=StudentsURLEnums.update_student.name,
    ),
    path(
        StudentsURLEnums.student_details.value,
        RedirectView.as_view(pattern_name='school_modules:student_dossier'),
        name=StudentsURLEnums.student_details.name,
    ),
    path(
        StudentsURLEnums.student_sis.value,
        views.student_sis,
        name=StudentsURLEnums.student_sis.name,
    ),
    path(
        StudentsURLEnums.delete_student.value,
        views.student_delete_view,
        name=StudentsURLEnums.delete_student.name,
    ),
    path(
        StudentsURLEnums.students_by_dept.value,
        views.students_by_department_view,
        name=StudentsURLEnums.students_by_dept.name,
    ),
    path(
        StudentsURLEnums.counsel_monthly_report.value,
        report_views.counsel_monthly_report,
        name=StudentsURLEnums.counsel_monthly_report.name,
    ),
    path(
        StudentsURLEnums.counsel_monthly_report_typed.value,
        report_views.counsel_monthly_report,
        name=StudentsURLEnums.counsel_monthly_report_typed.name,
    ),
    path(
        StudentsURLEnums.counsel_report_monthly_with_date.value,
        report_views.counsel_monthly_report,
        name=StudentsURLEnums.counsel_report_monthly_with_date.name,
    ),
    path(
        StudentsURLEnums.student_my_portal.value,
        views.student_my_portal,
        name=StudentsURLEnums.student_my_portal.name,
    ),
    path(
        StudentsURLEnums.reject_applicant.value,
        views.reject_applicant,
        name=StudentsURLEnums.reject_applicant.name,
    ),
    # --- Module d'inscription / réinscription (ÉCOLE PRO AFRICA) ---
    path(
        'enrollments/create/',
        enrollment_views.enrollment_create,
        name='enrollment_create',
    ),
    path(
        'enrollments/<int:pk>/step/<str:step>/',
        enrollment_views.enrollment_step,
        name='enrollment_step',
    ),
    path(
        'enrollments/<int:pk>/guardian/add/',
        enrollment_views.enrollment_add_guardian,
        name='enrollment_add_guardian',
    ),
    path(
        'enrollments/<int:pk>/guardian/<int:guardian_pk>/remove/',
        enrollment_views.enrollment_remove_guardian,
        name='enrollment_remove_guardian',
    ),
    path(
        'enrollments/<int:pk>/document/upload/',
        enrollment_views.enrollment_upload_document,
        name='enrollment_upload_document',
    ),
    path(
        'enrollments/<int:pk>/document/<int:document_pk>/remove/',
        enrollment_views.enrollment_remove_document,
        name='enrollment_remove_document',
    ),
    path(
        'enrollments/check-duplicate/',
        enrollment_views.enrollment_check_duplicate,
        name='enrollment_check_duplicate',
    ),
    path(
        'enrollments/<int:pk>/matricule/',
        enrollment_views.enrollment_generate_matricule,
        name='enrollment_generate_matricule',
    ),
    path(
        'enrollments/<int:pk>/fees/',
        enrollment_views.enrollment_calculate_fees,
        name='enrollment_calculate_fees',
    ),
    path(
        'enrollments/',
        enrollment_views.EnrollmentListView.as_view(),
        name='enrollment_list',
    ),
    path(
        'enrollments/<int:pk>/',
        enrollment_views.EnrollmentDetailView.as_view(),
        name='enrollment_detail',
    ),
    path(
        'enrollments/<int:pk>/review/',
        enrollment_views.enrollment_admin_review,
        name='enrollment_admin_review',
    ),
    path(
        'enrollments/<int:pk>/delete/',
        enrollment_views.enrollment_delete,
        name='enrollment_delete',
    ),
    path(
        'enrollments/dashboard/',
        enrollment_views.enrollment_dashboard,
        name='enrollment_dashboard',
    ),
    path(
        'enrollments/export/',
        enrollment_exports.export_enrollments_list_excel,
        name='enrollment_export_list',
    ),
    path(
        'enrollments/import/',
        enrollment_import.import_enrollment_excel,
        name='enrollment_import_excel',
    ),
    path(
        'enrollments/<int:pk>/export/',
        enrollment_exports.export_enrollment_excel,
        name='enrollment_export',
    ),
    path(
        'enrollments/<int:pk>/pdf/',
        enrollment_exports.enrollment_pdf,
        name='enrollment_pdf',
    ),
    path(
        'enrollments/<int:pk>/qr/',
        enrollment_exports.enrollment_qr_code,
        name='enrollment_qr',
    ),
]
