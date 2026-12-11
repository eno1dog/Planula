#!/usr/bin/env bash
# Build dist-site/ and publish it to Cloudflare Pages, then check that the
# custom domain is actually serving the new build.
#
#   ./scripts/deploy_site.sh
#
# Auth: `npx wrangler login` once (OAuth), or export CLOUDFLARE_API_TOKEN with
# Pages:Edit. The project is created once, by hand:
#
#   npx wrangler pages project create planula-dev --production-branch main
#
# The custom domain (`planula.dev`) is attached once, and attaching it does NOT
# create the DNS record: the wrangler OAuth token can read zones but not edit
# them, so the CNAME has to be added separately. In the Cloudflare dashboard,
# zone planula.dev -> DNS -> add:
#
#   CNAME  planula.dev  planula-dev.pages.dev  proxied
#
# Until that record exists the domain sits at "pending" and the deployment is
# reachable only at planula-dev.pages.dev. The check at the bottom of this
# script says which of the two you are looking at.
set -euo pipefail

cd "$(dirname "$0")/.."

project="${PLANULA_PAGES_PROJECT:-planula-dev}"
domain="${PLANULA_DOMAIN:-planula.dev}"

if ! npx --yes wrangler@3 whoami >/dev/null 2>&1; then
    echo "wrangler is not authenticated." >&2
    echo "Run: npx wrangler@3 login    (or set CLOUDFLARE_API_TOKEN)" >&2
    exit 2
fi

uv run --group docs python scripts/build_site.py

# Wrangler reads _headers and _redirects from the output root, which is why
# they are copied into dist-site/ instead of living at the repo root.
npx --yes wrangler@3 pages deploy dist-site \
    --project-name "$project" \
    --branch main \
    --commit-dirty=true

# The deploy above can succeed while the public URL still serves an older build
# or nothing at all. Compare the build stamp rather than the bytes: Cloudflare
# rewrites the HTML at the edge.
echo
echo "checking https://$domain/"
if ! command -v dig >/dev/null 2>&1; then
    echo "  skip: dig not installed"
elif [ -z "$(dig +short "$domain" 2>/dev/null)" ]; then
    echo "  no DNS answer yet for $domain."
    echo "  Add the CNAME (zone $domain -> DNS -> CNAME $domain -> $project.pages.dev,"
    echo "  proxied). Pages cannot create it for you without a DNS:Edit token."
    exit 0
fi

code=$(curl -s -o /tmp/planula-domain.html -w '%{http_code}' --max-time 25 "https://$domain/" || true)
if [ "$code" != "200" ]; then
    echo "  HTTP $code — certificate may still be issuing; retry in a few minutes."
    exit 0
fi

stamp=$(sed -n 's/.*name="planula-build" content="\([^"]*\)".*/\1/p' dist-site/index.html | head -1)
if [ -n "$stamp" ] && grep -q "planula-build\" content=\"$stamp\"" /tmp/planula-domain.html; then
    echo "  200, serving this build ($stamp)"
else
    echo "  200, but the live page is not this build."
    echo "  local stamp: ${stamp:-none}; check the deploy URL above and the"
    echo "  Pages project's production branch."
fi
rm -f /tmp/planula-domain.html
