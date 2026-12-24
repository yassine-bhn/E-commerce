#!/usr/bin/env bash
# Rollback (R17, D6): revert the image tag(s), restart with --wait, smoke-test readiness.
#   ./deploy/rollback.sh backend     # rollback only backend
#   ./deploy/rollback.sh storefront  # rollback only storefront
#   ./deploy/rollback.sh             # rollback both using PREVIOUS_* tags (or legacy PREVIOUS_IMAGE_TAG)
# Schema is NOT reverted — migrations are forward-only. Volumes are never removed.
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"

env_file=${ENV_FILE:-.env.prod}
compose_file=${COMPOSE_FILE:-compose.prod.yaml}
component=${1:-all}

die() {
	printf 'rollback: %s\n' "$*" >&2
	exit 1
}

[ -f "$env_file" ] || die "missing $env_file"

get_key() {
	sed -n "s/^$1=//p" "$env_file" | tail -n1
}

set_key() {
	local key=$1 value=$2 tmp
	tmp=$(mktemp)
	awk -v key="$key" -v value="$value" '
		BEGIN { found = 0 }
		index($0, key "=") == 1 { print key "=" value; found = 1; next }
		{ print }
		END { if (!found) print key "=" value }
	' "$env_file" >"$tmp"
	mv "$tmp" "$env_file"
}

compose=(docker compose --env-file "$env_file" -f "$compose_file")
"${compose[@]}" config --quiet || die "invalid compose configuration"

swap_component() {
	local label=$1 cur_key=$2 prev_key=$3 target current
	target=$(get_key "$prev_key")
	if [ -z "$target" ]; then
		target=$(get_key PREVIOUS_IMAGE_TAG)
	fi
	[ -n "$target" ] || die "no $prev_key in $env_file — nothing to roll back for $label"
	current=$(get_key "$cur_key")
	[ -n "$current" ] || current=$(get_key IMAGE_TAG)
	printf 'rollback (%s): %s -> %s\n' "$label" "$current" "$target"
	set_key "$cur_key" "$target"
	set_key "$prev_key" "$current"
}

case "$component" in
backend)
	swap_component backend BACKEND_IMAGE_TAG PREVIOUS_BACKEND_IMAGE_TAG
	"${compose[@]}" pull app worker outbox
	"${compose[@]}" up -d --wait app database meilisearch
	"${compose[@]}" up -d edge worker outbox
	;;
storefront)
	swap_component storefront STOREFRONT_IMAGE_TAG PREVIOUS_STOREFRONT_IMAGE_TAG
	"${compose[@]}" pull storefront
	"${compose[@]}" up -d --wait storefront
	"${compose[@]}" up -d edge
	;;
all)
	swap_component backend BACKEND_IMAGE_TAG PREVIOUS_BACKEND_IMAGE_TAG
	swap_component storefront STOREFRONT_IMAGE_TAG PREVIOUS_STOREFRONT_IMAGE_TAG
	"${compose[@]}" pull app worker outbox storefront
	"${compose[@]}" up -d --wait app database meilisearch storefront
	"${compose[@]}" up -d edge worker outbox
	;;
*)
	die "unknown component: $component (expected backend, storefront, or all)"
	;;
esac

if [ "$component" = "backend" ] || [ "$component" = "all" ]; then
	ok=false
	for _ in $(seq 1 30); do
		code=$("${compose[@]}" exec -T app curl -s -o /tmp/readyz.json -w '%{http_code}' http://127.0.0.1:8080/readyz 2>/dev/null || true)
		if [ "$code" = "200" ]; then
			ok=true
			break
		fi
		sleep 2
	done
	if [ "$ok" != true ]; then
		printf 'rollback: /readyz did not answer 200 on the previous image\n' >&2
		printf 'rollback: the schema may be ahead of the code — migrations are forward-only (D6)\n' >&2
		"${compose[@]}" logs --no-color --tail=50 app || true
		exit 1
	fi
fi

printf 'rollback: %s complete. Volumes untouched; schema unchanged.\n' "$component"
