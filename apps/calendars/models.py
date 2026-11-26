from django.db import models

from apps.households.models import Household, HouseholdMember


class CalendarSource(models.Model):
    """An iCal feed shown on the hub: a Google Calendar's "secret address in
    iCal format", or any other ICS URL. The URL is a secret (it grants read
    access to the calendar), so it's never logged or shown in full."""

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="calendars")
    name = models.CharField(max_length=60)
    url = models.URLField(max_length=1000)
    # Whose calendar: their colour on the hub. Empty is everyone's.
    member = models.ForeignKey(HouseholdMember, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name

    @property
    def masked_url(self):
        host = self.url.split("://", 1)[-1].split("/", 1)[0]
        return f"{host}/…"
