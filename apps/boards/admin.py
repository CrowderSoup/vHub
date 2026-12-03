from django.contrib import admin

from .models import Board, Stroke


@admin.register(Board)
class BoardAdmin(admin.ModelAdmin):
    list_display = ["title", "household", "revision", "updated_at"]
    list_filter = ["household"]


@admin.register(Stroke)
class StrokeAdmin(admin.ModelAdmin):
    list_display = ["client_id", "board", "color", "width", "rev", "deleted_rev", "member", "device", "created_at"]
    list_filter = ["board", "color"]
    readonly_fields = ["client_id", "points", "rev", "deleted_rev", "deleted_at", "clear_batch", "created_at"]
