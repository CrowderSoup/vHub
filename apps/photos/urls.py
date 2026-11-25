from django.urls import path

from . import views

app_name = "photos"
urlpatterns = [
    path("", views.manage, name="manage"),
    path("<int:photo_id>.webp", views.image, name="image"),
    path("<int:photo_id>/hide", views.toggle_hidden, name="toggle-hidden"),
    path("<int:photo_id>/delete", views.delete, name="delete"),
]
