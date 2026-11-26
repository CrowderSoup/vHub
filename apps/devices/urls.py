from django.urls import path

from . import views

urlpatterns = [
    path("pair/", views.pair, name="pair"),
    path("pair/poll", views.pair_poll, name="pair-poll"),
    path("activate/", views.activate, name="activate"),
]
