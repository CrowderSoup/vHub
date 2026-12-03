from django.urls import path

from apps.boards import views as board_views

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
    path("board/", board_views.board, name="board"),
    path("board/strokes", board_views.add_stroke, name="board-add"),
    path("board/strokes/delete", board_views.delete_strokes, name="board-delete"),
    path("board/strokes/restore", board_views.restore_strokes, name="board-restore"),
    path("board/clear", board_views.clear, name="board-clear"),
    path("board/restore-cleared", board_views.restore_cleared, name="board-restore-cleared"),
    path("board/changes", board_views.changes, name="board-changes"),
    path("idle/", views.idle, name="idle"),
    path("events", live.events, name="events"),
    path("weather", views.weather, name="weather"),
]
