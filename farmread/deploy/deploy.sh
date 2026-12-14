#!/usr/bin/env bash
# One-step FarmRead deploy. Run in Google Cloud Shell (shell.cloud.google.com):
#
#   git clone https://github.com/HarshilShukla05/rural-company && cd rural-company
#   bash farmread/deploy/deploy.sh YOUR_GCP_PROJECT_ID
#
# It (1) deploys the analysis API to Cloud Run in us-central1, capped at 2 instances,
# (2) asks you for a Cloudflare API token (typed, not shown, not saved), and
# (3) deploys the site + gateway Worker to farmread.discomp.cloud with the secrets set.
# Re-running it is safe: it updates both in place and keeps the same origin key.
#
# Only the Cloudflare part (API already deployed), e.g. from your own laptop:
#   bash farmread/deploy/deploy.sh YOUR_GCP_PROJECT_ID --site-only
#   (needs gcloud signed in to the project, plus Node 20+; with no token set it
#    offers a browser login to Cloudflare instead)
# Check whether this machine can reach Cloudflare at all:
#   bash farmread/deploy/deploy.sh YOUR_GCP_PROJECT_ID --check-cloudflare
set -euo pipefail
PROJECT=${1:?usage: bash farmread/deploy/deploy.sh GCP_PROJECT_ID [--site-only|--check-cloudflare]}
MODE=${2:-}
REGION=${REGION:-us-central1}        # same region as the Sentinel-2 bucket: free, fast reads
SERVICE=farmread-api
CF=https://api.cloudflare.com/client/v4
cd "$(git rev-parse --show-toplevel)"
DAILY_CAP=${DAILY_CAP:-100}   # 100 scans/day at 1 vCPU stays inside Cloud Run's monthly free allowance

# Prints a plain answer on whether api.cloudflare.com answers from this machine, over IPv4 and IPv6.
cf_reach() {
  local ok=1
  for ipv in 4 6; do
    code=$(curl -$ipv -sS -o /dev/null -m 12 -w '%{http_code}' "$CF/user/tokens/verify" 2>/tmp/cf_err_$ipv || true)
    if [ "${code:-000}" != "000" ]; then echo "  IPv$ipv: Cloudflare answered (HTTP $code)"; ok=0
    else echo "  IPv$ipv: no answer ($(tail -1 /tmp/cf_err_$ipv 2>/dev/null))"; fi
  done
  return $ok
}

if [ "$MODE" = "--check-cloudflare" ]; then
  echo "Can this machine reach api.cloudflare.com?"; cf_reach && echo "Yes." || echo "No: run the Cloudflare step from another machine (see the top of this file)."
  exit 0
fi

echo "== 1/3 Cloud Run API in project $PROJECT"
ACCOUNT=$(gcloud config get-value account 2>/dev/null)
echo "Signed in to gcloud as: $ACCOUNT"
if ! gcloud projects describe "$PROJECT" --format='value(projectNumber)' >/dev/null 2>&1; then
  echo "This account can't use project $PROJECT."
  echo "Switch to the project's owner account and run this script again:"
  echo "  gcloud auth login            (pick the owner account)"
  echo "  gcloud config set account OWNER_EMAIL"
  exit 1
fi
gcloud config set project "$PROJECT" >/dev/null
KEY=$(gcloud run services describe "$SERVICE" --region "$REGION" \
        --format='value(spec.template.spec.containers[0].env[?name=="KP_ORIGIN_KEY"].value)' 2>/dev/null || true)
if [ "$MODE" = "--site-only" ]; then
  [ -n "$KEY" ] || { echo "No $SERVICE service yet. Run without --site-only first."; exit 1; }
  echo "Skipping the Cloud Run deploy (--site-only)"
else
  gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
  # Source deploys build with the default compute service account; newer projects don't give it build rights.
  NUM=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
  gcloud projects add-iam-policy-binding "$PROJECT" --condition=None --quiet \
    --member="serviceAccount:${NUM}-compute@developer.gserviceaccount.com" --role=roles/run.builder >/dev/null \
    && echo "Build service account can build (roles/run.builder)"
  KEY=${KEY:-$(openssl rand -hex 24)}
  gcloud run deploy "$SERVICE" --source . --region "$REGION" --allow-unauthenticated \
    --cpu 1 --memory 1Gi --concurrency 2 --max-instances 2 --min-instances 0 --timeout 300 --cpu-boost \
    --set-env-vars "KP_ORIGIN_KEY=$KEY,KP_DAILY_CAP=$DAILY_CAP,KP_MAX_CONCURRENT=2,KP_WORKERS=48,KP_DEADLINE_S=240"
fi
URL=$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')
echo "API is at $URL (it refuses requests without the origin key)"
# /health, not /healthz: Cloud Run's front end reserves paths ending in z and answers them with its own 404.
if curl -fsS --retry 3 --retry-delay 5 "$URL/health" >/dev/null; then echo "API health check passed"
else echo "API health check failed. Logs: gcloud run services logs read $SERVICE --region $REGION --limit 50"; exit 1; fi

echo "== 2/3 Cloudflare sign-in"
echo "Checking that this machine can reach api.cloudflare.com..."
if ! cf_reach; then
  echo
  echo "This machine can't reach Cloudflare's API, so no token can work here."
  echo "The API part is done. Run only the Cloudflare part from your own laptop:"
  echo "  git clone https://github.com/HarshilShukla05/rural-company && cd rural-company"
  echo "  bash farmread/deploy/deploy.sh $PROJECT --site-only"
  exit 2
fi
# Node tries IPv6 first; Cloud Shell's IPv6 route is often broken ("fetch failed"). Prefer IPv4.
export NODE_OPTIONS="--dns-result-order=ipv4first ${NODE_OPTIONS:-}"
cd farmread/worker
npm ci --no-audit --no-fund
if [ -z "${CLOUDFLARE_API_TOKEN:-}" ] && [ -t 0 ] && [ -n "${DISPLAY:-}${SSH_TTY:-}${TERM_PROGRAM:-}" ] && [ -z "${CLOUD_SHELL:-}" ]; then
  read -rp "Sign in to Cloudflare in your browser instead of pasting a token? [Y/n] " yn
  if [ "${yn:-Y}" != "n" ] && [ "${yn:-Y}" != "N" ]; then npx wrangler login; fi
fi
if ! npx wrangler whoami 2>/dev/null | grep -qi "logged in"; then
  echo "Create a token at dash.cloudflare.com > My Profile > API Tokens > Create Token >"
  echo "'Edit Cloudflare Workers' template, Account: yours, Zone: discomp.cloud."
  echo "Paste it below with Ctrl+Shift+V or right-click > Paste. Nothing shows while you paste; press Enter after."
  for try in 1 2 3; do
    if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then read -rsp "Cloudflare API token: " CLOUDFLARE_API_TOKEN; echo; fi
    CLOUDFLARE_API_TOKEN=$(printf '%s' "$CLOUDFLARE_API_TOKEN" | tr -d '[:space:]')
    if [ -z "$CLOUDFLARE_API_TOKEN" ]; then echo "The token came through empty. Paste it again."; continue; fi
    ANS=$(curl -4 -sS -m 15 "$CF/user/tokens/verify" -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" || true)
    if printf '%s' "$ANS" | grep -q '"success":true'; then
      export CLOUDFLARE_API_TOKEN; echo "Cloudflare token works (${#CLOUDFLARE_API_TOKEN} characters)"; break; fi
    echo "Cloudflare said no to that token (${#CLOUDFLARE_API_TOKEN} characters):"
    printf '%s' "$ANS" | grep -o '"message":"[^"]*"' | head -3 | sed 's/^/  /'
    echo "  Tip: copy it with the Copy button on the token's page; the token is shown only once."
    unset CLOUDFLARE_API_TOKEN
    [ "$try" = 3 ] && exit 1
  done
fi

echo "== 3/3 Worker + site on farmread.discomp.cloud"
if ! npx wrangler deploy --var "DAILY_GLOBAL:$DAILY_CAP"; then
  echo "Worker deploy failed. Last lines of this run's wrangler log:"
  tail -25 "$(ls -t ~/.config/.wrangler/logs/*.log 2>/dev/null | head -1)" 2>/dev/null; exit 1
fi
printf '%s' "$URL" | npx wrangler secret put ORIGIN_URL
printf '%s' "$KEY" | npx wrangler secret put ORIGIN_KEY
sleep 8
curl -fsS --retry 5 --retry-delay 5 https://farmread.discomp.cloud/api/health && echo && echo "Live: https://farmread.discomp.cloud"
