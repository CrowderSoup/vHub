from django.contrib import admin

from .models import CalendarSource


@admin.register(CalendarSource)
class CalendarSourceAdmin(admin.ModelAdmin):
    list_display = ["name", "household", "member", "created_at"]
