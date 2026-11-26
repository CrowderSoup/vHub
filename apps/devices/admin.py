from django.contrib import admin

from .models import HubDevice, PairingRequest


@admin.register(HubDevice)
class HubDeviceAdmin(admin.ModelAdmin):
    list_display = ["name", "household", "approved_by", "approved_at", "last_seen_at", "revoked_at"]
    readonly_fields = ["token_hash"]


@admin.register(PairingRequest)
class PairingRequestAdmin(admin.ModelAdmin):
    list_display = ["user_code", "status", "created_at", "expires_at"]
    exclude = ["pending_token", "device_code_hash"]
