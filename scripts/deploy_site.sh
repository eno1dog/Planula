#!/usr/bin/env bash
# Build dist-site/ and publish it to Cloudflare Pages.
#
#   ./scripts/deploy_site.sh
#
# Auth: `npx wrangler login` once (OAuth), or export CLOUDFLARE_API_TOKEN with
# Pages:Edit. The project and custom domain are created once, by hand:
#
#   npx wrangler pages project create planula-dev --production-branch main
#   # then: Workers & Pages -> planula-dev -> Custom domains -> planula.dev
#
# Nothing here touches DNS. The domain must be a zone in the same account; the
# custom-domain step creates the record and the certificate.
set -euo pipefail

cd "$(dirname "$0")/.."

project="${PLANULA_PAGES_PROJECT:-planula-dev}"

if ! npx --yes wrangler@3 whoami >/dev/null 2>&1; then
    echo "wrangler is not authenticated." >&2
    echo "Run: npx wrangler@3 login    (or set CLOUDFLARE_API_TOKEN)" >&2
    exit 2
fi

uv run python scripts/build_site.py

# Wrangler reads _headers and _redirects from the output root, which is why
# they are copied into dist-site/ instead of living at the repo root.
exec npx --yes wrangler@3 pages deploy dist-site \
    --project-name "$project" \
    --branch main \
    --commit-dirty=true
