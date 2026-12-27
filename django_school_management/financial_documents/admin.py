from django.contrib import admin

from .models import (
    DOC_TYPE_PAYSLIP,
    DocumentSequence,
    FinancialDocumentAuditLog,
    FinancialDocumentTemplate,
    IssuedFinancialDocument,
    PayrollEntry,
)


@admin.register(FinancialDocumentTemplate)
class FinancialDocumentTemplateAdmin(admin.ModelAdmin):
    list_display = ('institute', 'doc_type', 'name', 'paper_format', 'is_default', 'modified')
    list_filter = ('doc_type', 'paper_format', 'is_default', 'institute')
    search_fields = ('name', 'school_display_name', 'institute__name')


@admin.register(PayrollEntry)
class PayrollEntryAdmin(admin.ModelAdmin):
    list_display = (
        'employee_name', 'employee_matricule', 'institute',
        'period_year', 'period_month', 'status', 'is_locked',
    )
    list_filter = ('institute', 'status', 'is_locked', 'period_year', 'period_month')
    search_fields = ('employee_name', 'employee_matricule', 'job_title')
    # Le Super-Admin suit l’état technique des bulletins, sans lire ni modifier les salaires.
    fields = readonly_fields = list_display

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IssuedFinancialDocument)
class IssuedFinancialDocumentAdmin(admin.ModelAdmin):
    list_display = (
        'document_number', 'doc_type', 'institute', 'recipient_name',
        'amount_total', 'status', 'is_original_printed', 'print_count', 'issued_at',
    )
    list_filter = ('doc_type', 'status', 'is_original_printed', 'institute')
    search_fields = ('document_number', 'recipient_name', 'verification_token')
    readonly_fields = ('verification_token', 'verification_signature', 'snapshot_data')

    def get_queryset(self, request):
        # Un bulletin contient un salaire individuel : il se consulte dans l’espace de l’école.
        return super().get_queryset(request).exclude(doc_type=DOC_TYPE_PAYSLIP)


@admin.register(FinancialDocumentAuditLog)
class FinancialDocumentAuditLogAdmin(admin.ModelAdmin):
    list_display = ('created', 'institute', 'action', 'document', 'performed_by', 'paper_format', 'is_duplicate')
    list_filter = ('action', 'is_duplicate', 'institute')
    search_fields = ('document__document_number', 'details')


@admin.register(DocumentSequence)
class DocumentSequenceAdmin(admin.ModelAdmin):
    list_display = ('institute', 'doc_type', 'year', 'month', 'last_number')
    list_filter = ('doc_type', 'year', 'institute')
