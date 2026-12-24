#!/usr/bin/env bash
# Release procedure (R16, D2/D6). Runs on the Docker host, never in CI.
#
#   ./deploy/release.sh backend <image-tag>     # deploy only backend (app/worker/outbox) + migrations
#   ./deploy/release.sh storefront <image-tag>  # deploy only storefront (Next.js)
#   ./deploy/release.sh all <image-tag>         # deploy both with the same tag
#   ./deploy/release.sh <image-tag>             # legacy alias for `all <image-tag>`
#   ./deploy/release.sh                         # deploy using the tags already pinned in .env.prod
#
# Validates .env.prod, records the running tag(s) for rollback, takes a pre-migration DB backup,
# pulls, migrates (forward-only, never drops/erases the DB), rebuilds the search index, starts the
# stack with --wait, and smoke-tests /readyz and/or storefront HTTP 200.
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"

env_file=${ENV_FILE:-.env.prod}
compose_file=${COMPOSE_FILE:-compose.prod.yaml}

component=all
tag=""
case "${1:-}" in
backend | storefront | all)
	component=$1
	tag=${2:-}
	;;
"")
	component=all
	tag=""
	;;
*)
	component=all
	tag=$1
	;;
esac

die() {
	printf 'release: %s\n' "$*" >&2
	exit 1
}

[ -f "$compose_file" ] || die "missing $compose_file"
[ -f "$env_file" ] || die "missing $env_file (copy .env.prod.example)"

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

required=(APP_DOMAIN STOREFRONT_DOMAIN EDGE_EMAIL APP_SECRET POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD \
	MEILI_MASTER_KEY BACKEND_IMAGE IMAGE_TAG STOREFRONT_IMAGE STOREFRONT_CORS_ORIGIN STOREFRONT_APP_URL \
	MAILER_DSN BACKUP_RETENTION_DAYS WHATSAPP_PHONE_NUMBER)
missing=()
for key in "${required[@]}"; do
	value=$(get_key "$key")
	case "$value" in
	"" | change-me*) missing+=("$key") ;;
	esac
done
[ "${#missing[@]}" -eq 0 ] || die "unset or placeholder values in $env_file: ${missing[*]}"

# WHATSAPP_DEFAULT_MESSAGE may legitimately be empty (no prefilled text), so it only has to be declared.
[ -n "$(grep '^WHATSAPP_DEFAULT_MESSAGE=' "$env_file" || true)" ] ||
	die "WHATSAPP_DEFAULT_MESSAGE is not declared in $env_file — declare it (it may be empty)"

whatsapp_number=$(get_key WHATSAPP_PHONE_NUMBER)
whatsapp_number=${whatsapp_number%\"}
whatsapp_number=${whatsapp_number#\"}
whatsapp_number=${whatsapp_number%\'}
whatsapp_number=${whatsapp_number#\'}
whatsapp_number=${whatsapp_number#+}
[[ "$whatsapp_number" =~ ^[0-9]{8,15}$ ]] ||
	die "WHATSAPP_PHONE_NUMBER must be 8 to 15 digits (optionally prefixed with +), got: $(get_key WHATSAPP_PHONE_NUMBER)"

allow_placeholder_wa=$(get_key ALLOW_PLACEHOLDER_WHATSAPP)
if [ "$whatsapp_number" = "21600000000" ]; then
	if [ "$allow_placeholder_wa" = "true" ]; then
		printf 'release: WARNING — using placeholder WHATSAPP_PHONE_NUMBER because ALLOW_PLACEHOLDER_WHATSAPP=true\n' >&2
	else
		die "WHATSAPP_PHONE_NUMBER is still the 21600000000 placeholder — set the real WhatsApp Business number in $env_file"
	fi
fi

unset WHATSAPP_PHONE_NUMBER WHATSAPP_DEFAULT_MESSAGE
export WHATSAPP_PHONE_NUMBER=$whatsapp_number

# Ensure the external database volume exists so Compose never initializes a blank database by accident.
docker volume inspect ecommerce-prod_database_data >/dev/null 2>&1 ||
	die "required database volume ecommerce-prod_database_data not found — refusing to start with an empty database"

compose=(docker compose --env-file "$env_file" -f "$compose_file")
"${compose[@]}" config --quiet || die "invalid compose configuration"

record_previous_tag() {
	local service=$1 key=$2 target=$3 cid current prev
	cid=$("${compose[@]}" ps -q "$service" 2>/dev/null | head -n1 || true)
	if [ -n "$cid" ]; then
		current=$(docker inspect --format '{{.Config.Image}}' "$cid")
		prev=${current##*:}
		if [ -n "$prev" ] && [ "$prev" != "$target" ]; then
			set_key "$key" "$prev"
			printf 'release: previous %s tag recorded: %s\n' "$service" "$prev"
		fi
	fi
}

backup_database_if_running() {
	local db_id dump db_user db_name
	db_id=$("${compose[@]}" ps -q database 2>/dev/null | head -n1 || true)
	if [ -n "$db_id" ]; then
		mkdir -p backups
		chmod 700 backups
		db_user=$(get_key POSTGRES_USER)
		db_name=$(get_key POSTGRES_DB)
		dump="backups/pre-release-$(date -u +%Y%m%dT%H%M%SZ).dump"
		printf 'release: taking safety DB backup -> %s\n' "$dump"
		(umask 077 && docker exec "$db_id" pg_dump -U "$db_user" -d "$db_name" -Fc >"$dump")
		retention=$(get_key BACKUP_RETENTION_DAYS)
		find backups -maxdepth 1 -type f -name 'pre-release-*.dump' -mtime "+${retention:-7}" -delete || true
	fi
}

smoke_ready() {
	local attempt code
	for attempt in $(seq 1 30); do
		code=$("${compose[@]}" exec -T app curl -s -o /tmp/readyz.json -w '%{http_code}' http://127.0.0.1:8080/readyz 2>/dev/null || true)
		if [ "$code" = "200" ]; then
			"${compose[@]}" exec -T app cat /tmp/readyz.json
			printf '\n'
			return 0
		fi
		sleep 2
	done
	return 1
}

smoke_storefront() {
	local attempt
	for attempt in $(seq 1 30); do
		if "${compose[@]}" exec -T storefront node -e "fetch('http://127.0.0.1:3000/').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))" 2>/dev/null; then
			printf 'release: storefront health check passed\n'
			return 0
		fi
		sleep 2
	done
	return 1
}

deploy_backend=false
deploy_storefront=false
case "$component" in
backend) deploy_backend=true ;;
storefront) deploy_storefront=true ;;
all)
	deploy_backend=true
	deploy_storefront=true
	;;
esac

if [ "$deploy_backend" = true ]; then
	if [ -n "$tag" ]; then
		target=$tag
		record_previous_tag app PREVIOUS_BACKEND_IMAGE_TAG "$target"
		set_key BACKEND_IMAGE_TAG "$target"
		if [ "$component" = "all" ]; then
			set_key IMAGE_TAG "$target"
		fi
	else
		target=$(get_key BACKEND_IMAGE_TAG)
		[ -n "$target" ] || target=$(get_key IMAGE_TAG)
	fi
	[ -n "$target" ] || die "BACKEND_IMAGE_TAG / IMAGE_TAG is empty"
	printf 'release: pulling backend tag %s\n' "$target"
	"${compose[@]}" pull app worker outbox
fi

if [ "$deploy_storefront" = true ]; then
	if [ -n "$tag" ]; then
		sf_target=$tag
		record_previous_tag storefront PREVIOUS_STOREFRONT_IMAGE_TAG "$sf_target"
		set_key STOREFRONT_IMAGE_TAG "$sf_target"
	else
		sf_target=$(get_key STOREFRONT_IMAGE_TAG)
		[ -n "$sf_target" ] || sf_target=$(get_key IMAGE_TAG)
	fi
	[ -n "$sf_target" ] || die "STOREFRONT_IMAGE_TAG / IMAGE_TAG is empty"
	printf 'release: pulling storefront tag %s\n' "$sf_target"
	"${compose[@]}" pull storefront
fi

if [ "$deploy_backend" = true ]; then
	# Ensure database and meilisearch are running WITHOUT recreating/erasing data volumes.
	"${compose[@]}" up -d --wait database meilisearch
	backup_database_if_running

	printf 'release: applying forward-only migrations\n'
	"${compose[@]}" run --rm app php bin/console doctrine:migrations:migrate -n --allow-no-migration

	# MIG-002: idempotent approval backfill for legacy rows.
	printf 'release: approving the catalogue that predates the approval workflow\n'
	"${compose[@]}" run --rm app php bin/console app:catalog:backfill-approval --apply

	# H3: idempotent inventory balance backfill.
	printf 'release: seeding inventory balances that predate the stock authority\n'
	"${compose[@]}" run --rm app php bin/console app:inventory:backfill-stock --apply

	printf 'release: rebuilding the storefront search index\n'
	"${compose[@]}" run --rm app php bin/console app:storefront:index-search

	printf 'release: starting backend services\n'
	"${compose[@]}" up -d --wait app database meilisearch
	"${compose[@]}" up -d worker outbox
fi

if [ "$deploy_storefront" = true ]; then
	printf 'release: starting storefront service\n'
	"${compose[@]}" up -d storefront
	# Start edge before waiting on storefront healthcheck: Next.js SSR fetches the public API URL via edge.
	printf 'release: ensuring edge reverse proxy is running\n'
	"${compose[@]}" up -d --no-deps edge
fi

if [ -n "$("${compose[@]}" ps -q app 2>/dev/null || true)" ] && [ -n "$("${compose[@]}" ps -q storefront 2>/dev/null || true)" ]; then
	printf 'release: ensuring edge reverse proxy is running\n'
	"${compose[@]}" up -d edge
else
	printf 'release: skipping edge startup until both app and storefront are deployed\n'
fi

if [ "$deploy_backend" = true ]; then
	if ! smoke_ready; then
		printf 'release: /readyz did not answer 200\n' >&2
		"${compose[@]}" logs --no-color --tail=50 app || true
		exit 1
	fi
	printf 'release: backend https://%s is live (tag %s)\n' "$(get_key APP_DOMAIN)" "$target"
fi

if [ "$deploy_storefront" = true ]; then
	if ! smoke_storefront; then
		printf 'release: storefront did not answer 200\n' >&2
		"${compose[@]}" logs --no-color --tail=50 storefront || true
		exit 1
	fi
	printf 'release: storefront https://%s is live (tag %s)\n' "$(get_key STOREFRONT_DOMAIN)" "$sf_target"
fi
