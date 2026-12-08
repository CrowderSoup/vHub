import logging
import threading
import time

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponse, HttpResponseNotModified, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.households.access import household_required, hub_access
from apps.households.models import HouseholdMember

from .models import SlideshowPhoto
from .processing import NotAPhoto, display_copy
from .store import StoreError, get_store

log = logging.getLogger(__name__)

# A display copy never changes (a new photo gets a new id), so a browser may
# keep it for good. That's what stops the kitchen screen downloading every
# photo again on each loop.
IMMUTABLE = "private, max-age=31536000, immutable"


def _can_change(request, photo):
    return request.membership.role == HouseholdMember.Role.ADMIN or photo.uploaded_by_id == request.user.pk


@household_required
def manage(request):
    if request.method == "POST":
        return _upload(request)
    photos = SlideshowPhoto.objects.filter(household=request.household)
    for photo in photos:
        photo.can_change = _can_change(request, photo)
    return render(
        request,
        "photos/manage.html",
        {"household": request.household, "photos": photos, "max_mb": settings.PHOTO_MAX_UPLOAD_BYTES // 2**20},
    )


def _upload(request):
    files = request.FILES.getlist("photos")
    if not files:
        messages.error(request, "Pick at least one photo.")
        return redirect("photos:manage")
    store = get_store()
    added, problems = 0, []
    for upload in files:
        name = upload.name[:100]
        if upload.size > settings.PHOTO_MAX_UPLOAD_BYTES:
            problems.append(f"{name} is over {settings.PHOTO_MAX_UPLOAD_BYTES // 2**20} MB.")
            continue
        started = time.monotonic()
        try:
            copy = display_copy(upload)
        except NotAPhoto as exc:
            problems.append(f"{name}: {exc}")
            continue
        try:
            file_id = store.put(
                owner=request.household.vupload_owner,
                filename=f"photo-{int(time.time())}.webp",
                content_type=copy.content_type,
                data=copy.data,
            )
        except StoreError as exc:
            log.error("photo upload failed: %s", exc)
            if exc.code == "quota_exceeded":
                problems.append("The household's photo space is full. Delete some photos first.")
                break
            problems.append(f"{name} didn't save. Try again.")
            continue
        SlideshowPhoto.objects.create(
            household=request.household,
            uploaded_by=request.user,
            file_id=file_id,
            width=copy.width,
            height=copy.height,
            size=len(copy.data),
        )
        added += 1
        log.info(
            "photo added: %d bytes in, %d out, %dx%d, %.1fs",
            upload.size, len(copy.data), copy.width, copy.height, time.monotonic() - started,
        )
    if added:
        messages.success(request, f"Added {added} photo{'s' if added != 1 else ''} to the slideshow.")
    for problem in problems:
        messages.error(request, problem)
    return redirect("photos:manage")


class _PhotoStream:
    """A Download's bytes as an async iterable that closes safely.

    Under uvicorn a sync iterator would be read whole on the thread every sync
    view shares, holding up the hub's other requests; this reads each chunk
    from upstream on a thread of its own. Implementing close() lets Django's
    StreamingHttpResponse release the upstream response even if iteration never
    starts (early disconnect), and tracking an in-flight read avoids closing
    the file/socket from the event loop while a worker thread is mid-read.
    If upstream fails partway the response is cut short, and with its
    Content-Length the browser doesn't keep the broken copy.
    """

    def __init__(self, download):
        self._download = download
        self._lock = threading.Lock()
        self._reading = False
        self._closing = False
        self._closed = False

    def _read_one(self):
        with self._lock:
            if self._closing or self._closed:
                return None
            self._reading = True
        try:
            return next(self._download.chunks, None)
        finally:
            should_close = False
            with self._lock:
                self._reading = False
                if self._closing and not self._closed:
                    self._closed = True
                    should_close = True
            if should_close:
                self._download.close()

    def close(self):
        with self._lock:
            self._closing = True
            if self._reading or self._closed:
                return
            self._closed = True
        self._download.close()

    async def __aiter__(self):
        read = sync_to_async(self._read_one, thread_sensitive=False)
        try:
            while (chunk := await read()) is not None:
                yield chunk
        finally:
            self.close()


def _body(download):
    return _PhotoStream(download)


@hub_access
def image(request, photo_id):
    photo = get_object_or_404(SlideshowPhoto, pk=photo_id, household=request.household)
    etag = f'"{photo.file_id}"'
    if request.headers.get("If-None-Match") == etag:
        response = HttpResponseNotModified()
    else:
        # Streamed through vHub rather than redirected to vUpload's presigned
        # URL: that lasts 5 minutes, so it can't carry the immutable caching,
        # and the photo stays behind hub_access (AGENTS.md).
        try:
            download = get_store().open(photo.file_id)
        except StoreError as exc:
            if exc.status == 404 or exc.code == "not_found":
                raise Http404() from exc
            log.error("photo %s unavailable: %s", photo.pk, exc)
            return HttpResponse(status=502)
        response = StreamingHttpResponse(_body(download), content_type="image/webp")
        if download.length is not None:
            response["Content-Length"] = str(download.length)
    response["ETag"] = etag
    response["Cache-Control"] = IMMUTABLE
    return response


@require_POST
@household_required
def toggle_hidden(request, photo_id):
    photo = get_object_or_404(SlideshowPhoto, pk=photo_id, household=request.household)
    if not _can_change(request, photo):
        raise Http404()
    photo.is_hidden = not photo.is_hidden
    photo.save(update_fields=["is_hidden"])
    return redirect("photos:manage")


@require_POST
@household_required
def delete(request, photo_id):
    photo = get_object_or_404(SlideshowPhoto, pk=photo_id, household=request.household)
    if not _can_change(request, photo):
        raise Http404()
    try:
        get_store().delete(photo.file_id)
    except StoreError as exc:
        log.error("photo %s not deleted from the store: %s", photo.pk, exc)
        messages.error(request, "That photo couldn't be deleted. Try again.")
        return redirect("photos:manage")
    photo.delete()
    messages.success(request, "Photo deleted.")
    return redirect("photos:manage")
