from django.contrib import admin

from .models import SlideshowConfig, SlideshowPhoto


@admin.register(SlideshowConfig)
class SlideshowConfigAdmin(admin.ModelAdmin):
    list_display = ["household", "idle_after_seconds", "photo_interval_seconds", "night_start", "night_end"]


@admin.register(SlideshowPhoto)
class SlideshowPhotoAdmin(admin.ModelAdmin):
    list_display = ["id", "household", "uploaded_by", "width", "height", "size", "is_hidden", "created_at"]
    list_filter = ["household", "is_hidden"]
    readonly_fields = ["file_id", "width", "height", "size", "uploaded_by", "created_at"]
