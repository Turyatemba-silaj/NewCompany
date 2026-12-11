from django.contrib import admin
from .models import Organization, Branch, Department


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    list_display = (
        "code", "name", "email",
        "phone", "is_active"
    )
    search_fields = ("name", "code")
    list_filter = ("is_active",)
    readonly_fields = ("created_at", "updated_at")
    ordering = ("name",)


@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    list_display = (
        "code", "name", "organization",
        "region", "is_headquarters", "is_active"
    )
    search_fields = (
        "name", "code", "organization__name"
    )
    list_filter = (
        "organization", "region",
        "is_headquarters", "is_active"
    )
    readonly_fields = ("created_at", "updated_at")
    ordering = ("organization", "name")


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = (
        "code", "name",
        "organization", "is_active"
    )
    search_fields = ("name", "code")
    list_filter = ("organization", "is_active")
    readonly_fields = ("created_at", "updated_at")
    ordering = ("organization", "name")
