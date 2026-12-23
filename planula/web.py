"""`planula web` — the friendly front door.

One process, three jobs:
  1. a browser UI (catalog browser, live downloads, publish form),
  2. an embedded transfer daemon (same engine as `planula daemon`),
  3. the catalog itself, served at /catalog/ — so anyone can run
     `planula get org/model --catalog http://you:7339/catalog/` and share
     models peer-to-peer without any central hub.

Trust model unchanged: the web layer is discovery + convenience; the
signed manifests remain the trust root (every download is verified
against its manifest before it counts as done).

POST endpoints require a token which is generated per node into
`$PLANULA_HOME/web.token` (mode 0600) and pasted into the UI (or sent as
`X-Planula-Token`); `--token`/`PLANULA_TOKEN` overrides it and `--no-token`
turns it off for loopback development only. GETs (catalog browse, status) stay
open so visitors can see what's on the reef; the status payload is redacted for
requests that do not present the token. The bind address deliberately has no
say in this: a node proxied on 127.0.0.1 is still public.
"""

from __future__ import annotations

import errno
import hmac
import json
import os
import signal
import sys
import threading
import time
import traceback
import urllib.parse
from pathlib import Path
from typing import Any

import libtorrent as lt

from . import (
    __version__,
    checks,
    engine,
    fsutil,
    keys,
    netguard,
    ollama_runner,
    publish,
    tokens,
)
from . import catalog as cat
from . import daemon as dm
from . import endorse as en
from . import manifest as mf

HTML_FILE = Path(__file__).parent / "webui.html"

CATALOG_MOUNT = "/catalog/"

# What `planula web` publishes under /catalog/. The mount exists so another
# node can `get --catalog http://you:7339/catalog/`, and a catalog is normally a
# git checkout — serving it wholesale published `.git/config` (often a remote
# URL with a token), editor backups and the operator's own notes. A path is
# public only if it is one of the two root files or lives under one of these
# prefixes, and no segment may start with a dot.
CATALOG_PUBLIC_FILES = frozenset(("index.json", "revoked.json"))
CATALOG_PUBLIC_DIRS = ("manifests/", "torrents/", "verifications/", "endorsements/")


def _catalog_path_is_public(rel: str) -> bool:
    if rel in CATALOG_PUBLIC_FILES:
        return True
    if not rel.startswith(CATALOG_PUBLIC_DIRS):
        return False
    return all(seg and not seg.startswith(".") for seg in rel.split("/"))


# Fields an unauthenticated GET /api/status must not disclose. They are blanked
# (keys kept, so the shape the UI expects survives) rather than dropped.
REDACTED_STATUS_FIELDS = frozenset(
    {
        "savePath",  # absolute path, i.e. the operator's home directory
        "dest",
        "content",  # what a publish job is reading
        "path",
        "error",
        "verifyError",
        "runnerNote",  # embeds cache paths
        "outDir",
        "torrentPath",
        "traceback",
    }
)


# 8080 was the first default and it is also qBittorrent's Web UI, Tomcat's,
# Jenkins' and most dev servers'. 7337/7338 were already the daemon and the
# webseed, so the node takes 7339 and the three sit together.
DEFAULT_PORT = 7339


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
        no_token: bool = False,
        listen: str = "0.0.0.0:0",
        dht: bool = True,
        upnp: bool = True,
        interface: str | None = None,
    ):
        self.catalog_dir = Path(catalog_dir).expanduser()
        if not (self.catalog_dir / cat.INDEX_NAME).is_file():
            raise FileNotFoundError(
                f"no catalog at {self.catalog_dir} — run `planula init` "
                "to create one (or `planula init DIR` for another location)"
            )
        if token and no_token:
            raise ValueError("--token and --no-token contradict each other")
        self.download_root = Path(download_root).expanduser()
        self.download_root.mkdir(parents=True, exist_ok=True)
        self.token = token
        self.no_token = no_token
        self.token_from_file = False
        self.allow_private_webseeds = allow_private_webseeds
        self.bind_host = "127.0.0.1"
        # Remembered only to explain a moved port in the banner.
        self._wanted_peer_port = engine.parse_listen_port(listen)
        try:
            self.daemon = dm.Daemon(
                listen=listen,
                allow_private_webseeds=allow_private_webseeds,
                download_root=self.download_root,
                dht=dht,
                upnp=upnp,
                interface=interface,
            )
        except dm.DaemonError as e:
            # A refused root (one that contains the trust root) is an operator
            # mistake with a sentence attached, not a traceback.
            raise WebError(str(e)) from e
        self.downloads: dict[str, dict[str, Any]] = {}  # tid -> record
        # A verification verdict outlives the process. Without this, restarting
        # the node made every resumed transfer look unverified even though this
        # machine had checked those bytes; the UI then claimed nothing about
        # provenance it actually had. Keyed by infohash, so a new revision (a
        # new torrent) never inherits an old verdict.
        self._verified_dir = keys.current_home() / "verified"
        self._verified_disk = self._load_verified_records()
        self.jobs: dict[str, dict[str, Any]] = {}  # publish jobs
        self._job_seq = 0
        self._jobs_lock = threading.Lock()
        self.stopping = threading.Event()
        # caches
        self._catalog_cache: tuple[float, list] = (0.0, [])
        # /api/catalog is unauthenticated, so a cache miss is attacker-
        # schedulable. One lock rebuilds at a time; everyone else waits for
        # that result instead of every thread re-verifying every endorsement.
        self._catalog_lock = threading.Lock()
        self._ws_health: dict[str, tuple[float, bool, str]] = {}
        self._ws_pending: set[str] = set()
        self._ws_lock = threading.Lock()

    # -- helpers ------------------------------------------------------------------

    def _load_verified_records(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        try:
            paths = list(self._verified_dir.glob("*.json"))
        except OSError:
            return out
        for path in paths:
            try:
                rec = fsutil.loads_json(path.read_text())
            except (OSError, ValueError):
                continue
            tid = path.stem
            if not isinstance(rec, dict) or rec.get("tid") != tid:
                continue
            out[tid] = rec
        return out

    def _remember_verification(self, tid: str, rec: dict) -> None:
        """Persist a successful verdict. Failure to write is not a failure to
        verify: the transfer stays verified in memory and the next run re-runs
        the checks on resume."""
        record = {
            "tid": tid,
            "modelId": rec.get("modelId"),
            "dest": rec.get("dest"),
            "signer": rec.get("signer"),
            "signerKeyId": rec.get("signerKeyId"),
            "verifiedAt": rec.get("verifiedAt"),
            "checks": rec.get("checks"),
            "report": rec.get("checksReport"),
        }
        self._verified_disk[tid] = record
        try:
            fsutil.atomic_write_json(self._verified_dir / f"{tid}.json", record)
        except OSError:
            pass

    def _model_records(self) -> dict[str, dict]:
        """tid -> our record, daemon status merged by the caller."""
        out = {}
        for tid, r in list(self.downloads.items()):
            past = self._verified_disk.get(tid) or {}
            verified = r["verified"]
            if verified is None and not r.get("_vt") and past.get("verifiedAt"):
                # Resumed from fastresume: the bytes were verified by this node
                # in an earlier run.
                verified = True
            out[tid] = {
                "modelId": r["modelId"],
                "dest": r["dest"],
                "verified": verified,
                "verifying": bool(r.get("_vt")) and r["verified"] is None,
                "verifyError": r["verifyError"],
                "checks": r.get("checks") or past.get("checks"),
                "signer": r.get("signer") or past.get("signer"),
                "signerKeyId": r.get("signerKeyId") or past.get("signerKeyId"),
                "verifiedAt": r.get("verifiedAt") or past.get("verifiedAt"),
                "runnerNote": r.get("runnerNote"),
            }
        return out

    def _catalog_listing(self) -> list[dict]:
        """Index entries enriched from their manifests; cached 5s.

        Only a *local* verification of the bytes may be shown as a verdict, so
        `checks`/`checksOk` are set solely from one. A catalog-supplied report
        is unsigned and unbound to the manifest, so it appears as
        `reportedChecks*` plus `checksSource: "catalog"` — informational, never
        a pass/fail the UI can render as trust.
        """
        now = time.monotonic()
        if now - self._catalog_cache[0] >= 5:
            with self._catalog_lock:
                if time.monotonic() - self._catalog_cache[0] >= 5:
                    # Stamp *after* the build. Stamping before it made any
                    # build slower than the TTL expire immediately, so every
                    # request rebuilt the whole listing under the lock: at a
                    # few thousand entries that queued readers until the node
                    # answered 503.
                    built = self._build_catalog_listing()
                    self._catalog_cache = (time.monotonic(), built)
        out = []
        for item in self._catalog_cache[1]:
            local = self._local_verification(item.get("modelId"), item.get("revision"))
            if local is None:
                out.append(item)
                continue
            item = dict(item)
            summary = local.get("summary") or {}
            item["checks"] = summary
            item["checksOk"] = summary.get(checks.FAIL, 0) == 0
            item["checksSource"] = "local"
            item["checksRevision"] = local.get("revision")
            item.pop("checksNote", None)  # any catalog-report note is moot now
            out.append(item)
        return out

    def _local_verification(self, model_id: str | None, revision: str | None = None) -> dict | None:
        """Our own report for this model, if this node verified a copy.

        This is the only report computed from bytes on this disk against the
        signed manifest, so it is the only one allowed to read as a verdict.
        A new revision is different bytes, so a report that does not name the
        revision being listed is not a report about it.
        """
        if not model_id:
            return None

        def matches(rec: dict, report: dict | None) -> bool:
            if rec.get("modelId") != model_id:
                return False
            return not revision or not report or report.get("revision") == revision

        for rec in list(self.downloads.values()):
            if rec.get("verified") is not True:
                continue
            report = rec.get("checksReport")
            if report and matches(rec, report):
                return dict(report) | {"source": "local"}
        for rec in self._verified_disk.values():
            report = rec.get("report")
            if report and matches(rec, report):
                return dict(report) | {"source": "local"}
        return None

    def _catalog_verification(self, entry: dict, manifest: dict | None) -> dict | None:
        """The pack-time report shipped in the catalog — advisory, not a verdict.

        `verifications/<model>.json` is neither signed nor bound to the
        manifest: `planula catalog add` copies it verbatim and anyone who can
        write the catalog can rewrite it. So it is labelled `source: catalog`,
        surfaced as "reported", and dropped when it describes another revision
        (or another model) — a report about other bytes says nothing about
        these, and it must not be able to launder a fail into a pass.
        """
        vpath = entry.get("verificationPath")
        if not vpath:
            return None
        try:
            raw = checks.load_report_dict(fsutil.safe_join(self.catalog_dir, vpath).read_text())
        except (OSError, ValueError, checks.ChecksError):
            return None
        if not isinstance(raw, dict):
            return None
        report: dict[str, Any] = {
            "source": "catalog",
            "modelId": raw.get("modelId"),
            "revision": raw.get("revision") or raw.get("modelRevision"),
            "generatedAt": raw.get("generatedAt"),
            "summary": raw.get("summary") if isinstance(raw.get("summary"), dict) else {},
            "checks": _report_checks(raw),
            "checksDigest": raw.get("checksDigest"),
        }
        if not report["checksDigest"]:
            try:
                report["checksDigest"] = checks.checks_digest(raw)
            except Exception:  # noqa: BLE001 — a malformed report is merely advisory
                report["checksDigest"] = None
        reasons = []
        manifest_rev = (manifest or {}).get("revision")
        if manifest_rev and report["revision"] and report["revision"] != manifest_rev:
            reasons.append(f"covers revision {report['revision']}, manifest is {manifest_rev}")
        manifest_id = (manifest or {}).get("modelId")
        if manifest_id and report["modelId"] and str(report["modelId"]) != str(manifest_id):
            reasons.append(f"covers {report['modelId']}, manifest is {manifest_id}")
        if reasons:
            report |= {
                "rejected": True,
                "detail": "catalog report ignored — " + "; ".join(reasons),
                "summary": {},
                "checks": [],
            }
        return report

    def _build_catalog_listing(self) -> list[dict]:
        """Catalog-derived part of the listing (the 5s cache holds this)."""
        index = cat.load_index(str(self.catalog_dir))
        revoked = cat.load_revoked(str(self.catalog_dir))
        out = []
        for entry in index.get("models", []):
            item = dict(entry)
            m = None
            try:
                mpath = cat._resolve_path(str(self.catalog_dir), entry.get("manifestPath") or "")
                m = fsutil.loads_json(Path(mpath).read_text())
                item["description"] = m.get("description")
                # `baseModel` is the signed field; `attribution.baseModel` was
                # never written by any version of `pack`, so the "base model"
                # row simply never appeared.
                item["baseModel"] = m.get("baseModel")
                item["upstream"] = m.get("upstream")
                item["fileCount"] = len(m.get("files", []))
                item["formats"] = sorted({f.get("format") for f in m.get("files", [])})
            except Exception:  # noqa: BLE001 — listing must survive bad entries
                item["fileCount"] = None
            # pack-time verification report (deep checks on the real bytes at
            # pack time, unsigned): a *report*, not a verdict
            report = self._catalog_verification(entry, m)
            if report is not None:
                item["checksSource"] = "catalog"
                item["reportedRevision"] = report.get("revision")
                item["reportedChecksDigest"] = report.get("checksDigest")
                if report.get("rejected"):
                    item["reportedChecksOk"] = None
                    item["checksNote"] = report.get("detail")
                else:
                    item["reportedChecks"] = report.get("summary") or {}
                    item["reportedChecksOk"] = (report.get("summary") or {}).get(
                        checks.FAIL, 0
                    ) == 0
            # community endorsements (revocation-aware, revision-bound)
            if m is not None:
                try:
                    count, _valid, _p = en.count_endorsements(
                        m, str(self.catalog_dir), revoked=revoked
                    )
                    item["endorsements"] = count
                except Exception:  # noqa: BLE001
                    item["endorsements"] = 0
            # webseed health, cached 60s per URL (with size cross-check)
            health = []
            first = None
            try:
                first = sorted((m or {}).get("files", []), key=lambda f: f["path"])[0]
            except (KeyError, IndexError):
                pass
            # Probe the webseeds in the *signed* manifest. index.json is
            # unsigned, so an entry could otherwise point every visitor's node
            # at a URL of its choosing and call the answer "health".
            # A manifest field is still input: a string would iterate per
            # character, and a long list would spawn a probe (and a thread) per
            # entry on an unauthenticated GET. Cap and filter.
            raw_ws = (m or {}).get("webseeds")
            if not isinstance(raw_ws, list):
                raw_ws = []
            seen_ws: list[str] = []
            for ws in raw_ws:
                if isinstance(ws, str) and ws and ws not in seen_ws:
                    seen_ws.append(ws)
            for ws in seen_ws[:8]:
                if first is None:
                    health.append({"url": ws, "ok": None, "note": "no files to probe"})
                    continue
                ok, note = self._webseed_health(ws, first["path"], first["size"])
                health.append({"url": ws, "ok": ok, "note": note})
            item["webseedHealth"] = health
            out.append(item)
        return out

    def _webseed_health(self, ws: str, path: str, size: int) -> tuple[bool | None, str]:
        """Cached health; a stale value is served while a refresh runs in the
        background, so a dead mirror can never stall the catalog request.

        A pass is a fact about a mirror and holds for a minute. A failure may
        be the mirror, the network, or this machine's resolver, so it is
        retried after ten seconds: one refused connection should not make the
        catalog look broken for a minute.
        """
        now = time.monotonic()
        ts, ok, note = self._ws_health.get(ws, (0.0, False, ""))
        fresh = bool(ts) and now - ts <= (60.0 if ok else 10.0)
        if not fresh and ws not in self._ws_pending:
            with self._ws_lock:
                self._ws_pending.add(ws)

            def probe() -> None:
                try:
                    status, text = checks.probe_webseed(
                        ws,
                        path,
                        size,
                        allow_private=self.allow_private_webseeds,
                        timeout=6.0,
                    )
                    self._ws_health[ws] = (time.monotonic(), status == "pass", text)
                except Exception as e:  # noqa: BLE001
                    # An exception with no message (a bare TimeoutError, for
                    # one) used to leave the note empty, which told the UI
                    # nothing at all.
                    self._ws_health[ws] = (
                        time.monotonic(),
                        False,
                        str(e) or type(e).__name__,
                    )
                finally:
                    with self._ws_lock:
                        self._ws_pending.discard(ws)

            threading.Thread(target=probe, daemon=True).start()
        if fresh:
            return ok, note
        return (ok, note) if ts else (None, "checking…")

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
            try:
                dest = fsutil.safe_join(self.download_root, model_id.replace("/", "__"))
            except ValueError as e:
                raise WebError(f"bad model id for a directory name: {e}") from e
        elif source:
            if not str(source).startswith("magnet:"):
                try:
                    source = str(
                        fsutil.safe_join(Path(source).expanduser().parent, Path(source).name)
                    )
                except ValueError as e:
                    raise WebError(f"bad source path: {e}") from e
                if not Path(source).exists():
                    raise WebError(f"no such source: {source}")
                # only material this node already owns may be seeded — a token
                # holder must not be able to exfiltrate ~/.ssh through a swarm
                if not fsutil.is_within(self.download_root, source):
                    raise WebError(
                        "source must live under the download root (use the CLI to seed elsewhere)"
                    )
            # the stem is attacker-chosen (`...torrent` -> ".."), so it is one
            # segment inside the root or it is refused
            try:
                dest = fsutil.safe_join(self.download_root, _dest_name(str(source)))
            except ValueError as e:
                raise WebError(f"bad destination name: {e}") from e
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
        # seed_mode is for `planula seed` (data already present). A fresh
        # download that claims to be a seeder announces zero pieces, which
        # produces hashfails instead of progress.
        res = self.daemon.add(source, str(dest))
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
        # The daemon is the authority on what is already active: after a
        # restart, fastresume restores the transfer and `self.downloads` (this
        # process's memory) does not know about it. Propagate its answer so the
        # UI can say "already on this node" instead of "started".
        return {"id": tid, "dest": str(dest), "alreadyActive": bool(res.get("alreadyActive"))}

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
            res = mf.verify_manifest(rec["manifest"])  # pinned key; rotation is a hard fail
            # A signature does not outlive revocation. A transfer that started
            # before this key was revoked, or one with no catalog attached,
            # would otherwise be stamped "verified" here.
            cat.check_not_revoked(rec["manifest"], cat.load_revoked(str(self.catalog_dir)))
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
                tofu=True,
                # verify_directory ran above, on these same bytes
                content_verified=True,
                # First contact pins the publisher; a *rotated* key is never
                # accepted from the web UI — that needs the user's own
                # `planula verify --accept-new-key` after out-of-band contact.
                accept_new_key=False,
            )
            rec["checks"] = report.summary
            rec["checksReport"] = report.as_dict()
            failed = [c for c in report.checks if c.status == checks.FAIL]
            if failed:
                rec["verified"] = False
                rec["verifyError"] = "; ".join(f"[{c.id}] {c.detail}" for c in failed[:3])
                return
            rec["verified"] = True
            rec["signer"] = res.get("publisher")
            rec["signerKeyId"] = res.get("keyId")
            # Provenance is only useful with a time: "verified" otherwise says
            # nothing about which bytes, or when.
            rec["verifiedAt"] = time.time()
            self._remember_verification(tid, rec)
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

            # Write the pack into the state dir, not the process cwd: a web
            # node started from a checkout used to drop a .planula directory
            # into the repository, and a node started from / had nowhere to
            # write at all.
            out = keys.current_home() / "packs" / job["name"].replace("/", "__")
            result = publish.pack_model(
                Path(job["content"]),
                name=job["name"],
                license_spdx=job["license"],
                webseeds=job.get("webseeds") or None,
                base_model=job.get("baseModel") or None,
                description=job.get("description") or "",
                version=job.get("version", 1),
                expires=job.get("expires") or None,
                out=out,
                auto_keygen=True,
            )
            if result.report is not None and not result.report.ok():
                # The CLI gates a failing pack and needs --allow-check-failures
                # to publish anyway. This path had no gate at all, so a pickle
                # payload came back as a green "done" job and a catalog entry.
                raising = "; ".join(
                    f"[{c.id}] {c.detail}" for c in result.report.checks if c.status == checks.FAIL
                )
                raise publish.PublishError(
                    f"the pack's own checks failed, so nothing was indexed: {raising}"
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
            # Log the traceback; a job record is served over HTTP, so the body
            # carries the exception class and message only.
            traceback.print_exc()
            job["error"] = f"{type(e).__name__}: {e}"

    def _start_publish(self, body: dict) -> dict:
        """Queue a publish job. Reached only through the token-gated POST path.

        The token is the authorisation to read the operator's files: `content`
        is any path this process can read, and `pack_model` copies it into the
        catalog. There is deliberately no allowlist of publishable directories
        — packing from wherever the operator's data lives is the normal case —
        so the gate is the bearer token, never the bind address or the path.
        """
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
        version = body.get("version", 1)
        if type(version) is not int or version < 1:
            raise WebError("version must be a positive integer")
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
                "version": version,
                "expires": body.get("expires"),
                "pieces": 0,
            }
            self.jobs[jid] = job
        threading.Thread(target=self._publish_thread, args=(job,), daemon=True).start()
        return {"id": jid}

    # -- pump ------------------------------------------------------------------------

    def pump(self) -> None:
        """Background loop: daemon alert pump + post-settle verification."""
        while not self.stopping.is_set():
            try:
                self.daemon.pump_once()
                # snapshot: HTTP threads insert downloads while we iterate
                pending = [tid for tid, r in list(self.downloads.items()) if r["verified"] is None]
                if pending:
                    by_id = {t["id"]: t for t in self.daemon.status()["torrents"]}
                    for tid in pending:
                        rec = self.downloads.get(tid)
                        if not rec or rec["verified"] is not None:
                            continue
                        st = by_id.get(tid)
                        if st and st["settled"] and rec.get("manifest") and not rec.get("_vt"):
                            rec["_vt"] = True  # verify once
                            threading.Thread(
                                target=self._verify_thread, args=(tid, rec), daemon=True
                            ).start()
            except Exception as e:  # noqa: BLE001 — a dead pump silently ends seeding
                if os.environ.get("PLANULA_DEBUG"):
                    traceback.print_exc()
                print(f"planula web: pump error: {e}", file=sys.stderr, flush=True)
            time.sleep(0.25)

    # -- HTTP -------------------------------------------------------------------------

    def make_handler(self):
        webui = self

        class Handler(_BaseHandler):
            def do_GET(self):  # noqa: N802
                if reject := netguard.check(self, bind_host=webui.bind_host, require_json=False):
                    self._json(*reject)
                    return
                try:
                    self._route_get()
                except WebError as e:
                    self._json(e.status, {"error": str(e)})
                except TimeoutError:
                    raise  # the request deadline fired: the transport answers 408
                except Exception as e:  # noqa: BLE001
                    traceback.print_exc()  # log it; never put a traceback in a body
                    self._json(500, {"error": f"{type(e).__name__}: {e}"})

            def do_POST(self):  # noqa: N802
                if reject := netguard.check(self, bind_host=webui.bind_host):
                    self._json(*reject)
                    return
                try:
                    if not self._authenticated(webui.token):
                        self._json(
                            401, {"error": "missing or invalid token (X-Planula-Token header)"}
                        )
                        return
                    self._route_post()
                except WebError as e:
                    self._json(e.status, {"error": str(e)})
                except (ValueError, dm.DaemonError) as e:
                    # DaemonError is an expected answer (bad path, a torrent
                    # already active elsewhere), not a server fault: 400 with
                    # the sentence, no exception class, no traceback in the log.
                    self._json(400, {"error": str(e)})
                except TimeoutError:
                    raise  # the request deadline fired: the transport answers 408
                except Exception as e:  # noqa: BLE001
                    traceback.print_exc()  # log it; never put a traceback in a body
                    self._json(500, {"error": f"{type(e).__name__}: {e}"})

            def do_OPTIONS(self):  # noqa: N802
                # No CORS preflight, deliberately: a cross-origin write cannot
                # even ask for permission.
                self._json(405, {"error": "method not allowed"})

            def _route_get(self):
                path = urllib.parse.urlparse(self.path).path
                if path == "/" or path == "/index.html":
                    body = HTML_FILE.read_bytes()
                    self._raw(200, body, "text/html; charset=utf-8", html=True)
                elif path == "/api/config":
                    self._json(
                        200,
                        {
                            "ok": True,
                            "version": __version__,
                            "authRequired": bool(webui.token),
                            "licenses": sorted(mf.SPDX_ALLOWLIST),
                        },
                    )
                elif path == "/api/catalog":
                    self._json(200, {"ok": True, "models": webui._catalog_listing()})
                elif path.startswith("/api/catalog/"):
                    mid = urllib.parse.unquote(path[len("/api/catalog/") :])
                    try:
                        m, entry, revoked = cat.resolve_manifest(str(webui.catalog_dir), mid)
                        cat.check_not_revoked(m, revoked)
                    except cat.CatalogError as e:
                        raise WebError(str(e), status=404) from e
                    # our own report beats the catalog's: only a local run
                    # touched the bytes (see _catalog_verification)
                    vreport = webui._local_verification(m.get("modelId"), m.get("revision"))
                    if vreport is None:
                        vreport = webui._catalog_verification(entry, m)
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
                            "verificationSource": (vreport or {}).get("source"),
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
                    # A GET, so it is served without the token: ids, progress,
                    # rates and peers are public, everything that names a path
                    # on this disk (or carries an error string) is not.
                    st = webui.daemon.status()
                    recs = webui._model_records()
                    for t in st["torrents"]:
                        t.update(recs.get(t["id"], {}))
                        if t.get("verified") is not None:
                            continue
                        # Resumed from fastresume: this process never downloaded
                        # it, so its record is only on disk. Say what this node
                        # verified rather than nothing.
                        past = webui._verified_disk.get(t["id"])
                        # Only for the same files: a stopped-and-removed
                        # transfer re-downloaded elsewhere shares the infohash
                        # but the bytes on this disk are not the ones that
                        # verdict was written about, and a half-finished
                        # transfer must not borrow it either.
                        same_dest = bool(past and past.get("dest")) and (
                            Path(str(past["dest"])).resolve()
                            == Path(str(t.get("savePath") or "")).resolve()
                        )
                        if same_dest and (t.get("progress") or 0) >= 1.0:
                            t.update(
                                {
                                    "verified": True,
                                    "modelId": past.get("modelId"),
                                    "signer": past.get("signer"),
                                    "signerKeyId": past.get("signerKeyId"),
                                    "verifiedAt": past.get("verifiedAt"),
                                    "checks": past.get("checks"),
                                }
                            )
                    st["downloads"] = list(recs.values())
                    st["jobs"] = _snapshot_jobs(webui)
                    if not self._authenticated(webui.token):
                        st = _redact_status(st)
                    self._json(200, st)
                elif path == "/api/version":
                    self._json(200, {"ok": True, "version": __version__})
                elif path == CATALOG_MOUNT.rstrip("/"):
                    # A person will paste this into a browser; send them to the
                    # index the CLI fetches rather than a bare 404.
                    self.send_response(301)
                    self.send_header("Location", CATALOG_MOUNT)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif path.startswith(CATALOG_MOUNT):
                    self._serve_catalog_file(path)
                else:
                    self._json(404, {"error": "not found"})

            def _route_post(self):
                # Reached only after do_POST's token check: /api/publish (which
                # reads the operator's files) and /api/get (which writes the
                # download root) are both behind that single gate.
                path = urllib.parse.urlparse(self.path).path
                body = self._body()
                if path == "/api/auth":
                    # No side effect: reaching this line means the header was
                    # accepted. The UI uses it to reject a typo at paste time
                    # instead of claiming "unlocked" and failing on the first
                    # write. The token file path is only revealed to a caller
                    # that already authenticated.
                    tok_path = tokens.path(tokens.WEB_TOKEN)
                    self._json(
                        200,
                        {
                            "ok": True,
                            "tokenPath": (
                                str(tok_path)
                                if webui.token_from_file and tok_path.is_file()
                                else None
                            ),
                        },
                    )
                    return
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
                elif path == "/api/stop":
                    tid = body.get("id")
                    if not tid:
                        raise WebError("body needs id")
                    try:
                        webui.daemon.stop(str(tid), bool(body.get("remove")))
                    except dm.DaemonError as e:
                        raise WebError(str(e), status=404) from e
                    if body.get("remove"):
                        webui.downloads.pop(str(tid), None)
                    self._json(200, {"ok": True})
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
                if rel == "" or rel.endswith("/"):
                    rel += "index.json"
                if not _catalog_path_is_public(rel):
                    self._json(404, {"error": "not found"})
                    return
                try:
                    target = fsutil.safe_join(webui.catalog_dir, rel)
                except ValueError:
                    self._json(404, {"error": "not found"})
                    return
                if not target.is_file():
                    self._json(404, {"error": "not found"})
                    return
                st = target.stat()
                etag = f'"{st.st_size:x}-{int(st.st_mtime):x}"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "public, max-age=60")
                    self.end_headers()
                    return
                ctype = {
                    ".json": "application/json",
                    ".torrent": "application/x-bittorrent",
                }.get(target.suffix, "application/octet-stream")
                self._raw(
                    200,
                    target.read_bytes(),
                    ctype,
                    extra={"ETag": etag, "Cache-Control": "public, max-age=60"},
                )

        return Handler

    def resolve_token(self, host: str) -> str | None:
        """Decide write authentication. A loopback bind does not imply "no auth".

        `127.0.0.1` does not mean private: the shipped systemd unit and
        Caddyfile both run `--bind 127.0.0.1` behind a public proxy, and that
        deployment used to get *no* write auth at all because the bind looked
        loopback. So a token is the default everywhere, kept in
        `$PLANULA_HOME/web.token` (0600) so a restart does not invalidate the
        one already pasted into the browser. `--token`/PLANULA_TOKEN overrides
        it; `--no-token` is the explicit, warned-about opt-out, and it is
        refused on a bind that other machines can reach: `/api/publish` reads
        the operator's files and `/api/get` writes the download root.
        """
        if self.allow_private_webseeds:
            if not netguard.is_loopback(host):
                raise WebError(
                    "--allow-private-webseeds is refused on a bind other machines can "
                    "reach: it disables the private-address guard for every download and "
                    "webseed probe this node makes, including ones a visitor starts"
                )
            print(
                "planula web: WARNING: --allow-private-webseeds disables the SSRF guard "
                "for every download and probe this node runs — loopback testing only",
                file=sys.stderr,
                flush=True,
            )
        if self.token:
            return self.token
        if self.no_token:
            if not netguard.is_loopback(host):
                raise WebError(
                    f"--no-token is only allowed on a loopback bind, not {host!r}: "
                    "writes could read the operator's files and write the download root"
                )
            print(
                "planula web: WARNING: --no-token disables write authentication — "
                "use it only for loopback development",
                file=sys.stderr,
                flush=True,
            )
            return None
        self.token_from_file = True
        try:
            self.token = tokens.ensure(tokens.WEB_TOKEN)
        except tokens.TokenError as e:
            raise WebError(str(e)) from e
        return self.token

    def _print_token_line(self) -> None:
        """Startup line: the path always, the secret only on a TTY.

        stdout usually ends up in a service log or a CI transcript, where a
        bearer token must not be written; a terminal is the one place the value
        is both needed (paste it into the UI) and not persisted.
        """
        if not self.token:
            print("  write auth:  disabled (--no-token) — loopback development only", flush=True)
            return
        if self.token_from_file:
            source = f"{tokens.path(tokens.WEB_TOKEN)} (0600)"
        else:
            source = "from --token / $PLANULA_TOKEN"
        print(f"  write token: {source}", flush=True)
        if sys.stdout.isatty():
            print(f"               {self.token}", flush=True)
        print(
            "               (paste it in the UI under “node”; writes need X-Planula-Token)",
            flush=True,
        )

    def run(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> None:
        self.bind_host = host
        self.resolve_token(host)

        try:
            server = netguard.ThreadBoundedHTTPServer((host, port), self.make_handler())
        except OSError as e:
            if e.errno in (errno.EADDRINUSE, errno.EACCES):
                suspect = (
                    "  qBittorrent's Web UI also defaults to 8080, as do Tomcat and\n"
                    "  most dev servers; "
                    if port == 8080
                    else "  "
                )
                raise WebError(
                    f"cannot listen on {host}:{port} — {e.strerror}.\n"
                    f"{suspect}pass --port to pick another (Planula's defaults are\n"
                    "  7337 daemon, 7338 webseed, 7339 web)."
                ) from e
            raise WebError(f"cannot listen on {host}:{port}: {e}") from e
        bound = server.server_address[1]
        self.http_port = bound
        resumed = self.daemon.recover()
        pump_thread = threading.Thread(target=self.pump, daemon=True)
        pump_thread.start()
        print(f"planula web {__version__} on http://{host}:{bound}", flush=True)
        print(
            f"  catalog:     http://{host}:{bound}/catalog/ "
            f"(remote: planula get org/model --catalog http://{host}:{bound}/catalog/)",
            flush=True,
        )
        peer_port = engine.listening_port(self.daemon.ses)
        if peer_port:
            note = ""
            if self._wanted_peer_port and peer_port != self._wanted_peer_port:
                note = (
                    f"  ({self._wanted_peer_port} was busy — another client, "
                    "qBittorrent included, may hold it)"
                )
            print(f"  peers:       {host}:{peer_port}{note}", flush=True)
        if self.daemon.interface:
            print(
                f"  egress:      pinned to {self.daemon.interface} (UPnP, NAT-PMP and LSD off)",
                flush=True,
            )
            print(
                f"  {engine.INTERFACE_NOTE.format(device=self.daemon.interface)}",
                flush=True,
            )
        self._print_token_line()
        if resumed:
            print(f"  resumed:     {resumed} torrent(s) from disk", flush=True)
        print("  ctrl-c to stop", flush=True)

        def _on_sigterm(*_args: object) -> None:
            # Raise here rather than calling server.shutdown(): shutdown() blocks
            # until serve_forever() returns, and this handler runs on that same
            # thread. KeyboardInterrupt gives the finally block below its chance.
            raise KeyboardInterrupt

        previous = None
        try:
            previous = signal.signal(signal.SIGTERM, _on_sigterm)
        except (AttributeError, OSError, ValueError):
            previous = None
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if previous is not None:
                try:
                    signal.signal(signal.SIGTERM, previous)
                except (OSError, ValueError):
                    pass
            self.stopping.set()
            pump_thread.join(timeout=3.0)  # stop competing for the session
            self.daemon.request_shutdown()
            self.daemon.drain_resume(timeout=10.0)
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


def _redact_status(payload: dict) -> dict:
    """The status payload for a request that did not present the token.

    `/api/status` is a GET, so anyone who can reach the port can read it. Ids,
    progress, rates, peers and the shape of the job list stay (the UI and
    `planula status` need them), but every absolute path is blanked: `savePath`
    names the operator's home directory, a job's `content` is whatever they are
    publishing, and an error string can embed both. Keys are kept with a null
    value so the client sees the same schema either way.
    """

    def scrub(value):
        if isinstance(value, dict):
            return {k: None if k in REDACTED_STATUS_FIELDS else scrub(v) for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        return value

    return scrub(payload)


def _torrent_name_for(rec: dict) -> str:
    return (rec.get("modelId") or "download").split("/")[-1]


def _report_checks(raw: dict) -> list[dict]:
    """The check rows of an untrusted report, coerced to plain strings."""
    out = []
    checks_ = raw.get("checks")
    if not isinstance(checks_, list):
        return out
    for c in checks_:
        if not isinstance(c, dict):
            continue
        out.append(
            {
                "id": str(c.get("id", "")),
                "title": str(c.get("title", "")),
                "status": str(c.get("status", "")),
                "detail": str(c.get("detail", "")),
            }
        )
    return out


def _public_manifest(m: dict) -> dict:
    """The signed manifest, verbatim — a manifest is public by design.

    It ships inside every pack, is served at /catalog/, and its signature only
    verifies if every signed field survives the trip. Trimming fields (the old
    view dropped `signatures`/`createdAt`/`baseModel`, and popped a
    `publicKey` that is actually called `pubkey`) left a third party unable to
    re-verify what the API showed. Nothing in a manifest is private, so nothing
    is dropped: `files`, `publisher.pubkey`, `signatures`, `createdAt` and
    `baseModel` all stay.
    """
    return dict(m)


def _dest_name(source: str) -> str:
    """One safe directory name for a source: its stem, never `.`/`..`/dotfile.

    `Path("...torrent").stem` is `".."`, so the payload used to land in the
    *parent* of the download root; a source called `.bashrc` would collide with
    a dotfile. Anything that is not a single, non-dot segment is refused.
    """
    stem = Path(source).stem
    if not stem or stem in (".", "..") or stem.startswith(".") or len(Path(stem).parts) != 1:
        raise WebError(f"cannot derive a safe download directory name from {source!r}")
    return stem


class _BaseHandler(netguard.GuardedHTTPRequestHandler):
    """Minimal mixin so the handler body above stays terse.

    The transport guards (per-request deadline, 408) live in
    :class:`planula.netguard.GuardedHTTPRequestHandler` so `planula daemon`
    gets exactly the same behaviour.
    """

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        netguard.security_headers(self)
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, code: int, body: bytes) -> None:
        """Deadline/busy replies keep the JSON wire format the UI parses."""
        self.close_connection = True
        payload = json.dumps({"error": body.decode("utf-8", "replace").strip()}).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            netguard.security_headers(self)
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            pass

    def _raw(self, code: int, body: bytes, ctype: str, *, html: bool = False, extra=None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        netguard.security_headers(self, html=html, cache=bool(extra and "Cache-Control" in extra))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        return netguard.read_json(self)

    def _token_ok(self, expected: str) -> bool:
        got = (
            self.headers.get("X-Planula-Token")
            or self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        )
        return bool(got) and hmac.compare_digest(got, expected)

    def _authenticated(self, expected: str | None) -> bool:
        """True when no token is configured (--no-token) or the token matches."""
        return expected is None or self._token_ok(expected)

    def log_message(self, *a):
        pass
