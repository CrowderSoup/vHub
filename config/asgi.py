"""vHub under uvicorn: `uvicorn config.asgi:application`.

/healthz is answered here, before Django, so kamal-proxy's checks never touch
the database.
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django_app = get_asgi_application()


async def application(scope, receive, send):
    if scope["type"] == "lifespan":
        # uvicorn's startup/shutdown handshake. Django doesn't take it (it
        # raised "can only handle ASGI/HTTP connections" on every start).
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] == "http" and scope.get("path") == "/healthz":
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"ok"})
        return
    await django_app(scope, receive, send)
