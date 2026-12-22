# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.
# shellcheck shell=bash
#
# The backend's and frontend's env files, from config.env values (local.env's
# where the VM has its own) and Secret Manager. Sourced by pablo-update on the
# VM and by install.sh --target local, so the two run the same settings.
# Expects the config values (PROJECT_ID, REGION, PABLO_HOST, the buckets,
# FIREBASE_*, GOOGLE_CLIENT_ID, TRANSCRIPTION_*) and VERSION.

secret() { gcloud secrets versions access latest --secret="$1" --project="$PROJECT_ID"; }
optional_secret() { secret "$1" 2>/dev/null || true; }

# Optional backend settings, each written only when it has a value, so an
# install that sets none renders the same file as before. Plain settings come
# from config.env or local.env (pablo-config's ALLOWED lists the same keys);
# secrets come from Secret Manager under the setting's own name, never from
# local.env, which any user on the VM can read.
OPTIONAL_SETTINGS=(
    EMAIL_BACKEND SMTP_HOST SMTP_PORT SMTP_USERNAME SMTP_FROM
    STRIPE_PATIENT_BILLING_PUBLISHABLE_KEY
    TELEHEALTH_PROVIDERS_ENABLED ZOOM_CLIENT_ID
    ENABLE_PATIENT_PORTAL PORTAL_WEB_BASE_URL PORTAL_INVITE_DELIVERY
    PUBLIC_BOOKING_ENABLED
    GOOGLE_DRIVE_CLIENT_ID
    AI_MODELS AI_FALLBACKS ANTHROPIC_DIRECT_FEATURES
)
OPTIONAL_SECRETS=(
    SMTP_PASSWORD
    STRIPE_SECRET_KEY STRIPE_PATIENT_BILLING_WEBHOOK_SECRET
    CLEARINGHOUSE_API_KEY CLEARINGHOUSE_WEBHOOK_SECRET
    ZOOM_CLIENT_SECRET TELEHEALTH_DOXY_WEBHOOK_SECRET
    PORTAL_TOKEN_SIGNING_KEY
    GOOGLE_DRIVE_CLIENT_SECRET GOOGLE_DRIVE_ENCRYPTION_KEY
    ANTHROPIC_DIRECT_API_KEY
)

# Compose reads backend.env as dotenv, not literally: it expands $, cuts an
# unquoted value at " #", trims spaces and takes a leading quote as quoting.
compose_safe() {
    case "$2" in
        *'$'* | *[[:space:]]'#'* | [\'\"]* | *$'\n'* | [[:space:]]* | *[[:space:]]) ;;
        *) return 0 ;;
    esac
    echo "$1 holds something Docker Compose would change: \$, \" #\", a leading quote, a line break or a space at either end. Choose a value without one." >&2
    return 1
}

# render_env_files <dir> <origin> <database host> <frontend's API URL> [update dir]
#
# <origin> is the address clinicians and Cloud Tasks reach (https://...).
# Passkeys are scoped to PABLO_HOST (no port): a clinician who later moves to
# another address enrolls them again, and password plus authenticator still
# work meanwhile.
# <frontend's API URL> is where the frontend's server reaches the backend: it
# must arrive through Caddy, the only proxy the backend trusts for HTTPS.
# [update dir] turns on the in-app update notice, with the host and the
# backend container both seeing it at that path. Only the VM passes it: its
# host checks for releases and acts on the request (pablo-update-request).
render_env_files() {
    local dir="$1" origin="$2" db_host="$3" api_url="$4" update_dir="${5:-}"
    local self_update=false
    [ -z "$update_dir" ] || self_update=true
    # Read up front: a failed lookup inside the heredocs below would not stop
    # the script, and would write an empty secret.
    local db_password calendar_key assemblyai_key auth_secret cookie_key client_secret
    local forward_secret key value optional=""
    db_password="$(secret pablo-db-password)"
    calendar_key="$(secret GOOGLE_CALENDAR_ENCRYPTION_KEY)"
    assemblyai_key="$(optional_secret pablo-assemblyai-api-key)"
    auth_secret="$(secret AUTH_SECRET)"
    cookie_key="$(secret AUTH_COOKIE_SIGNATURE_KEY)"
    # Lets the frontend server pass the end user's IP to the backend for audit
    # records. Optional: an install from before it existed has none until
    # install.sh runs again, and both services then record what they did before.
    forward_secret="$(optional_secret FRONTEND_FORWARD_SECRET)"
    # Empty when the install chose email and password only.
    client_secret="$(optional_secret GOOGLE_CLIENT_SECRET)"
    for key in "${OPTIONAL_SETTINGS[@]}"; do
        [ -n "${!key:-}" ] || continue
        compose_safe "$key" "${!key}" || return 1
        optional+="${key}=${!key}"$'\n'
    done
    for key in "${OPTIONAL_SECRETS[@]}"; do
        value="$(optional_secret "$key")"
        [ -n "$value" ] || continue
        compose_safe "$key" "$value" || return 1
        optional+="${key}=${value}"$'\n'
    done
    # The clinician's one OAuth client serves Google sign-in and Google Calendar.
    local calendar_enabled=false
    [ -z "$GOOGLE_CLIENT_ID" ] || calendar_enabled=true
    # TOTP_ENABLED below: configure_identity_platform (identity.sh) turns
    # authenticator apps on, so first sign-in can offer one beside the
    # passkey, for a device that cannot make a passkey.

    (
        umask 077
        cat > "${dir}/backend.env" <<ENV
ENVIRONMENT=production
PORT=8000
TRUSTED_PROXY_IPS=172.30.0.10
GCP_PROJECT_ID=${PROJECT_ID}
GOOGLE_CLOUD_PROJECT=${PROJECT_ID}
FIREBASE_PROJECT_ID=${PROJECT_ID}
GOOGLE_CLIENT_ID=${GOOGLE_CLIENT_ID}
DATABASE_BACKEND=postgres
DATABASE_URL=postgresql://pablo:${db_password}@${db_host}:5432/pablo
USE_REDIS=true
REDIS_HOST=redis
RESTRICT_SIGNUPS=true
APP_URL=${origin}
BACKEND_BASE_URL=${origin}
CORS_ORIGINS=${origin}
WEBAUTHN_ORIGINS=${origin}
WEBAUTHN_RP_ID=${PABLO_HOST}
AI_MODEL=google:gemini-3.1-pro-preview
GOOGLE_GENAI_USE_VERTEXAI=true
GOOGLE_REGION=global
VERTEX_REGION=global
TRANSCRIPTION_ENABLED=${TRANSCRIPTION_ENABLED:-true}
TRANSCRIPTION_PROVIDER=${TRANSCRIPTION_PROVIDER}
TRANSCRIPTION_AUDIO_BUCKET=${AUDIO_BUCKET}
TRANSCRIPTION_QUEUE_LOCATION=${REGION}
CALENDAR_SYNC_TASK_LOCATION=${REGION}
TRANSCRIPTION_BACKEND_CALLBACK_URL=${origin}
FILE_STORAGE_PROVIDER=gcs
PATIENT_DOCUMENTS_GCS_BUCKET=${DOCUMENTS_BUCKET}
COMPLIANCE_REPORT_BUCKET=${COMPLIANCE_BUCKET}
PABLO_VERSION=${VERSION}
SELF_UPDATE_ENABLED=${self_update}
SELF_UPDATE_DIR=${update_dir:-/var/lib/pablo/update}
GOOGLE_CALENDAR_ENCRYPTION_KEY=${calendar_key}
GOOGLE_CALENDAR_CLIENT_ID=${GOOGLE_CLIENT_ID}
GOOGLE_CALENDAR_CLIENT_SECRET=${client_secret}
ASSEMBLYAI_API_KEY=${assemblyai_key}
FRONTEND_FORWARD_SECRET=${forward_secret}
ENV
        printf '%s' "$optional" >> "${dir}/backend.env"

        cat > "${dir}/frontend.env" <<ENV
PORT=3000
HOSTNAME=0.0.0.0
API_URL=${api_url}
PUBLIC_API_URL=${origin}
AUTH_URL=${origin}
APP_HOSTS=${PABLO_HOST}
DEV_MODE=false
DATA_MODE=api
ENABLE_LOCAL_AUTH=false
PASSKEYS_ENABLED=true
TOTP_ENABLED=true
FIREBASE_PROJECT_ID=${PROJECT_ID}
GOOGLE_CLOUD_PROJECT=${PROJECT_ID}
GCLOUD_PROJECT=${PROJECT_ID}
GOOGLE_CLIENT_ID=${GOOGLE_CLIENT_ID}
GOOGLE_CALENDAR_ENABLED=${calendar_enabled}
NEXT_PUBLIC_FIREBASE_API_KEY=${FIREBASE_API_KEY}
NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN=${FIREBASE_AUTH_DOMAIN}
NEXT_PUBLIC_FIREBASE_PROJECT_ID=${PROJECT_ID}
NEXT_PUBLIC_FIREBASE_APP_ID=${FIREBASE_APP_ID}
AUTH_SECRET=${auth_secret}
AUTH_COOKIE_SIGNATURE_KEY=${cookie_key}
GOOGLE_CLIENT_SECRET=${client_secret}
FRONTEND_FORWARD_SECRET=${forward_secret}
ENV
    )
}
