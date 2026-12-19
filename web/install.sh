#!/bin/sh
# Install a standalone Planula release binary.
#
#   curl -fsSL https://planula.dev/install.sh | sh
#
# No Python, no package manager, no sudo. The archive is downloaded from the
# GitHub Release for the requested tag (latest by default), checked against the
# release's SHA256SUMS.txt, and installed as $HOME/.local/bin/planula. If gh is
# installed, authenticated, and supports `gh attestation verify`, the build
# provenance attestation is checked too and a failure refuses the install.
#
# Options:
#   --version TAG        Install a specific release tag (default: latest).
#   --dest DIR           Install directory (default: $HOME/.local/bin).
#   --attestation        Require gh build-provenance verification.
#   --no-attestation     Skip the gh attestation check.
#   -h, --help           Show this help.
#
# Environment:
#   PLANULA_INSTALL_DIR         Default install directory.
#   PLANULA_RELEASE_BASE_URL    Override the release download root (a mirror).
#
# This script only writes to the install directory and a temporary directory.
# It never runs sudo, edits shell profiles, or sends telemetry.

set -eu

REPO_SLUG="eno1dog/Planula"
GITHUB_URL="https://github.com/${REPO_SLUG}"
RELEASE_BASE="${PLANULA_RELEASE_BASE_URL:-${GITHUB_URL}/releases/download}"
RELEASE_BASE="${RELEASE_BASE%/}"
if [ "$RELEASE_BASE" != "${GITHUB_URL}/releases/download" ]; then
    printf 'install.sh: warning: using non-default release root: %s\n' "$RELEASE_BASE" >&2
fi

VERSION=""
DEST="${PLANULA_INSTALL_DIR:-${HOME:-}/.local/bin}"
ATTEST="auto"
TMP=""

say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: error: %s\n' "$*" >&2; exit 1; }
usage() {
    sed -n '2,25p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//' || true
}

cleanup() {
    if [ -n "${TMP:-}" ]; then
        rm -rf "$TMP"
    fi
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

while [ "$#" -gt 0 ]; do
    case "$1" in
        --version)
            [ "$#" -ge 2 ] || die "--version needs a value"
            VERSION="$2"
            shift 2
            ;;
        --version=*)
            VERSION="${1#*=}"
            shift
            ;;
        --dest)
            [ "$#" -ge 2 ] || die "--dest needs a value"
            DEST="$2"
            shift 2
            ;;
        --dest=*)
            DEST="${1#*=}"
            shift
            ;;
        --attestation)
            ATTEST="require"
            shift
            ;;
        --no-attestation)
            ATTEST="off"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "unknown option: $1 (try --help)"
            ;;
    esac
done

if [ -z "${HOME:-}" ] && [ -z "${PLANULA_INSTALL_DIR:-}" ] && [ "$DEST" = "/.local/bin" ]; then
    die "HOME is not set; pass --dest DIR"
fi

fetch() {
    url="$1"
    out="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --retry 2 --connect-timeout 15 -o "$out" "$url" \
            || die "download failed: $url"
    elif command -v wget >/dev/null 2>&1; then
        wget -q --timeout=15 -O "$out" "$url" \
            || die "download failed: $url"
    else
        die "curl or wget is required"
    fi
}

resolve_latest() {
    if command -v curl >/dev/null 2>&1; then
        effective=$(curl -fsSL --connect-timeout 15 -o /dev/null -w '%{url_effective}' \
            "${GITHUB_URL}/releases/latest") \
            || die "could not resolve the latest release"
        VERSION="${effective##*/}"
    elif command -v wget >/dev/null 2>&1; then
        page=$(wget -qO- --timeout=15 "${GITHUB_URL}/releases/latest" 2>/dev/null) \
            || die "could not resolve the latest release"
        VERSION=$(printf '%s' "$page" | sed -n 's#.*releases/tag/\([^"/?#]*\).*#\1#p' | head -n 1)
    else
        die "curl or wget is required"
    fi
    [ -n "${VERSION:-}" ] || die "could not determine the latest release tag"
}

if [ -z "$VERSION" ]; then
    resolve_latest
fi
case "$VERSION" in
    v*) ;;
    *) VERSION="v${VERSION}" ;;
esac
case "$VERSION" in
    *..*|*[!A-Za-z0-9._-]*) die "invalid release tag: $VERSION" ;;
    v[0-9]*) ;;
    *) die "invalid release tag: $VERSION" ;;
esac

OS="$(uname -s)"
ARCH="$(uname -m)"
case "$OS" in
    Linux*) OS_KEY="linux" ;;
    Darwin*) OS_KEY="macos" ;;
    *)
        die "unsupported OS '$OS' — release archives cover Linux and macOS (Windows: download the zip)"
        ;;
esac
case "${OS_KEY}:${ARCH}" in
    linux:x86_64|linux:amd64) ASSET_ARCH="x86_64" ;;
    linux:aarch64|linux:arm64) ASSET_ARCH="arm64" ;;
    macos:arm64|macos:aarch64) ASSET_ARCH="arm64" ;;
    macos:x86_64) ASSET_ARCH="x86_64" ;;
    *)
        die "unsupported architecture '$ARCH' on $OS — no release archive for this platform"
        ;;
esac

ASSET="planula-${VERSION}-${OS_KEY}-${ASSET_ARCH}.zip"
ASSET_URL="${RELEASE_BASE}/${VERSION}/${ASSET}"
SUMS_URL="${RELEASE_BASE}/${VERSION}/SHA256SUMS.txt"

if command -v unzip >/dev/null 2>&1; then
    EXTRACTOR="unzip"
elif command -v python3 >/dev/null 2>&1; then
    EXTRACTOR="python"
elif command -v tar >/dev/null 2>&1; then
    EXTRACTOR="tar"
else
    die "need unzip, python3, or tar to extract the release archive"
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/planula-install.XXXXXX")" \
    || die "could not create a temporary directory"

say "downloading planula ${VERSION} (${OS_KEY}-${ASSET_ARCH}) ..."
fetch "$SUMS_URL" "$TMP/SHA256SUMS.txt"
fetch "$ASSET_URL" "$TMP/$ASSET"

# Find the one digest line for our asset. Accept both sha256sum spellings
# ("hash  file" and "hash *file") and strip CRLF from a mirror's copy.
SUMS="$(tr -d '\r' < "$TMP/SHA256SUMS.txt")"
WANT="$(printf '%s\n' "$SUMS" | awk -v f="$ASSET" '
    { n = $2; sub(/^\*/, "", n); if (n == f) print $1 }
')"
[ -n "$WANT" ] || die "SHA256SUMS.txt has no entry for $ASSET"
case "$WANT" in
    ""|*[!0-9a-f]*) die "SHA256SUMS.txt has an invalid digest for $ASSET" ;;
esac
[ "${#WANT}" -eq 64 ] || die "SHA256SUMS.txt has an invalid digest for $ASSET"

if command -v sha256sum >/dev/null 2>&1; then
    GOT="$(sha256sum "$TMP/$ASSET" | awk '{print $1}')"
elif command -v shasum >/dev/null 2>&1; then
    GOT="$(shasum -a 256 "$TMP/$ASSET" | awk '{print $1}')"
elif command -v openssl >/dev/null 2>&1; then
    GOT="$(openssl dgst -sha256 "$TMP/$ASSET" | awk '{print $NF}')"
else
    die "no sha256 tool found (need sha256sum, shasum, or openssl)"
fi
if [ "$GOT" != "$WANT" ]; then
    die "checksum mismatch for $ASSET — refusing to install (expected $WANT, got $GOT)"
fi
say "sha256: verified"

verify_attestation() {
    if [ "$ATTEST" = "off" ]; then
        return 0
    fi
    if ! command -v gh >/dev/null 2>&1; then
        if [ "$ATTEST" = "require" ]; then
            die "--attestation requested but gh is not installed"
        fi
        say "build provenance: skipped (gh not installed)"
        return 0
    fi
    if ! gh attestation verify --help >/dev/null 2>&1; then
        if [ "$ATTEST" = "require" ]; then
            die "--attestation requested but this gh has no attestation command; upgrade gh"
        fi
        say "build provenance: skipped (this gh has no attestation command)"
        return 0
    fi
    if ! gh auth status >/dev/null 2>&1; then
        if [ "$ATTEST" = "require" ]; then
            die "--attestation requires an authenticated gh (run: gh auth login)"
        fi
        say "build provenance: skipped (gh is not authenticated)"
        return 0
    fi
    if gh attestation verify "$1" --repo "$REPO_SLUG" >/dev/null 2>&1; then
        say "build provenance: verified with gh"
    else
        die "gh attestation verify failed for $ASSET — refusing to install"
    fi
}
verify_attestation "$TMP/$ASSET"

mkdir -p "$TMP/extract"
case "$EXTRACTOR" in
    unzip) unzip -q "$TMP/$ASSET" -d "$TMP/extract" || die "could not extract $ASSET" ;;
    python) python3 -m zipfile -e "$TMP/$ASSET" "$TMP/extract" || die "could not extract $ASSET" ;;
    tar) tar -xf "$TMP/$ASSET" -C "$TMP/extract" || die "could not extract $ASSET" ;;
esac
BIN="$TMP/extract/planula/planula"
[ -f "$BIN" ] || die "release archive did not contain planula/planula"

case "$DEST" in
    /*) ;;
    *) DEST="$(pwd)/$DEST" ;;
esac
mkdir -p "$DEST" || die "cannot create install directory: $DEST"
STAGE="$DEST/.planula.tmp.$$"
if ! cp "$BIN" "$STAGE"; then
    rm -f "$STAGE"
    die "cannot write to install directory: $DEST"
fi
chmod 755 "$STAGE" || { rm -f "$STAGE"; die "cannot chmod $STAGE"; }
mv -f "$STAGE" "$DEST/planula" || { rm -f "$STAGE"; die "cannot install to $DEST/planula"; }

if ! FOUND="$("$DEST/planula" --version 2>/dev/null)"; then
    die "installed binary failed to run: $DEST/planula --version"
fi
say "installed planula ${FOUND:-$VERSION} -> $DEST/planula"
case ":${PATH:-}:" in
    *":$DEST:"*) ;;
    *)
        say ""
        say "note: $DEST is not on your PATH. Add it with:"
        say "  export PATH=\"$DEST:\$PATH\""
        ;;
esac
say "next: run planula doctor"
