"""The Board: a whiteboard the household shares, drawn on with a finger on
the kitchen screen or on a phone.

A board is a stack of strokes, kept as vectors rather than a picture, so
it can be undone, erased stroke by stroke, kept in step between screens,
drawn sharp at any size and redrawn in the dark theme's colours. Points
are whole numbers in a WIDTH x HEIGHT space, whatever the screen.

Every change moves Board.revision on by one and tags what it touched with
the new number, so "what changed since N" is one query (apps/boards/views.py).
Nothing is deleted straight away: an erased or cleared stroke gets
deleted_rev, can be brought back, and is purged after PURGE_AFTER.
"""

import datetime as dt
import uuid

from django.db import models, transaction
from django.utils import timezone

from apps.households.models import Household

WIDTH, HEIGHT = 1600, 1000
# Colour names, not hex: each is a vSuite token (hub.css), so the dark
# theme redraws ink light.
COLORS = ["ink", "teal", "success", "marigold", "copper", "danger"]
# Line widths in board units.
WIDTHS = {"pen": 6, "marker": 18}
MAX_POINTS = 2000  # per stroke; board.js starts a new stroke past it
MAX_STROKES = 3000  # visible on a board
PURGE_AFTER = dt.timedelta(days=7)


class BoardFull(Exception):
    pass


class Board(models.Model):
    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="boards")
    title = models.CharField(max_length=40, default="Board")
    revision = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(default=timezone.now)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.title} ({self.household})"

    @classmethod
    def for_household(cls, household):
        board = cls.objects.filter(household=household).first()
        return board or cls.objects.create(household=household)

    def visible_strokes(self):
        return self.strokes.filter(deleted_rev__isnull=True).order_by("rev", "id")

    # Changes. Each runs in a transaction holding the board's row, so two
    # screens drawing at once get distinct revisions.

    def _next_revision(self):
        locked = Board.objects.select_for_update().get(pk=self.pk)
        locked.revision += 1
        locked.updated_at = timezone.now()
        locked.save(update_fields=["revision", "updated_at"])
        self.revision, self.updated_at = locked.revision, locked.updated_at
        return locked.revision

    def add_stroke(self, client_id, points, color, width, member=None, device=None):
        """Adds a stroke, or returns the one already added with this
        client_id (a retry)."""
        with transaction.atomic():
            existing = self.strokes.filter(client_id=client_id).first()
            if existing:
                return existing
            if self.strokes.filter(deleted_rev__isnull=True).count() >= MAX_STROKES:
                raise BoardFull()
            rev = self._next_revision()
            return self.strokes.create(
                client_id=client_id, points=points, color=color, width=width, rev=rev, member=member, device=device
            )

    def delete_strokes(self, client_ids):
        """Erase (or undo drawing) these strokes. Unknown ones are ignored."""
        with transaction.atomic():
            strokes = self.strokes.filter(client_id__in=client_ids, deleted_rev__isnull=True)
            if not strokes.exists():
                return 0
            rev = self._next_revision()
            return strokes.update(deleted_rev=rev, deleted_at=timezone.now(), clear_batch=None)

    def restore_strokes(self, client_ids):
        """Undo an erase. They come back on top, as new to other screens."""
        with transaction.atomic():
            strokes = self.strokes.filter(client_id__in=client_ids, deleted_rev__isnull=False)
            if not strokes.exists():
                return 0
            if self.strokes.filter(deleted_rev__isnull=True).count() >= MAX_STROKES:
                raise BoardFull()
            rev = self._next_revision()
            return strokes.update(rev=rev, deleted_rev=None, deleted_at=None, clear_batch=None)

    def clear(self, upto):
        """Clears what was on the board at revision `upto`; anything drawn
        since (on a phone, say, during the Undo window) stays. Returns the
        batch, which restore_cleared() brings back."""
        with transaction.atomic():
            strokes = self.strokes.filter(deleted_rev__isnull=True, rev__lte=upto)
            if not strokes.exists():
                return None
            batch = uuid.uuid4()
            rev = self._next_revision()
            strokes.update(deleted_rev=rev, deleted_at=timezone.now(), clear_batch=batch)
        self.purge()
        return batch

    def last_cleared(self):
        """The batch of the last clear that can still be brought back."""
        stroke = (
            self.strokes.filter(clear_batch__isnull=False, deleted_rev__isnull=False)
            .order_by("-deleted_rev")
            .first()
        )
        return stroke.clear_batch if stroke else None

    def restore_cleared(self):
        batch = self.last_cleared()
        if batch is None:
            return 0
        ids = list(self.strokes.filter(clear_batch=batch).values_list("client_id", flat=True))
        with transaction.atomic():
            room = MAX_STROKES - self.strokes.filter(deleted_rev__isnull=True).count()
            if room <= 0:
                raise BoardFull()
            rev = self._next_revision()
            return self.strokes.filter(client_id__in=ids[:room]).update(
                rev=rev, deleted_rev=None, deleted_at=None, clear_batch=None
            )

    def purge(self):
        cutoff = timezone.now() - PURGE_AFTER
        self.strokes.filter(deleted_at__lt=cutoff).delete()


class Stroke(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="strokes")
    # Made by the screen that drew it, so a retried send can't add it twice.
    client_id = models.UUIDField()
    # [x0, y0, x1, y1, ...] in board units (WIDTH x HEIGHT).
    points = models.JSONField()
    color = models.CharField(max_length=12, choices=[(c, c) for c in COLORS], default="ink")
    width = models.CharField(max_length=8, choices=[(w, w) for w in WIDTHS], default="pen")
    rev = models.PositiveIntegerField()
    deleted_rev = models.PositiveIntegerField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    clear_batch = models.UUIDField(null=True, blank=True)
    # Who drew it: an adult signed in, or the screen. Kept, not shown.
    member = models.ForeignKey(
        "households.HouseholdMember", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    device = models.ForeignKey("devices.HubDevice", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["board", "client_id"], name="one_stroke_per_client_id")]
        indexes = [
            models.Index(fields=["board", "rev"], name="stroke_board_rev"),
            models.Index(fields=["board", "deleted_rev"], name="stroke_board_deleted_rev"),
        ]

    def __str__(self):
        return f"Stroke {self.client_id} on {self.board}"

    def as_json(self):
        return {"id": str(self.client_id), "p": self.points, "c": self.color, "w": self.width, "r": self.rev}
