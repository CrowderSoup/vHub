from django.test import RequestFactory
from django.views.defaults import server_error


def test_server_error_page_reloads_itself():
    """The kitchen screen's shell doesn't retry an HTTP error page, so the 500
    page reloads by itself and is readable on the shell's dark background."""
    response = server_error(RequestFactory().get("/hub/idle/"))
    html = response.content.decode()
    assert response.status_code == 500
    assert '<meta http-equiv="refresh" content="30">' in html
    assert "background: #11161D" in html
    assert "{%" not in html
