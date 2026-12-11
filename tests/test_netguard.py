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


@pytest.mark.parametrize(
    "address,expected",
    [
        # The IPv4 inside each form is what the network dials, so it decides.
        ("64:ff9b::7f00:1", False),  # NAT64 -> 127.0.0.1
        ("64:ff9b::a9fe:a9fe", False),  # NAT64 -> 169.254.169.254
        ("::127.0.0.1", False),  # IPv4-compatible
        ("::ffff:169.254.169.254", False),  # IPv4-mapped
        ("2002:7f00:1::", False),  # 6to4 -> 127.0.0.1
        ("64:ff9b::808:808", True),  # NAT64 -> 8.8.8.8
        ("2606:4700:4700::1111", True),
        ("8.8.8.8", True),
        ("10.0.0.5", False),
    ],
)
def test_ipv6_forms_are_judged_by_the_ipv4_they_carry(address, expected):
    """`is_global` did not look inside NAT64/6to4 on every CPython release."""
    assert ng._is_public(address) is expected


def test_check_metadata_paths_refuses_an_unsafe_name(monkeypatch):
    """libtorrent flattens `..` today; Planula refuses the name regardless."""

    class _Files:
        def __init__(self, paths):
            self.paths = paths

        def file_flags(self, i):
            return 0

        def file_path(self, i):
            return self.paths[i]

    class _TI:
        def __init__(self, paths):
            self._f = _Files(paths)

        def files(self):
            return self._f

        def num_files(self):
            return len(self._f.paths)

    from planula import engine

    with pytest.raises(engine.EngineError, match="unsafe payload path"):
        engine.check_metadata_paths(_TI(["ok/model.gguf", "../escape.bin"]))
    engine.check_metadata_paths(_TI(["ok/model.gguf"]))


def test_a_webseed_at_a_private_address_is_refused(monkeypatch):
    """libtorrent fetches webseeds itself, and it does not refuse a literal."""
    monkeypatch.setattr(ng, "_addresses", lambda host, port: ["127.0.0.1"])
    refusal = ng.webseed_refusal(["http://weird.example/"], allow_private=False)
    assert refusal and "not a public address" in refusal
    assert "--allow-private-webseeds" in refusal
    # The documented opt-in for a mirror you run still works.
    assert ng.webseed_refusal(["http://weird.example/"], allow_private=True) is None


def test_a_public_webseed_is_allowed(monkeypatch):
    monkeypatch.setattr(ng, "_addresses", lambda host, port: ["93.184.216.34"])
    assert ng.webseed_refusal(["https://cdn.example/models/"], allow_private=False) is None


def test_a_non_http_webseed_is_refused():
    refusal = ng.webseed_refusal(["file:///etc/passwd"], allow_private=False)
    assert refusal and "not http or https" in refusal


def test_an_unresolvable_webseed_is_not_a_refusal(monkeypatch):
    """Offline is not hostile: libtorrent would fail the same way."""

    def _boom(host, port):
        raise ng.FetchError("cannot resolve")

    monkeypatch.setattr(ng, "_addresses", _boom)
    assert ng.webseed_refusal(["https://gone.example/x"], allow_private=False) is None
