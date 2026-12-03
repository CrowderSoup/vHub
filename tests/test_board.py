import datetime as dt
import json
import uuid

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.boards import models as board_models
from apps.boards.models import Board, Stroke
from apps.households.models import Household


def stroke(points=(10, 10, 200, 120, 400, 300), color="ink", width="pen", sid=None):
    return {"id": str(sid or uuid.uuid4()), "p": list(points), "c": color, "w": width}


def add(client, s):
    return client.post(reverse("hub:board-add"), {"stroke": json.dumps(s)})


def changes(client, since):
    return client.get(reverse("hub:board-changes"), {"since": since})


def test_board_needs_sign_in(client, db):
    assert client.get(reverse("hub:board")).status_code == 302
    assert client.post(reverse("hub:board-add"), {"stroke": json.dumps(stroke())}).status_code == 302


def test_board_screen(signed_in, household):
    resp = signed_in.get(reverse("hub:board"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "data-board" in html
    assert 'id="board-data"' in html
    assert 'data-color="danger"' in html
    assert 'data-screen="board"' in html
    assert Board.objects.filter(household=household).count() == 1


def test_add_stroke_and_see_it(signed_in, household):
    s = stroke()
    resp = add(signed_in, s)
    assert resp.status_code == 200
    assert resp.json() == {"rev": 1}
    board = Board.objects.get(household=household)
    assert board.revision == 1
    saved = board.strokes.get()
    assert saved.points == s["p"]
    assert saved.member.display_name == "Aaron"
    # On the screen when it's opened again.
    assert s["id"] in signed_in.get(reverse("hub:board")).content.decode()


def test_add_is_idempotent(signed_in, household):
    s = stroke()
    add(signed_in, s)
    assert add(signed_in, s).json() == {"rev": 1}
    board = Board.objects.get(household=household)
    assert board.strokes.count() == 1
    assert board.revision == 1


def test_points_are_rounded_and_kept_on_the_board(signed_in, household):
    add(signed_in, stroke(points=(-50, 10.6, 99999, 2000)))
    assert Stroke.objects.get().points == [0, 11, 1600, 1000]


@pytest.mark.parametrize(
    "bad",
    [
        stroke(color="chartreuse"),
        stroke(width="crayon"),
        stroke(points=(1, 2, 3)),
        stroke(points=()),
        stroke(points=("a", 1)),
        stroke(points=(True, 1)),
        {"id": "not-a-uuid", "p": [1, 2], "c": "ink", "w": "pen"},
    ],
)
def test_bad_strokes_are_refused(signed_in, bad):
    assert add(signed_in, bad).status_code == 400
    assert not Stroke.objects.exists()


def test_too_many_points_refused(signed_in):
    assert add(signed_in, stroke(points=[5] * (board_models.MAX_POINTS * 2 + 2))).status_code == 400


def test_a_full_board_says_so(signed_in, monkeypatch):
    monkeypatch.setattr(board_models, "MAX_STROKES", 2)
    assert add(signed_in, stroke()).status_code == 200
    assert add(signed_in, stroke()).status_code == 200
    resp = add(signed_in, stroke())
    assert resp.status_code == 409
    assert "full" in resp.content.decode()


def test_changes_since(signed_in):
    assert changes(signed_in, 0).status_code == 204
    a, b = stroke(), stroke(color="teal")
    add(signed_in, a)
    add(signed_in, b)
    data = changes(signed_in, 0).json()
    assert data["revision"] == 2
    assert [s["id"] for s in data["added"]] == [a["id"], b["id"]]
    assert data["deleted"] == []
    assert [s["id"] for s in changes(signed_in, 1).json()["added"]] == [b["id"]]
    assert changes(signed_in, 2).status_code == 204


def test_erase_and_bring_back(signed_in, household):
    a, b = stroke(), stroke()
    add(signed_in, a)
    add(signed_in, b)
    resp = signed_in.post(reverse("hub:board-delete"), {"ids": f"{a['id']},nonsense"})
    assert resp.status_code == 204
    data = changes(signed_in, 2).json()
    assert data["deleted"] == [a["id"]]
    assert data["added"] == []
    board = Board.objects.get(household=household)
    assert [str(s.client_id) for s in board.visible_strokes()] == [b["id"]]

    signed_in.post(reverse("hub:board-restore"), {"ids": a["id"]})
    data = changes(signed_in, 3).json()
    assert [s["id"] for s in data["added"]] == [a["id"]]  # back, on top
    assert board.visible_strokes().count() == 2


def test_erasing_nothing_moves_nothing(signed_in, household):
    add(signed_in, stroke())
    signed_in.post(reverse("hub:board-delete"), {"ids": str(uuid.uuid4())})
    assert Board.objects.get(household=household).revision == 1


def test_clear_keeps_what_was_drawn_since(signed_in, household):
    old, new = stroke(), stroke()
    add(signed_in, old)
    add(signed_in, new)  # e.g. drawn on a phone during the Undo window
    assert signed_in.post(reverse("hub:board-clear") + "?upto=1").status_code == 204
    board = Board.objects.get(household=household)
    assert [str(s.client_id) for s in board.visible_strokes()] == [new["id"]]
    assert changes(signed_in, 2).json()["deleted"] == [old["id"]]


def test_clear_needs_a_revision(signed_in):
    assert signed_in.post(reverse("hub:board-clear")).status_code == 400


def test_restore_the_last_cleared_board(signed_in, household):
    a, b = stroke(), stroke()
    add(signed_in, a)
    add(signed_in, b)
    signed_in.post(reverse("hub:board-clear") + "?upto=2")
    board = Board.objects.get(household=household)
    assert board.visible_strokes().count() == 0
    assert changes(signed_in, 2).json()["restorable"] is True
    assert b'"restorable": true' in signed_in.get(reverse("hub:board")).content

    assert signed_in.post(reverse("hub:board-restore-cleared")).status_code == 204
    assert board.visible_strokes().count() == 2
    data = changes(signed_in, 3).json()
    assert {s["id"] for s in data["added"]} == {a["id"], b["id"]}
    assert data["restorable"] is False


def test_old_deleted_strokes_are_purged(signed_in, household):
    a, b = stroke(), stroke()
    add(signed_in, a)
    add(signed_in, b)
    signed_in.post(reverse("hub:board-delete"), {"ids": a["id"]})
    Stroke.objects.filter(client_id=a["id"]).update(deleted_at=timezone.now() - dt.timedelta(days=8))
    signed_in.post(reverse("hub:board-clear") + "?upto=3")
    assert not Stroke.objects.filter(client_id=a["id"]).exists()
    assert Stroke.objects.filter(client_id=b["id"]).exists()  # cleared just now: can come back


def test_another_households_board_is_separate(signed_in, household, django_user_model):
    from apps.households.models import HouseholdMember

    other = Household.objects.create(name="Other", slug="other")
    user = django_user_model.objects.create_user("zed")
    HouseholdMember.objects.create(household=other, user=user, display_name="Zed", role="admin")
    s = stroke()
    add(signed_in, s)

    from django.test import Client

    theirs = Client()
    theirs.force_login(user)
    assert changes(theirs, 0).status_code == 204
    theirs.post(reverse("hub:board-delete"), {"ids": s["id"]})
    theirs.post(reverse("hub:board-clear") + "?upto=99")
    assert Board.objects.get(household=household).visible_strokes().count() == 1


def test_home_shows_the_board_card(signed_in):
    html = signed_in.get("/hub/").content.decode()
    assert 'href="/hub/board/"' in html
    assert "Tap to draw" in html
    add(signed_in, stroke(points=(10, 10)))
    add(signed_in, stroke(points=(0, 0, 5, 5, 100, 100, 400, 400), color="danger", width="marker"))
    html = signed_in.get("/hub/").content.decode()
    assert "Tap to draw" not in html
    assert 'class="board-svg"' in html
    assert 'class="bc-ink bw-pen" d="M10 10l0 0"' in html
    # Thinned for the small picture: (5, 5) is too close to (0, 0) to keep.
    assert 'class="bc-danger bw-marker" d="M0 0Q100 100 250 250L400 400"' in html


def test_board_on_the_idle_screen_only_when_fresh(signed_in, household, daytime):
    assert "board-slide" not in signed_in.get(reverse("hub:idle")).content.decode()
    add(signed_in, stroke())
    assert "board-slide" in signed_in.get(reverse("hub:idle")).content.decode()
    Board.objects.filter(household=household).update(updated_at=timezone.now() - dt.timedelta(days=2))
    assert "board-slide" not in signed_in.get(reverse("hub:idle")).content.decode()


def test_fingerprint_moves_when_the_board_changes(signed_in, household):
    from apps.hub import live

    Board.for_household(household)
    before = live.compute_fingerprint(household)
    add(signed_in, stroke())
    assert live.compute_fingerprint(household) != before


def test_a_paired_screen_draws_as_itself(client, household):
    from apps.devices.models import HubDevice, hash_secret
    from apps.devices.pairing import COOKIE

    device = HubDevice.objects.create(household=household, name="Kitchen", token_hash=hash_secret("tok"))
    client.cookies[COOKIE] = "tok"
    assert add(client, stroke()).status_code == 200
    saved = Stroke.objects.get()
    assert saved.device == device
    assert saved.member is None
