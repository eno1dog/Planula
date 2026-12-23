"""Request guards shared by the local HTTP servers (`web`, `daemon`, `webseed`).

A loopback server is not private just because it is loopback. Any web page can
send a request to 127.0.0.1, and DNS rebinding can turn an attacker-controlled
domain into an origin the browser believes is ours. "It only listens on
localhost" is therefore not a security boundary; these checks are:

* **Host** must be a name we actually serve — loopback, an IP literal, this
  machine's hostname, or an entry in ``PLANULA_ALLOWED_HOSTS``. A rebinding
  attack always arrives with the attacker's domain in Host, so it dies here.
* **POST** must be ``application/json``. That forces a CORS preflight, which we
  never answer, so a hostile page cannot submit a "simple" form post.
* **Origin**, when present, must match the Host we are serving.
* Bodies are size-capped, and responses carry ``nosniff``/``no-store`` so a
  stray JSON response is never rendered as HTML.
* Every request has one wall-clock deadline (request line + headers + body) and
  each handler thread is bounded by a concurrency cap, so neither a slowloris
  nor a request flood can pin the process.

Nothing here is a substitute for the token: the write actions require it. These
guards make the *transport* boring; the token is the authorisation.
"""

from __future__ import annotations

import http.client
import http.server
import io
import ipaddress
import os
import socket
import struct
import sys
import threading
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from . import fsutil

MAX_JSON_BYTES = 1 << 20  # 1 MiB is far more than any control request needs
MAX_INDEX_BYTES = 32 << 20
MAX_MANIFEST_BYTES = 8 << 20
DEFAULT_PORTS = {"http": 80, "https": 443}

# One request — request line, headers and body — must finish inside this many
# seconds. Clients that trickle bytes stay comfortably under a per-recv socket
# timeout, which is why a deadline (not a timeout) is the control.
REQUEST_DEADLINE = 15.0
# Handler threads per server. Past the cap a connection is answered 503 and
# closed without a thread ever being spawned for it.
MAX_CONCURRENT_REQUESTS = 128
BUSY_BODY = b"server busy\n"


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes
    headers: dict[str, str]
    url: str


def _split_host(value: str) -> tuple[str, int | None]:
    """'[::1]:8080' -> ('::1', 8080); 'example.com' -> ('example.com', None)."""
    value = value.strip()
    if value.startswith("["):
        host, _, rest = value[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
        return host.lower(), int(port) if port.isdigit() else None
    if value.count(":") == 1:
        host, port = value.rsplit(":", 1)
        return host.lower(), int(port) if port.isdigit() else None
    return value.lower(), None


def allowed_hosts(bind_host: str | None = None) -> set[str]:
    """Names that may appear in Host: for this process.

    A reverse proxy in front of `planula web` forwards the *public* name in the
    Host header, which is not in this set, so the node answers 421. That is the
    DNS-rebinding defence doing its job: an attacker's domain cannot become a
    name we serve just by pointing at us. A proxied deployment must therefore
    list its public name(s) in ``PLANULA_ALLOWED_HOSTS`` (comma-separated, in
    the service environment); the default set must not be widened instead.
    """
    hosts = {"localhost", "127.0.0.1", "::1", socket.gethostname().lower()}
    if bind_host and bind_host not in ("0.0.0.0", "::", ""):
        hosts.add(bind_host.lower())
    if extra := os.environ.get("PLANULA_ALLOWED_HOSTS"):
        for item in extra.split(","):
            item = item.strip()
            if item:
                hosts.add(_split_host(item)[0])
    return hosts


def host_ok(host_header: str | None, bind_host: str | None = None) -> bool:
    if not host_header:
        return False
    host, _port = _split_host(host_header)
    try:
        ipaddress.ip_address(host)  # any literal IP is fine; rebinding needs a name
        return True
    except ValueError:
        pass
    return host in allowed_hosts(bind_host)


def origin_ok(origin: str | None, host_header: str | None) -> bool:
    """True when the request is same-origin or carries no Origin at all."""
    if not origin or not host_header:
        return True
    if origin == "null":
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    origin_host, origin_port = _split_host(parts.netloc)
    request_host, request_port = _split_host(host_header)
    return origin_host == request_host and origin_port == request_port


def is_loopback(host: str | None) -> bool:
    """True for binds that are not reachable from another machine.

    An empty or missing host is *not* loopback: `--bind ""` makes http.server
    bind every interface, and treating it as safe skipped the token that an
    off-loopback bind requires. `None` (no bind configured at all) still means
    the caller's default, which is loopback.
    """
    if host is None:
        return True
    host = host.strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check(
    handler, *, bind_host: str | None = None, require_json: bool = True
) -> tuple[int, str] | None:
    """Validate a request; return (status, message) to reject, or None."""
    host = handler.headers.get("Host")
    if not host_ok(host, bind_host):
        return 421, "unexpected Host header — set PLANULA_ALLOWED_HOSTS to serve this name"
    if handler.command in ("POST", "PUT", "PATCH", "DELETE"):
        ctype = (handler.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if require_json and ctype != "application/json":
            return 415, "write requests must be application/json"
        if not origin_ok(handler.headers.get("Origin"), host):
            return 403, "cross-origin request refused"
    return None


def read_json(handler, limit: int = MAX_JSON_BYTES) -> dict:
    """Read a JSON object body with a hard size cap."""
    # No client of these APIs streams a body. A chunked request has no
    # Content-Length, so the size cap above cannot be enforced and the body
    # would be left on a keep-alive connection to be read as the next request.
    if handler.headers.get("Transfer-Encoding"):
        raise ValueError("chunked request bodies are not accepted")
    try:
        n = int(handler.headers.get("Content-Length") or 0)
    except ValueError as e:
        raise ValueError("invalid Content-Length") from e
    if n < 0 or n > limit:
        raise ValueError(f"request body too large (max {limit} bytes)")
    raw = handler.rfile.read(n) if n else b""
    if not raw:
        return {}
    data = fsutil.loads_json(raw)
    if not isinstance(data, dict):
        raise ValueError("request body must be a JSON object")
    return data


# --- per-request deadline and thread cap --------------------------------------


class _DeadlineReader(io.RawIOBase):
    """Raw socket reader that gives every recv only the time left on the clock.

    ``BaseHTTPRequestHandler.timeout`` bounds each recv, so a slowloris that
    sends one byte just inside every timeout can hold a thread indefinitely.
    This wrapper re-arms the socket timeout from a per-request wall-clock
    deadline before each underlying read and raises ``TimeoutError`` the moment
    the deadline has passed — the handler turns that into a 408.
    """

    def __init__(self, raw, handler) -> None:
        self._raw = raw
        self._handler = handler

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        remaining = self._handler._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request deadline exceeded")
        self._handler.connection.settimeout(max(0.1, remaining))
        read = self._raw.readinto(buffer)
        if read:
            self._handler._read_any = True
        return read

    def close(self) -> None:
        # The raw file belongs to the handler and is closed once per connection;
        # this wrapper is created once too (see GuardedHTTPRequestHandler.setup).
        try:
            self._raw.close()
        finally:
            super().close()


class GuardedHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
    """``BaseHTTPRequestHandler`` with a hard per-request wall-clock deadline.

    The request line, headers and body all share one budget
    (:data:`REQUEST_DEADLINE`); a request that cannot be read inside it gets a
    408 with a fixed body and the connection is closed. This mirrors the
    standard ``handle_one_request`` (CPython's version swallows the timeout and
    answers nothing) without changing any other behaviour.
    """

    protocol_version = "HTTP/1.1"
    # Also bounds an idle keep-alive connection; the reader re-arms it per read.
    timeout = REQUEST_DEADLINE
    # The raw file must be unbuffered: wrapping an already-buffered reader in
    # another BufferedReader makes each fill wait for a *full* buffer, which is
    # exactly the hang this class exists to prevent. stdlib's reader is replaced
    # in setup() with this raw file plus our own buffer.
    rbufsize = 0

    def setup(self) -> None:
        super().setup()
        self._deadline = time.monotonic() + REQUEST_DEADLINE
        self._read_any = False
        self.rfile = io.BufferedReader(_DeadlineReader(self.rfile, self), 1 << 13)

    def _refuse(self, code: int, body: bytes) -> None:
        """A fixed-body error reply; never raises back into socketserver."""
        self.close_connection = True
        try:
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            security_headers(self)
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(body)
        except OSError:
            pass

    def handle_one_request(self) -> None:
        self._deadline = time.monotonic() + REQUEST_DEADLINE
        self._read_any = False
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if len(self.raw_requestline) > 65536:
                self.requestline = ""
                self.request_version = ""
                self.command = ""
                self.send_error(http.HTTPStatus.REQUEST_URI_TOO_LONG)
                return
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return  # an error response has already been sent
            # Headers are in; the body is read with the same deadline (the
            # reader re-arms), so give the response its own send budget.
            self.connection.settimeout(REQUEST_DEADLINE)
            mname = "do_" + self.command
            if not hasattr(self, mname):
                self.send_error(
                    http.HTTPStatus.NOT_IMPLEMENTED, f"Unsupported method ({self.command!r})"
                )
                return
            getattr(self, mname)()
            self.wfile.flush()
        except TimeoutError:
            if self._read_any:
                # A request was in flight and ran out of time: say so.
                self._refuse(408, b"request deadline exceeded\n")
            else:
                # An idle keep-alive connection timed out before sending
                # anything: close it quietly, there is no request to answer.
                self.close_connection = True


class ThreadBoundedHTTPServer(http.server.ThreadingHTTPServer):
    """A threading HTTP server that refuses work beyond ``max_handlers``.

    ``ThreadingHTTPServer`` spawns a thread per connection with no ceiling, so
    a request flood becomes a thread flood. The slot is taken *before* the
    thread exists and released when it ends; past the cap the client gets a
    fixed 503 on the accepted socket and no thread is created at all.
    """

    daemon_threads = True
    request_queue_size = 128
    max_handlers = MAX_CONCURRENT_REQUESTS
    busy_body = BUSY_BODY

    def server_activate(self) -> None:
        self._slots = threading.BoundedSemaphore(self.max_handlers)
        super().server_activate()

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: text/plain; charset=utf-8\r\n"
                    + f"Content-Length: {len(self.busy_body)}\r\n".encode()
                    + b"Connection: close\r\n\r\n"
                    + self.busy_body
                )
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def security_headers(handler, *, html: bool = False, cache: bool = False) -> None:
    """Headers that make a local server a boring target.

    `html=True` also locks the page down with a CSP that only allows its own
    inline assets (the UI is a single file, deliberately).
    """
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("X-Frame-Options", "DENY")
    if html:
        handler.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'",
        )
    if not cache:
        handler.send_header("Cache-Control", "no-store")


# --- outbound fetches ---------------------------------------------------------

MAX_REDIRECTS = 5


class FetchError(OSError):
    """A fetch failed, or a URL was refused by the outbound policy."""

    def __init__(self, message: str, *, status: int | None = None, url: str = ""):
        super().__init__(message)
        self.status = status
        self.url = url


def _addresses(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as e:
        raise FetchError(f"cannot resolve {host}: {e}") from e
    out: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in out:
            out.append(addr)
    if not out:
        raise FetchError(f"cannot resolve {host}")
    return out


_NAT64 = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
)
_IPV4_COMPAT = ipaddress.ip_network("::/96")


def _embedded_v4(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    """IPv4 addresses an IPv6 address can be made to carry.

    ``is_global`` does not look inside NAT64, 6to4, Teredo or IPv4-compatible
    forms on every CPython release, so ``64:ff9b::7f00:1`` was "public" even
    though a NAT64 gateway dials 127.0.0.1. Each form is unwrapped and checked
    as IPv4 rather than trusted to a version's heuristics.
    """
    found: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped:
        found.append(ip.ipv4_mapped)
    if ip.sixtofour:
        found.append(ip.sixtofour)
    if ip.teredo:
        found.extend(ip.teredo)
    if any(ip in net for net in _NAT64) or ip in _IPV4_COMPAT:
        found.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return found


def _is_public(address: str) -> bool:
    """False for anything a client should never be made to fetch on request.

    ``is_global`` already excludes loopback, RFC 1918, link-local, multicast,
    reserved and unspecified space; the explicit checks are there so the reason
    shows up in code review. An IPv6 tunnel or translation form is recursed
    into, because the IPv4 address inside is what the network will dial.
    """
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        for embedded in _embedded_v4(ip):
            if not _is_public(str(embedded)):
                return False
    return ip.is_global


def url_is_private(url: str) -> bool:
    """True when ``url`` resolves to a loopback/private/link-local address.

    Used to keep manifest- and index-supplied URLs from turning a client into a
    probe of the local network (``169.254.169.254``, ``10.0.0.0/8``,
    ``127.0.0.1``). "Resolvable but not global" counts as private: CGNAT,
    benchmark and documentation ranges are not places to send a model download.
    A URL that cannot be resolved is *not* reported as private here — the fetch
    itself fails, which is the honest outcome.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port or DEFAULT_PORTS.get(parts.scheme, 80)
    except ValueError:
        return True
    if not host:
        return True
    try:
        addresses = _addresses(host, port)
    except FetchError:
        return False
    return not any(_is_public(a) for a in addresses)


def chosen_private(url: str) -> bool:
    """True only when the URL itself names a private place.

    This is the implicit opt-in for :func:`fetch`, and it deliberately does not
    consult DNS: a hostname that merely *resolves* private is the name owner's
    choice, not the caller's. Otherwise a catalog URL could hand out an
    internal-network GET proxy just by controlling an A record.

    ``127.0.0.1``, ``[::1]``, ``10.0.0.5`` and ``localhost`` are the user
    typing an address; ``http://seedbox:8080/`` is a name and needs an explicit
    opt-in. An address written as a name is still a name.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    if not host:
        return False
    host = host.strip("[]").lower()
    if host == "localhost":
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False  # a name is not an opt-in
    return not _is_public(host)


def webseed_refusal(urls: list[str], *, allow_private: bool) -> str | None:
    """Why these webseeds must not be handed to libtorrent, or ``None``.

    ``fetch`` is not the only outbound client. libtorrent fetches webseeds
    itself, and its ``ssrf_mitigation`` setting does not refuse an address
    literal — a manifest listing ``http://127.0.0.1:11434/`` was downloaded
    from loopback with the mitigation on. So the URLs are resolved here, with
    the same policy, before the torrent is added.
    """
    if allow_private:
        return None
    for url in urls:
        try:
            parts = urlsplit(url)
            host = parts.hostname
            port = parts.port
        except ValueError:
            return f"webseed {url!r} is not a usable URL"
        scheme = (parts.scheme or "").lower()
        if scheme not in DEFAULT_PORTS:
            return f"webseed {url!r} is not http or https"
        if not host:
            return f"webseed {url!r} has no host"
        try:
            addresses = _addresses(host, port or DEFAULT_PORTS[scheme])
        except FetchError:
            continue  # unresolvable here; libtorrent will fail the same way
        for address in addresses:
            if not _is_public(address):
                return (
                    f"webseed {url} resolves to {address}, which is not a public "
                    "address. libtorrent fetches webseeds from this machine, so a "
                    "manifest could point it at your LAN or your loopback services. "
                    "Pass --allow-private-webseeds if this is a mirror you run."
                )
    return None


def bind_socket_to_device(sock: socket.socket, device: str) -> None:
    """Bind an outbound socket to a network device, or raise ``OSError``.

    Linux needs ``CAP_NET_RAW`` for ``SO_BINDTODEVICE``; macOS uses
    ``IP_BOUND_IF`` with the interface index and works unprivileged. Both are
    numeric options the stdlib can set, so no dependency is needed — and no
    privileged helper, which is the property that keeps this codebase
    auditable.
    """
    if sys.platform.startswith("linux"):
        # SO_BINDTODEVICE is 25 on Linux, SOL_SOCKET level.
        sock.setsockopt(socket.SOL_SOCKET, 25, device.encode() + b"\0")
        return
    if sys.platform == "darwin":
        # IP_BOUND_IF is 25 at IPPROTO_IP level and takes the interface index.
        index = socket.if_nametoindex(device)
        sock.setsockopt(socket.IPPROTO_IP, 25, struct.pack("I", index))
        return
    raise OSError(f"binding a socket to a device is not implemented on {sys.platform}")


def interface_ipv4(device: str) -> str:
    """The IPv4 address ``device`` would source traffic from.

    A UDP socket is bound to the device and connected to a documentation
    address: no packet is sent, but the kernel fills in the source address it
    would use, which is the address an egress check has to compare against.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        bind_socket_to_device(sock, device)
        sock.connect(("192.0.2.1", 9))  # TEST-NET-1, RFC 5737
        return sock.getsockname()[0]
    finally:
        sock.close()


def _dial(
    ip: str,
    port: int,
    timeout: float,
    source_address: tuple[str, int] | None = None,
    device: str | None = None,
) -> socket.socket:
    """One TCP connection to a validated address, optionally pinned to a device."""
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        if source_address is not None:
            sock.bind(source_address)
        if device is not None:
            bind_socket_to_device(sock, device)
        sock.connect((ip, port))
    except BaseException:
        sock.close()
        raise
    return sock


def _pinned_connection(
    scheme: str,
    ip: str,
    host: str,
    port: int,
    timeout: float,
    source_address: tuple[str, int] | None = None,
    device: str | None = None,
):
    """An ``http.client`` connection that dials ``ip`` but speaks for ``host``.

    This is the part that makes the SSRF check real: the address that was
    validated is the address that is connected to. Resolving, checking, then
    letting the HTTP client resolve again leaves a DNS-rebinding window.
    """
    if scheme == "https":
        import ssl

        context = ssl.create_default_context()

        class PinnedHTTPS(http.client.HTTPSConnection):
            _ip = ip

            def connect(self):  # pragma: no cover - network
                sock = _dial(self._ip, self.port, self.timeout, source_address, device)
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)

        return PinnedHTTPS(host, port, timeout=timeout, context=context)

    class PinnedHTTP(http.client.HTTPConnection):
        _ip = ip

        def connect(self):  # pragma: no cover - network
            self.sock = _dial(self._ip, self.port, self.timeout, source_address, device)

    return PinnedHTTP(host, port, timeout=timeout)


def _host_header(host: str, port: int, scheme: str) -> str:
    default = DEFAULT_PORTS[scheme]
    shown = f"[{host}]" if ":" in host else host
    return shown if port == default else f"{shown}:{port}"


def fetch(
    url: str,
    *,
    timeout: float = 15.0,
    max_bytes: int = MAX_MANIFEST_BYTES,
    headers: dict[str, str] | None = None,
    allow_private: bool | None = None,
    source_address: tuple[str, int] | None = None,
    device: str | None = None,
) -> Response:
    """GET ``url`` with a size cap, a redirect cap and an SSRF policy.

    ``allow_private=None`` opts in only when the URL *names* a private address
    (:func:`chosen_private`) — the user typed ``127.0.0.1``, not a name that
    happens to resolve there. Pass ``False`` for URLs that came from a manifest
    or an index, which are never trusted.

    Redirects are pinned to the origin host: a private origin may redirect
    within itself (a catalog that sends `/catalog` to `/catalog/` is normal),
    but not to a different private host, because that is the metadata-service
    pivot. A public origin may redirect anywhere public, never into private
    space.

    The validated address is the address dialled (see
    :func:`_pinned_connection`), so a DNS answer that changes between the check
    and the connection cannot redirect the request.
    """
    if allow_private is None:
        allow_private = chosen_private(url)
    origin_host = (urlsplit(url).hostname or "").lower()
    # One wall-clock budget for every hop and every body read. `timeout` alone
    # is per socket operation, so a server that sends a byte every 14 seconds
    # could hold the calling thread (a web request thread, a CLI) forever.
    deadline = time.monotonic() + timeout

    current = url
    for _hop in range(MAX_REDIRECTS + 1):
        left = deadline - time.monotonic()
        if left <= 0:
            raise FetchError(f"fetch timed out after {timeout:g}s: {current}", url=current)
        parts = urlsplit(current)
        if parts.scheme not in ("http", "https"):
            raise FetchError(f"only http(s) URLs are fetched, got {current!r}", url=current)
        host = parts.hostname
        if not host:
            raise FetchError(f"no host in URL: {current!r}", url=current)
        port = parts.port or DEFAULT_PORTS[parts.scheme]
        addresses = _addresses(host, port)
        public = [a for a in addresses if _is_public(a)]
        if not public:
            if not allow_private:
                raise FetchError(f"refusing to fetch a private address: {host}", url=current)
            public = addresses  # explicit opt-in, or the caller typed the URL
        ip = public[0]

        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        send = {"Accept-Encoding": "identity", "Connection": "close"}
        send.update(headers or {})
        send["Host"] = _host_header(host, port, parts.scheme)

        conn = _pinned_connection(
            parts.scheme, ip, host, port, max(0.1, left), source_address, device
        )
        body = b""
        try:
            conn.request("GET", path, headers=send)
            resp = conn.getresponse()
            body = _read_body(resp, conn, deadline, max_bytes, current)
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            status = resp.status
        except FetchError:
            raise
        except OSError as e:
            raise FetchError(f"fetch failed: {current}: {e}", url=current) from e
        finally:
            conn.close()

        if status in (301, 302, 303, 307, 308):
            location = resp_headers.get("location")
            if not location:
                raise FetchError(
                    f"redirect without Location: {current}", status=status, url=current
                )
            target = urljoin(current, location)
            tparts = urlsplit(target)
            if tparts.scheme not in ("http", "https"):
                raise FetchError(f"refusing redirect to {target!r}", url=current)
            target_host = (tparts.hostname or "").lower()
            if target_host != origin_host and url_is_private(target):
                raise FetchError(f"redirected to a private address: {tparts.hostname}", url=current)
            if not allow_private and url_is_private(target):
                raise FetchError(
                    f"refusing redirect into private space: {tparts.hostname}", url=current
                )
            current = target
            continue

        if len(body) > max_bytes:
            raise FetchError(
                f"response larger than {max_bytes} bytes: {current}", status=status, url=current
            )
        if status >= 400:
            raise FetchError(f"HTTP {status} for {current}", status=status, url=current)
        return Response(status=status, body=body, headers=resp_headers, url=current)

    raise FetchError(f"too many redirects (>{MAX_REDIRECTS})", url=url)


def _read_body(resp, conn, deadline: float, max_bytes: int, url: str) -> bytes:
    """Read at most ``max_bytes + 1``, but not past ``deadline``.

    Each recv gets only the time left, and the loop re-checks it, so the total
    is bounded rather than the per-operation timeout.
    """
    read1 = getattr(resp, "read1", None)
    if read1 is None:  # a wrapper without read1: one bounded read
        return resp.read(max_bytes + 1)
    chunks: list[bytes] = []
    total = 0
    while total <= max_bytes:
        left = deadline - time.monotonic()
        if left <= 0:
            raise FetchError(f"fetch timed out: {url}", url=url)
        try:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                sock.settimeout(max(0.1, left))
        except OSError:
            pass
        chunk = read1(min(1 << 16, max_bytes + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def fetch_text(url: str, **kw) -> str:
    return fetch(url, **kw).body.decode("utf-8", "replace")
