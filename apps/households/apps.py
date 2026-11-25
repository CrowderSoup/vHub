from django.apps import AppConfig


class HouseholdsConfig(AppConfig):
    name = "apps.households"
    label = "households"

    def ready(self):
        from . import signals  # noqa: F401
