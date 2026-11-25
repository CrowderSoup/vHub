import datetime as dt

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.households.models import Household


class SlideshowConfig(models.Model):
    household = models.OneToOneField(Household, on_delete=models.CASCADE, primary_key=True, related_name="slideshow")
    idle_after_seconds = models.PositiveIntegerField(default=300)
    photo_interval_seconds = models.PositiveIntegerField(default=15)
    # Between these the idle screen is a dim clock, no photos.
    night_start = models.TimeField(default=dt.time(21, 0))
    night_end = models.TimeField(default=dt.time(6, 0))

    def __str__(self):
        return f"Slideshow for {self.household}"

    @classmethod
    def for_household(cls, household):
        config, _ = cls.objects.get_or_create(household=household)
        return config

    def is_night(self, household, now=None) -> bool:
        local = (now or timezone.now()).astimezone(household.tz).time()
        if self.night_start == self.night_end:
            return False
        if self.night_start < self.night_end:
            return self.night_start <= local < self.night_end
        return local >= self.night_start or local < self.night_end


class SlideshowPhoto(models.Model):
    """A display copy (WebP, at most PHOTO_MAX_EDGE on its long side, no
    EXIF) of a photo someone uploaded. The original isn't kept."""

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="photos")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    # The vUpload file id, or the local file's name without VUPLOAD_URL.
    file_id = models.CharField(max_length=64, unique=True)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()
    is_hidden = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Photo {self.pk} ({self.household})"
