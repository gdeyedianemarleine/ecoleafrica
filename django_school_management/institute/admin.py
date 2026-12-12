from import_export import resources
from import_export.admin import ImportExportModelAdmin

from django.contrib import admin

from .models import (
    InstituteProfile, TextWidget,
    ListWidget, WidgetListItem, City, EducationBoard
)


class InstituteProfileResource(resources.ModelResource):
    class Meta:
        model = InstituteProfile
        exclude = ('school_code',)


class InstituteProfileAdmin(ImportExportModelAdmin):
    resource_class = InstituteProfileResource
    list_display = ('name', 'school_code', 'active', 'institute_type')
    readonly_fields = ('school_code', 'created_by')
    fields = ('name', 'school_code', 'motto', 'site_title', 'site_favicon', 'logo', 'logo_small',
              'date_of_estashment', 'country', 'institute_type', 'current_session', 'curriculum',
              'active', 'super_admin_index_title', 'created_by')


class WidgetListItemResource(resources.ModelResource):
    class Meta:
        model = WidgetListItem


class WidgetListItemInline(admin.TabularInline):
    model = WidgetListItem


class ListWidgetResource(resources.ModelResource):
    class Meta:
        model = ListWidget


class ListWidgetAdmin(ImportExportModelAdmin, admin.ModelAdmin):
    inlines = [
            WidgetListItemInline,
    ]
    resource_class = ListWidgetResource


class TextWidgetResource(resources.ModelResource):
    class Meta:
        model = TextWidget


class TextWidgetAdmin(ImportExportModelAdmin):
    resource_class = TextWidgetResource


class CityResource(resources.ModelResource):
    class Meta:
        model = City


class CityAdmin(ImportExportModelAdmin):
    resource_class = CityResource
    list_display = ('name', 'country', 'code')
    list_filter = ('country',)
    search_fields = ('name', 'code')


admin.site.register(InstituteProfile, InstituteProfileAdmin)
admin.site.register(TextWidget, TextWidgetAdmin)
admin.site.register(ListWidget, ListWidgetAdmin)
admin.site.register(WidgetListItem)
admin.site.register(City, CityAdmin)


class EducationBoardAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'country')
    list_filter = ('country',)
    search_fields = ('name', 'code')


admin.site.register(EducationBoard, EducationBoardAdmin)
