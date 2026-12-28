from django.contrib import admin
from .models import (AcademicSession,
                     Semester, Department,
                     Batch, TempSerialID,
                     Subject)


class AcademicSessionAdmin(admin.ModelAdmin):
    list_display = ('year', 'created_by')


class ParInscription(admin.ModelAdmin):
    """Classes et promotions s'ouvrent à l'inscription d'un élève."""
    def has_add_permission(self, request):
        return False


class BatchAdmin(ParInscription):
    list_display = ('year', 'number', 'department',)


class TempSerialIDAdmin(admin.ModelAdmin):
    list_display = ('year', 'serial', 'department', 'student')


admin.site.register(AcademicSession, AcademicSessionAdmin)
admin.site.register(Batch, BatchAdmin)
admin.site.register(TempSerialID, TempSerialIDAdmin)
admin.site.register(Semester)
admin.site.register(Department, ParInscription)
admin.site.register(Subject)