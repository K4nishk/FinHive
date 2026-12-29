#!/usr/bin/env bash
# Puts the made-up demo online: the server on Google Cloud Run, the web page on Cloudflare Pages.
# Run it in Terminal on the Mac. The steps are in docs/testing/WINDOWS_TEST_PLAYBOOK.md, Part 8B.
#
#   ops/demo_online.sh check         looks only: is all ready for a deploy?
#   ops/demo_online.sh deploy        check, one question, then the server, then the page, then verify
#   ops/demo_online.sh verify        looks only: is the online demo right, and is it this version?
#   ops/demo_online.sh rollback      the previous server version, and how to put the page back
#   ops/demo_online.sh warm on|off   keep one server running (it costs a little), or let it stop
#
# Other values: PROJECT=... REGION=... PAGES_NAME=... ops/demo_online.sh check
# It reads the names of the secrets and never their values. It works with the bash 3.2 of macOS.
set -uo pipefail

PROJECT="${PROJECT:-finhive-staging}"
REGION="${REGION:-asia-south1}"
PAGES_NAME="${PAGES_NAME:-finhive-demo}"
SERVICE="finhive-api"
NEEDS_COMMIT="2df3e90" # before it, the online page asked the server for the key without end
WRANGLER="wrangler@4"
WAIT="${DEMO_WAIT_SECONDS:-3}" # between two tries of a health check; the tests set 0

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PAGES="https://${PAGES_NAME}.pages.dev"
FAULTS=0

ok() { printf 'OK     %s\n' "$1"; }
fault() {
  printf 'FAULT  %s\n' "$1"
  [ -z "${2:-}" ] || printf '       Do this: %s\n' "$2"
  FAULTS=$((FAULTS + 1))
}
stop() {
  printf '\nSTOPPED: %s\n' "$1" >&2
  exit 1
}
yes_or_stop() {
  local answer=""
  printf '%s\nType yes to go on: ' "$1"
  read -r answer || true
  [ "$answer" = "yes" ] || stop "nothing was changed."
}

cloud() { gcloud "$@" --project "$PROJECT"; }
service_value() { cloud run services describe "$SERVICE" --region "$REGION" --format="value($1)" 2>/dev/null; }
commit() { git -C "$ROOT" rev-parse HEAD; }
image() { printf '%s-docker.pkg.dev/%s/finhive/finhive-api:demo-%s' "$REGION" "$PROJECT" "$(commit | cut -c1-12)"; }

API_HOST=""
find_api_host() {
  local number
  number="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)' 2>/dev/null)"
  [ -n "$number" ] || return 1
  API_HOST="${SERVICE}-${number}.${REGION}.run.app"
}

fetch() { curl -sS --max-time 70 "$@" 2>/dev/null; }
healthy() { # healthy <origin> <tries>: a stopped server needs some seconds to start
  local try=1
  while :; do
    case "$(fetch "$1/api/admin/health")" in *'"status":"ok"'*) return 0 ;; esac
    [ "$try" -lt "$2" ] || return 1
    try=$((try + 1))
    sleep "$WAIT"
  done
}

# ---- check ---------------------------------------------------------------------------------------

check() {
  local tool name files secret
  FAULTS=0
  printf 'Project %s, region %s, page %s\n\n' "$PROJECT" "$REGION" "$PAGES"

  for tool in git gcloud node npm npx curl; do
    command -v "$tool" >/dev/null 2>&1 || fault "$tool is not installed" "install it, then run check again"
  done
  [ "$FAULTS" -eq 0 ] || return 1
  ok "the tools are installed"

  if [ -z "$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null)" ]; then
    fault "gcloud is not signed in" "gcloud auth login"
    return 1
  fi
  ok "gcloud is signed in"

  if find_api_host; then
    ok "the project exists"
  else
    fault "the project $PROJECT cannot be read" "look at the name, or sign in with the account that owns it"
    return 1
  fi
  case "$(gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)' 2>/dev/null)" in
    [Tt]rue) ok "billing is on" ;;
    *) fault "billing is off, or cannot be read" "https://console.cloud.google.com/billing" ;;
  esac

  for name in FINHIVE_DEMO_MASTER_KEY FINHIVE_PROXY_KEY FINHIVE_DEMO_PASSWORD; do
    case "$(cloud secrets versions describe latest --secret "$name" --format='value(state)' 2>/dev/null)" in
      [Ee][Nn][Aa][Bb][Ll][Ee][Dd]) ok "the secret $name exists" ;;
      *) fault "the secret $name is missing or switched off" "https://console.cloud.google.com/security/secret-manager?project=$PROJECT" ;;
    esac
  done
  if cloud iam service-accounts describe "finhive-demo@${PROJECT}.iam.gserviceaccount.com" >/dev/null 2>&1; then
    ok "the demo's service account exists"
  else
    fault "the service account finhive-demo is missing" "send this line to Claude"
  fi
  case " $(service_value 'spec.template.spec.containers[0].env[].name' | tr ';,\n' '   ') " in
    *" FINHIVE_GO_LIVE "* | *" FINHIVE_DATABASE_URL "*)
      fault "the server in this project is for real data, not the demo" "use the demo's own project" ;;
    *) ok "the server in this project is not for real data" ;;
  esac

  case "$( (builtin cd "$ROOT/web" && npx --yes "$WRANGLER" whoami) 2>&1)" in
    *"not authenticated"* | *"not logged in"*) fault "wrangler (Cloudflare) is not signed in" "npx $WRANGLER login" ;;
    *"logged in"*) ok "wrangler (Cloudflare) is signed in" ;;
    *) fault "wrangler (Cloudflare) does not answer" "npx $WRANGLER whoami" ;;
  esac

  if [ -n "$(git -C "$ROOT" status --porcelain 2>&1)" ]; then
    fault "this folder has changes that are not in a commit" "git status, or use a new clone"
  else
    ok "the folder is exactly the commit $(commit | cut -c1-12)"
  fi
  if git -C "$ROOT" merge-base --is-ancestor "$NEEDS_COMMIT" HEAD 2>/dev/null; then
    ok "the commit has the fix $NEEDS_COMMIT"
  else
    fault "the commit does not have the fix $NEEDS_COMMIT" "git checkout stack/next-10 && git pull"
  fi

  if ! files="$(gcloud meta list-files-for-upload "$ROOT" 2>/dev/null)" || [ -z "$files" ]; then
    fault "gcloud cannot list the files of the upload" "gcloud meta list-files-for-upload ."
    return 1
  fi
  secret="$(printf '%s\n' "$files" | grep -iE '(^|/)\.env|\.env$|\.dev\.vars|\.(db|sqlite3?|key|pem|p12|pfx|csv|xlsx?|zip)$|\.db-(wal|shm)$|(accounts|credentials)[^/]*\.json$')"
  if [ -n "$secret" ]; then
    fault "the upload holds files that must stay on this Mac:" "stop, and send the names to Claude"
    printf '%s\n' "$secret" | sed 's/^/         /'
  else
    ok "no secret or client file is in the upload"
  fi
  for name in Dockerfile pyproject.toml finhive/__init__.py src/FinHive/requirements.txt src/FinHive/finhive_app/api/app.py; do
    printf '%s\n' "$files" | grep -qxF "$name" || fault "the upload does not have $name" "send this line to Claude"
  done
  [ "$FAULTS" -eq 0 ]
}

# ---- deploy --------------------------------------------------------------------------------------

deploy() {
  check || stop "$FAULTS fault(s) above. Nothing was changed."
  local new_image before
  new_image="$(image)"
  before="$(service_value 'status.traffic[0].revisionName')"
  printf '\n'
  yes_or_stop "This replaces the server $SERVICE in $PROJECT and the page $PAGES.
Everything typed into the online demo goes away. The server now: ${before:-none}."

  # The page is built first: if that fails, nothing online has changed.
  printf '\n1 of 4: build the page\n'
  (builtin cd "$ROOT/web" && npm ci && npm run build && npm run check:dist) || stop "the page was not built. Nothing online was changed."
  commit >"$ROOT/web/dist/version.txt" || stop "the version file was not written. Nothing online was changed."

  printf '\n2 of 4: build the server\n'
  cloud builds submit "$ROOT" --region "$REGION" --tag "$new_image" || stop "the server was not built. Nothing online was changed."

  printf '\n3 of 4: start the new server\n'
  cloud run deploy "$SERVICE" --region "$REGION" \
    --image "$new_image" \
    --service-account "finhive-demo@${PROJECT}.iam.gserviceaccount.com" \
    --max-instances 1 --timeout 60 --memory 1Gi --cpu 1 --cpu-boost \
    --allow-unauthenticated \
    --set-env-vars "FINHIVE_HOSTED=1,FINHIVE_DEMO_EPHEMERAL=1,FINHIVE_KEY_VERSION=1,FINHIVE_REQUEST_TIMEOUT_SECONDS=50,FINHIVE_ALLOWED_HOSTS=${API_HOST},FINHIVE_PUBLIC_ORIGIN=${PAGES}" \
    --set-secrets "FINHIVE_MASTER_KEY_V1=FINHIVE_DEMO_MASTER_KEY:latest,FINHIVE_PROXY_KEY=FINHIVE_PROXY_KEY:latest,FINHIVE_DEMO_PASSWORD=FINHIVE_DEMO_PASSWORD:latest" ||
    server_failed "the new server did not start. The page was not changed."
  # After a rollback the traffic stays on the old version until it is told otherwise.
  cloud run services update-traffic "$SERVICE" --region "$REGION" --to-latest ||
    server_failed "the new server gets no visitors yet. The page was not changed."
  healthy "https://$API_HOST" 10 || server_failed "the new server does not answer. The page was not changed."

  printf '\n4 of 4: put the page online\n'
  (builtin cd "$ROOT/web" && npx --yes "$WRANGLER" pages deploy dist --project-name "$PAGES_NAME" --branch main) ||
    stop "the server is new, but the page is old. Run deploy again, or run rollback."

  printf '\n'
  verify || stop "$FAULTS fault(s) above. The demo is online but not right: run verify again in a minute, then rollback."
}

server_failed() {
  printf '\nThe reason is in the last lines of the log:\n' >&2
  cloud run services logs read "$SERVICE" --region "$REGION" --limit 30 >&2 || true
  stop "$1 To go back: ops/demo_online.sh rollback"
}

# ---- verify --------------------------------------------------------------------------------------

verify() {
  local headers page script name got revision running
  FAULTS=0
  find_api_host || stop "the project $PROJECT cannot be read. Run check first."

  if healthy "https://$API_HOST" 5; then ok "the server answers"; else fault "the server does not answer" "ops/demo_online.sh check, then read its log"; fi
  got="$(fetch -w ' %{http_code}' "https://$API_HOST/api/auth/setup")"
  case "$got" in
    *direct_call_refused*" 403") ok "a call that goes around Cloudflare is refused" ;;
    *) fault "a call that goes around Cloudflare is not refused" "the server is an older version: run deploy" ;;
  esac
  if healthy "$PAGES" 5; then ok "the page reaches the server"; else fault "the page does not reach the server" "in the Pages project, API_ORIGIN must be https://$API_HOST"; fi
  got="$(fetch -w ' %{http_code}' "$PAGES/api/auth/setup")"
  case "$got" in
    *'"needed":false'*" 200") ok "the page and the server have the same proxy key" ;;
    *) fault "the server refuses the page" "in the Pages project, FINHIVE_PROXY_KEY must equal the secret of that name in Google Cloud; then run deploy" ;;
  esac

  headers="$(fetch -I "$PAGES/" | tr '[:upper:]' '[:lower:]')"
  for name in content-security-policy strict-transport-security x-content-type-options referrer-policy; do
    printf '%s\n' "$headers" | grep -q "^$name:" || fault "the page does not send $name" "run deploy again"
  done
  page="$(fetch "$PAGES/")"
  script="$(printf '%s\n' "$page" | grep -oE '/assets/[A-Za-z0-9._-]+\.js' | head -n 1)"
  if [ -n "$script" ] && printf '%s' "$page" | grep -q 'id="root"' &&
    fetch -I "$PAGES$script" | grep -qi '^content-type:.*javascript'; then
    ok "the sign-in page and its program load"
  else
    fault "the sign-in page does not load" "run deploy again"
  fi

  got="$(fetch "$PAGES/version.txt" | head -n 1)"
  if [ "$got" = "$(commit)" ]; then
    ok "Cloudflare serves this version: $(commit | cut -c1-12)"
  else
    case "$got" in *[!0-9a-f]* | "") got="an older one" ;; esac
    fault "Cloudflare serves another version ($got)" "wait a minute, then run verify again"
  fi
  revision="$(service_value 'status.traffic[0].revisionName')"
  running="$(cloud run revisions describe "$revision" --region "$REGION" --format='value(spec.containers[0].image)' 2>/dev/null)"
  if [ "$running" = "$(image)" ]; then ok "the server runs this version"; else fault "the server runs another version (${running##*:})" "run deploy"; fi

  if [ "$FAULTS" -eq 0 ]; then
    printf '\nAll is right. Open %s and sign in as owner@finhive.local\n' "$PAGES"
  else
    return 1
  fi
}

# ---- rollback and warm ---------------------------------------------------------------------------

rollback() {
  local now now_image="" list name ready picture target="" passed=0
  find_api_host || stop "the project $PROJECT cannot be read. Run check first."
  now="$(service_value 'status.traffic[0].revisionName')"
  [ -n "$now" ] || stop "there is no server to roll back."
  list="$(cloud run revisions list --service "$SERVICE" --region "$REGION" --sort-by='~metadata.creationTimestamp' \
    --format='csv[no-heading](metadata.name,status.conditions[0].status,spec.containers[0].image)' 2>/dev/null)"
  # The newest one older than the running one, that did start, with another image: `warm` also makes
  # a new revision, and that one is the same version.
  while IFS=, read -r name ready picture; do
    if [ "$name" = "$now" ]; then
      passed=1
      now_image="$picture"
    elif [ "$passed" -eq 1 ] && [ "$ready" = "True" ] && [ "$picture" != "$now_image" ]; then
      target="$name"
      break
    fi
  done <<EOF
$list
EOF
  [ -n "$target" ] || stop "there is no earlier version that worked. Nothing was changed."
  yes_or_stop "The server goes back from $now to $target (${picture##*:})."
  cloud run services update-traffic "$SERVICE" --region "$REGION" --to-revisions "$target=100" || stop "the server was not changed."
  if healthy "https://$API_HOST" 10; then ok "the earlier server answers"; else fault "the earlier server does not answer either" "send its log to Claude"; fi
  cat <<EOF

Now the page. Cloudflare has no command for this, so use the browser:
  1. Open https://dash.cloudflare.com/?to=/:account/pages/view/$PAGES_NAME
  2. Under All deployments, find the one before the newest.
  3. Click the three dots, then "Rollback to this deployment".
EOF
  [ "$FAULTS" -eq 0 ]
}

warm() {
  local least
  case "${1:-}" in
    on) least=1 ;;
    off) least=0 ;;
    *) usage ;;
  esac
  find_api_host || stop "the project $PROJECT cannot be read. Run check first."
  # After a rollback a change would go to the newest version, which gets no visitors.
  [ "$(service_value 'status.traffic[0].revisionName')" = "$(service_value 'status.latestReadyRevisionName')" ] ||
    stop "an earlier version is running (after a rollback). Run deploy first."
  cloud run services update "$SERVICE" --region "$REGION" --min-instances "$least" || stop "the server was not changed."
  healthy "https://$API_HOST" 10 || stop "the server does not answer. Run verify."
  if [ "$least" -eq 1 ]; then
    ok "one server stays on. It costs a little: run 'warm off' after the demo"
  else
    ok "the server stops when nobody uses it"
  fi
  printf '       The demo started again with new data. Sign in again.\n'
}

usage() {
  sed -n '5,9s/^# *//p' "${BASH_SOURCE[0]}" >&2
  exit 2
}

case "${1:-}" in
  check)
    check || stop "$FAULTS fault(s) above. Nothing was changed."
    printf '\nReady. Next: ops/demo_online.sh deploy\n'
    ;;
  deploy) deploy ;;
  verify) verify || stop "$FAULTS fault(s) above." ;;
  rollback) rollback || exit 1 ;;
  warm) warm "${2:-}" ;;
  *) usage ;;
esac
