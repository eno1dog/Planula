"""The outbound policy: who may be fetched, and where a redirect may go.

These are the tests the audit said were missing. They are deterministic: the
DNS answer and the socket are both faked, so the assertions are about policy
rather than about this machine's resolver.
"""

from __future__ import annotations

import pytest
from planula import netguard as ng


class _Resp:
    def __init__(self, status, body=b"", headers=None):
        self.status = status
        self._body = body
        self._headers = headers or {}

    def read(self, n=-1):
        return self._body if n is None or n < 0 else self._body[:n]

    def getheaders(self):
        return list(self._headers.items())


class _Conn:
    def __init__(self, routes, seen):
        self.routes = routes
        self.seen = seen
        self.path = "/"

    def request(self, method, path, headers=None):
        self.path = path
        self.seen.append((method, path, dict(headers or {})))

    def getresponse(self):
        return _Resp(*self.routes[self.path])

    def close(self):
        pass


def _fake_transport(monkeypatch, routes, addresses):
    """Wire `fetch` to a table of (status, body, headers) by request path."""
    seen: list = []
    monkeypatch.setattr(ng, "_addresses", lambda host, port: addresses[host])
    monkeypatch.setattr(ng, "_pinned_connection", lambda *a, **k: _Conn(routes, seen))
    return seen


@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://127.0.0.1:8080/catalog/", True),
        ("http://localhost:8080/catalog/", True),
        ("http://10.0.0.5/catalog/", True),
        ("http://[::1]:9000/", True),
        ("https://catalog.example/catalog/", False),
        ("http://seedbox:8080/catalog/", False),
    ],
)
def test_only_an_address_counts_as_choosing_private(url, expected):
    assert ng.chosen_private(url) is expected


def test_a_name_that_resolves_private_is_not_an_opt_in(monkeypatch):
    """The old default was `url_is_private(url)`, so an A record was the opt-in:
    any catalog domain could become an internal-network GET proxy."""
    _fake_transport(monkeypatch, {}, {"catalog.example": ["10.0.0.5"]})
    with pytest.raises(ng.FetchError, match="private address"):
        ng.fetch("http://catalog.example/index.json")


def test_urls_from_manifests_refuse_private_even_when_the_origin_is_a_literal(monkeypatch):
    _fake_transport(monkeypatch, {}, {"10.0.0.5": ["10.0.0.5"]})
    with pytest.raises(ng.FetchError, match="private address"):
        ng.fetch("http://10.0.0.5/manifest.json", allow_private=False)


def test_a_literal_private_url_is_fetched(monkeypatch):
    _fake_transport(monkeypatch, {"/catalog/": (200, b"{}", {})}, {"127.0.0.1": ["127.0.0.1"]})
    assert ng.fetch("http://127.0.0.1:8080/catalog/").body == b"{}"


def test_a_private_origin_may_redirect_within_itself(monkeypatch):
    routes = {
        "/catalog": (302, b"", {"Location": "/catalog/"}),
        "/catalog/": (200, b"{}", {}),
    }
    _fake_transport(monkeypatch, routes, {"127.0.0.1": ["127.0.0.1"]})
    assert ng.fetch("http://127.0.0.1:8080/catalog").url.endswith("/catalog/")


def test_a_private_origin_may_not_redirect_into_the_metadata_service(monkeypatch):
    routes = {
        "/catalog/": (302, b"", {"Location": "http://169.254.169.254/latest/meta-data/"}),
        "/latest/meta-data/": (200, b"secret", {}),
    }
    _fake_transport(
        monkeypatch,
        routes,
        {"127.0.0.1": ["127.0.0.1"], "169.254.169.254": ["169.254.169.254"]},
    )
    with pytest.raises(ng.FetchError, match="private address"):
        ng.fetch("http://127.0.0.1:8080/catalog/")


def test_a_public_url_may_not_redirect_into_private_space(monkeypatch):
    routes = {"/c": (302, b"", {"Location": "http://10.0.0.5/"}), "/": (200, b"x", {})}
    _fake_transport(
        monkeypatch, routes, {"catalog.example": ["93.184.216.34"], "10.0.0.5": ["10.0.0.5"]}
    )
    with pytest.raises(ng.FetchError, match="private"):
        ng.fetch("http://catalog.example/c")
