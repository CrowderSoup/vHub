from django.urls import path

from . import live, views

app_name = "hub"
urlpatterns = [
    path("", views.home, name="home"),
    path("week/", views.week, name="week"),
    path("day/everyone/", views.day, name="day-everyone"),
    path("day/<int:member_id>/", views.day, name="day"),
    path("chores/<int:task_id>/done", views.complete_chore, name="complete-chore"),
    path("lists/<uuid:list_id>/", views.list_detail, name="list"),
    path("lists/<uuid:list_id>/items", views.add_item, name="add-item"),
    path("idle/", views.idle, name="idle"),
    path("events", live.events, name="events"),
    path("weather", views.weather, name="weather"),
]
