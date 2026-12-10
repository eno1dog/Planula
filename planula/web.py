"""`planula web` — the friendly front door.

One process, three jobs:
  1. a browser UI (catalog browser, live downloads, publish form),
  2. an embedded transfer daemon (same engine as `planula daemon`),
  3. the catalog itself, served at /catalog/ — so anyone can run
     `planula get org/model --catalog http://you:8080/catalog/` and share
     models peer-to-peer without any central hub.

Trust model unchanged: the web layer is discovery + convenience; the
signed manifests remain the trust root (every download is verified
against its manifest before it counts as done).

POST endpoints can require a token (--token); GETs (catalog browse,
status) stay open so visitors can see what's on the reef.
"""

from __future__ import annotations

import hmac
import http.server
import json
import threading
import time
import traceback
import urllib.parse
from pathlib import Path
from typing import Any

import libtorrent as lt

from . import __version__, checks, ollama_runner, publish
from . import catalog as cat
from . import daemon as dm
from . import endorse as en
from . import manifest as mf

HTML_FILE = Path(__file__).parent / "webui.html"

CATALOG_MOUNT = "/catalog/"


class WebError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class WebUI:
    def __init__(
        self,
        catalog_dir: Path,
        *,
        download_root: Path,
        allow_private_webseeds: bool = False,
        token: str | None = None,
        listen: str = "0.0.0.0:0",
    ):
        self.catalog_dir = Path(catalog_dir).expanduser()
        if not (self.catalog_dir / cat.INDEX_NAME).is_file():
            raise FileNotFoundError(
                f"no catalog at {self.catalog_dir} — run `planula catalog init {self.catalog_dir}`"
            )
        self.download_root = Path(download_root).expanduser()
        self.download_root.mkdir(parents=True, exist_ok=True)
        self.token = token
        self.daemon = dm.Daemon(listen=listen, allow_private_webseeds=allow_private_webseeds)
        self.downloads: dict[str, dict[str, Any]] = {}  # tid -> record
        self.jobs: dict[str, dict[str, Any]] = {}  # publish jobs
        self._job_seq = 0
        self._jobs_lock = threading.Lock()
        self.stopping = threading.Event()
        # caches
        self._catalog_cache: tuple[float, list] = (0.0, [])
        self._ws_health: dict[str, tuple[float, bool, str]] = {}

    # -- helpers ------------------------------------------------------------------

    def _model_records(self) -> dict[str, dict]:
        """tid -> our record, daemon status merged by the caller."""
        return {
            tid: {
                "modelId": r["modelId"],
                "dest": r["dest"],
                "verified": r["verified"],
                "verifyError": r["verifyError"],
                "checks": r.get("checks"),
                "runnerNote": r.get("runnerNote"),
            }
            for tid, r in self.downloads.items()
        }

    def _catalog_listing(self) -> list[dict]:
        """Index entries enriched from their manifests; cached 5s."""
        now = time.monotonic()
        if now - self._catalog_cache[0] < 5:
            return self._catalog_cache[1]
        from . import endorse as en

        index = cat.load_index(str(self.catalog_dir))
        revoked = cat.load_revoked(str(self.catalog_dir))
        out = []
        for entry in index.get("models", []):
            item = dict(entry)
            try:
                mpath = cat._resolve_path(str(self.catalog_dir), entry.get("manifestPath") or "")
                m = json.loads(Path(mpath).read_text())
                item["description"] = m.get("description")
                item["baseModel"] = (m.get("attribution") or {}).get("baseModel")
                item["fileCount"] = len(m.get("files", []))
                item["formats"] = sorted({f.get("format") for f in m.get("files", [])})
            except Exception:  # noqa: BLE001 — listing must survive bad entries
                item["fileCount"] = None
            # pack-time verification report (deep checks on the real bytes)
            vpath = entry.get("verificationPath")
            if vpath and (self.catalog_dir / vpath).is_file():
                try:
                    v = json.loads((self.catalog_dir / vpath).read_text())
                    item["checks"] = v.get("summary")
                    failed = [c for c in v.get("checks", []) if c.get("status") == "fail"]
                    item["checksOk"] = not failed
                except ValueError:
                    pass
            # community endorsements (revocation-aware, revision-bound)
            try:
                count, _valid, _p = en.count_endorsements(m, str(self.catalog_dir), revoked=revoked)
                item["endorsements"] = count
            except Exception:  # noqa: BLE001
                item["endorsements"] = 0
            # webseed health, cached 60s per URL (with size cross-check)
            health = []
            for ws in entry.get("webseeds") or []:
                ts, ok, note = self._ws_health.get(ws, (0.0, False, ""))
                if now - ts > 60:
                    try:
                        first = sorted(m["files"], key=lambda f: f["path"])[0]
                        status, note = checks.probe_webseed(ws, first["path"], first["size"])
                        ok = status == "pass"
                    except Exception as e:  # noqa: BLE001
                        ok, note = False, str(e)
                    self._ws_health[ws] = (now, ok, note)
                health.append({"url": ws, "ok": ok, "note": note})
            item["webseedHealth"] = health
            out.append(item)
        self._catalog_cache = (now, out)
        return out

    def _start_get(self, body: dict) -> dict:
        model_id = body.get("modelId")
        source = body.get("source")
        runner = body.get("runner") or "none"
        if runner not in ("none", "hf", "ollama"):
            raise WebError(f"unknown runner {runner!r}")
        m = None
        if model_id:
            try:
                m, entry, revoked = cat.resolve_manifest(str(self.catalog_dir), model_id)
                cat.check_not_revoked(m, revoked)
                torrent_file = cat.resolve_torrent_file(str(self.catalog_dir), entry)
            except cat.CatalogError as e:
                raise WebError(str(e), status=404) from e
            if not torrent_file:
                raise WebError("catalog entry has no .torrent file")
            cat.verify_torrent_matches(torrent_file, m)
            source = torrent_file
            dest = self.download_root / model_id.replace("/", "__")
        elif source:
            source = str(Path(source).expanduser())
            if not Path(source).exists() and not source.startswith("magnet:"):
                raise WebError(f"no such source: {source}")
            dest = self.download_root / Path(source).stem
        else:
            raise WebError("body needs modelId or source")

        # dedupe: re-get returns the existing transfer
        tid = self._tid_for_source(source)
        if tid is not None:
            return {
                "id": tid,
                "dest": str(self.downloads.get(tid, {}).get("dest", "")),
                "alreadyActive": True,
            }
        res = self.daemon.add(source, str(dest), seed=True)
        tid = res["id"]
        self.downloads[tid] = {
            "modelId": model_id,
            "manifest": m,
            "dest": str(dest),
            "verified": None,
            "verifyError": None,
            "runner": runner,
            "runnerNote": None,
        }
        return {"id": tid, "dest": str(dest), "alreadyActive": False}

    def _tid_for_source(self, source: str) -> str | None:
        try:
            if source.startswith("magnet:"):
                atp = lt.parse_magnet_uri(source)
                ih = atp.info_hashes
                want = str(ih.v1) if getattr(ih, "has_v1", lambda: False)() else str(ih.v2)
            else:
                ti = lt.torrent_info(source)
                ih = ti.info_hashes()
                want = str(ih.v1) if ih.has_v1() else str(ih.v2)
        except Exception:  # noqa: BLE001
            return None
        return want if want in self.downloads else None

    def _verify_thread(self, tid: str, rec: dict) -> None:
        """Verify a settled download against its signed manifest (trust root),
        run the deep checks on the real bytes, then optionally run the
        requested landing zone."""
        try:
            res = mf.verify_manifest(rec["manifest"], accept_new_key=True)  # TOFU
            bad = mf.verify_directory(Path(rec["dest"]), rec["manifest"])
            if bad:
                rec["verified"] = False
                rec["verifyError"] = "; ".join(bad[:3])
                return
            # deep checks: formats, payload safety, sizes on the real bytes
            report = checks.run_checks(
                rec["manifest"],
                content_dir=Path(rec["dest"]),
                check_webseeds=False,
                tofu=False,
            )
            rec["checks"] = report.summary
            failed = [c for c in report.checks if c.status == checks.FAIL]
            if failed:
                rec["verified"] = False
                rec["verifyError"] = "; ".join(f"[{c.id}] {c.detail}" for c in failed[:3])
                return
            rec["verified"] = True
            rec["signer"] = res.get("publisher")
        except Exception as e:  # noqa: BLE001
            rec["verified"] = False
            rec["verifyError"] = str(e)
            return
        runner = rec.get("runner") or "none"
        if runner == "ollama":
            try:
                created = ollama_runner.install_to_ollama(rec["manifest"], Path(rec["dest"]))
                rec["runnerNote"] = (
                    f"ollama: {', '.join(c['name'] for c in created)}"
                    if created
                    else "ollama: no GGUF in pack"
                )
            except ollama_runner.OllamaNotInstalled:
                rec["runnerNote"] = "ollama not installed — skipped"
            except Exception as e:  # noqa: BLE001
                rec["runnerNote"] = f"ollama import failed: {e}"
        elif runner == "hf":
            try:
                from . import hf_cache

                m = rec["manifest"]
                snapshot = hf_cache.install_to_hf_cache(
                    m["modelId"], m, Path(rec["dest"]), _torrent_name_for(rec)
                )
                rec["runnerNote"] = f"HF cache: {snapshot}"
            except Exception as e:  # noqa: BLE001
                rec["runnerNote"] = f"HF cache install failed: {e}"

    # -- publish jobs ---------------------------------------------------------------

    def _publish_thread(self, job: dict) -> None:
        try:

            def prog(i: int) -> None:
                job["pieces"] = i
                job["phase"] = "hashing"

            result = publish.pack_model(
                Path(job["content"]),
                name=job["name"],
                license_spdx=job["license"],
                webseeds=job.get("webseeds") or None,
                base_model=job.get("baseModel") or None,
                description=job.get("description") or "",
                auto_keygen=True,
            )
            job["phase"] = "indexing"
            entry = cat.add(self.catalog_dir, result.out_dir)
            job["state"] = "done"
            job["result"] = {
                "modelId": entry["modelId"],
                "revision": entry["revision"],
                "outDir": str(result.out_dir),
                "torrentPath": str(result.torrent_path),
                "magnet": result.creation.magnet,
                "elapsed": round(result.elapsed, 1),
                "checks": (result.report.as_dict()["summary"] if result.report else None),
            }
        except publish.PublishError as e:
            job["state"] = "error"
            job["error"] = str(e)
        except Exception as e:  # noqa: BLE001
            job["state"] = "error"
            job["error"] = f"{e}\n{traceback.format_exc(limit=3)}"

    def _start_publish(self, body: dict) -> dict:
        content = body.get("content")
        name = body.get("name")
        license_spdx = body.get("license")
        if not content or not Path(content).expanduser().exists():
            raise WebError(f"content path does not exist: {content!r}")
        if not name or "/" not in name:
            raise WebError("name must look like org/model")
        if license_spdx not in mf.SPDX_ALLOWLIST:
            raise WebError(
                f"license {license_spdx!r} is not open-source allowlisted "
                f"(the license gate is protocol-level)"
            )
        webseeds = [w.strip() for w in (body.get("webseeds") or "").split(",") if w.strip()]
        if not webseeds:
            raise WebError(
                "at least one webseed URL is required — the webseed is the "
                "availability floor for peers with no swarm (any range-capable "
                "static host works: R2/S3/nginx, or `planula webseed DIR`)"
            )
        with self._jobs_lock:
            self._job_seq += 1
            jid = f"job-{self._job_seq}"
            job = {
                "id": jid,
                "state": "running",
                "phase": "hashing",
                "content": content,
                "name": name,
                "license": license_spdx,
                "webseeds": webseeds,
                "baseModel": body.get("baseModel"),
                "description": body.get("description"),
                "pieces": 0,
            }
            self.jobs[jid] = job
        threading.Thread(target=self._publish_thread, args=(job,), daemon=True).start()
        return {"id": jid}

    # -- pump ------------------------------------------------------------------------

    def pump(self) -> None:
        """Background loop: daemon alert pump + post-settle verification."""
        while not self.stopping.is_set():
            self.daemon.pump_once()
            for tid, rec in self.downloads.items():
                if rec["verified"] is not None:
                    continue
                st = None
                for t in self.daemon.status()["torrents"]:
                    if t["id"] == tid:
                        st = t
                        break
                if st and st["settled"] and rec.get("manifest") and not rec.get("_vt"):
                    rec["_vt"] = True  # verify once
                    threading.Thread(
                        target=self._verify_thread, args=(tid, rec), daemon=True
                    ).start()

    # -- HTTP -------------------------------------------------------------------------

    def make_handler(self):
        webui = self

        class Handler(_BaseHandler):
            def do_GET(self):  # noqa: N802
                try:
                    self._route_get()
                except WebError as e:
                    self._json(e.status, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": str(e)})

            def do_POST(self):  # noqa: N802
                try:
                    if webui.token and not self._token_ok(webui.token):
                        self._json(
                            401, {"error": "missing or invalid token (X-Planula-Token header)"}
                        )
                        return
                    self._route_post()
                except WebError as e:
                    self._json(e.status, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": str(e)})

            def _route_get(self):
                path = urllib.parse.urlparse(self.path).path
                if path == "/" or path == "/index.html":
                    body = HTML_FILE.read_bytes()
                    self._raw(200, body, "text/html; charset=utf-8")
                elif path == "/api/catalog":
                    self._json(200, {"ok": True, "models": webui._catalog_listing()})
                elif path.startswith("/api/catalog/"):
                    mid = urllib.parse.unquote(path[len("/api/catalog/") :])
                    try:
                        m, entry, revoked = cat.resolve_manifest(str(webui.catalog_dir), mid)
                        cat.check_not_revoked(m, revoked)
                    except cat.CatalogError as e:
                        raise WebError(str(e), status=404) from e
                    # pack-time verification report + community endorsements
                    vreport = None
                    vpath = entry.get("verificationPath")
                    if vpath and (webui.catalog_dir / vpath).is_file():
                        try:
                            vreport = json.loads((webui.catalog_dir / vpath).read_text())
                        except ValueError:
                            pass
                    try:
                        ecount, evalid, _eproblems = en.count_endorsements(
                            m, str(webui.catalog_dir)
                        )
                    except Exception:  # noqa: BLE001
                        ecount, evalid, _eproblems = 0, [], []
                    self._json(
                        200,
                        {
                            "ok": True,
                            "entry": entry,
                            "manifest": _public_manifest(m),
                            "verification": vreport,
                            "endorsements": ecount,
                            "endorsers": [
                                {
                                    "org": e.get("org"),
                                    "keyId": e.get("keyId"),
                                    "note": e.get("note", ""),
                                    "signedAt": e.get("signedAt"),
                                }
                                for e in evalid
                            ],
                        },
                    )
                elif path == "/api/status":
                    st = webui.daemon.status()
                    recs = webui._model_records()
                    for t in st["torrents"]:
                        t.update(recs.get(t["id"], {}))
                    st["downloads"] = list(recs.values())
                    st["jobs"] = _snapshot_jobs(webui)
                    self._json(200, st)
                elif path == "/api/version":
                    self._json(200, {"ok": True, "version": __version__})
                elif path.startswith(CATALOG_MOUNT):
                    self._serve_catalog_file(path)
                else:
                    self._json(404, {"error": "not found"})

            def _route_post(self):
                path = urllib.parse.urlparse(self.path).path
                body = self._body()
                if path == "/api/get":
                    self._json(200, {"ok": True, **webui._start_get(body)})
                elif path == "/api/publish":
                    self._json(200, {"ok": True, **webui._start_publish(body)})
                elif path == "/api/endorse":
                    mid = body.get("modelId")
                    if not mid:
                        raise WebError("body needs modelId")
                    # deep checks against our own verified download if present
                    content = webui.download_root / mid.replace("/", "__")
                    content = content if content.is_dir() else None
                    try:
                        endorsement, report = en.endorse(
                            mid,
                            str(webui.catalog_dir),
                            content_dir=content,
                            org=body.get("org") or "community",
                            note=body.get("note") or "",
                            check_webseeds=False,
                        )
                    except en.EndorsementError as e:
                        raise WebError(str(e)) from e
                    except cat.CatalogError as e:
                        raise WebError(str(e), status=404) from e
                    webui._catalog_cache = (0.0, [])
                    self._json(
                        200,
                        {
                            "ok": True,
                            "endorsement": {
                                "modelId": endorsement["modelId"],
                                "keyId": endorsement["keyId"],
                                "checks": report.summary,
                            },
                        },
                    )
                elif path == "/api/verify":
                    tid = body.get("id")
                    rec = webui.downloads.get(tid)
                    if not rec or not rec.get("manifest"):
                        raise WebError(f"unknown download id: {tid!r}")
                    rec["verified"] = None
                    rec["_vt"] = True
                    threading.Thread(
                        target=webui._verify_thread, args=(tid, rec), daemon=True
                    ).start()
                    self._json(200, {"ok": True})
                else:
                    self._json(404, {"error": "not found"})

            def _serve_catalog_file(self, path: str):
                rel = urllib.parse.unquote(path[len(CATALOG_MOUNT) :])
                root = webui.catalog_dir.resolve()
                target = (root / rel).resolve()
                if not str(target).startswith(str(root)) or not target.is_file():
                    self._json(404, {"error": "not found"})
                    return
                ctype = {
                    ".json": "application/json",
                    ".torrent": "application/x-bittorrent",
                }.get(target.suffix, "application/octet-stream")
                self._raw(200, target.read_bytes(), ctype)

        return Handler

    def run(self, host: str = "127.0.0.1", port: int = 8080) -> None:
        import http.server

        server = http.server.ThreadingHTTPServer((host, port), self.make_handler())
        bound = server.server_address[1]
        self.http_port = bound
        pump_thread = threading.Thread(target=self.pump, daemon=True)
        pump_thread.start()
        print(f"planula web {__version__} on http://{host}:{bound}", flush=True)
        print(
            f"  catalog:     http://{host}:{bound}/catalog/ "
            f"(remote: planula get org/model --catalog http://{host}:{bound}/catalog/)",
            flush=True,
        )
        print("  ctrl-c to stop", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self.stopping.set()
            self.daemon.request_shutdown()
            server.server_close()


def _snapshot_jobs(webui: WebUI) -> list[dict]:
    out = []
    with webui._jobs_lock:
        for j in webui.jobs.values():
            out.append(
                {k: v for k, v in j.items() if k != "result"}
                | ({"result": j["result"]} if "result" in j else {})
            )
    return out


def _torrent_name_for(rec: dict) -> str:
    return (rec.get("modelId") or "download").split("/")[-1]


def _public_manifest(m: dict) -> dict:
    """Manifest fields safe/useful for the browser."""
    keep = (
        "modelId",
        "revision",
        "description",
        "license",
        "magnet",
        "webseeds",
        "files",
        "created",
        "attribution",
        "publisher",
    )
    out = {k: m[k] for k in keep if k in m}
    if "publisher" in out:
        p = dict(out["publisher"])
        p.pop("publicKey", None)  # key stays in the manifest file; trim the view
        out["publisher"] = p
    return out


class _BaseHandler(http.server.BaseHTTPRequestHandler):
    """Minimal mixin so the handler body above stays terse."""

    protocol_version = "HTTP/1.1"

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _raw(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _token_ok(self, expected: str) -> bool:
        got = (
            self.headers.get("X-Planula-Token")
            or self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        )
        return bool(got) and hmac.compare_digest(got, expected)

    def log_message(self, *a):
        pass
