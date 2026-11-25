from django.contrib import admin

from .models import Household, HouseholdList, HouseholdMember


class MemberInline(admin.TabularInline):
    model = HouseholdMember
    extra = 0


class ListInline(admin.TabularInline):
    model = HouseholdList
    extra = 0


@admin.register(Household)
class HouseholdAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "timezone", "vtodo_workspace_id"]
    prepopulated_fields = {"slug": ["name"]}
    inlines = [MemberInline, ListInline]
