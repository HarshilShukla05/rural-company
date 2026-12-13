#!/usr/bin/env bash
# One-step FarmRead deploy. Run in Google Cloud Shell (shell.cloud.google.com):
#
#   git clone https://github.com/HarshilShukla05/rural-company && cd rural-company
#   bash farmread/deploy/deploy.sh YOUR_GCP_PROJECT_ID
#   bash farmread/deploy/deploy.sh YOUR_GCP_PROJECT_ID --site-only   (API already up: only redo the Cloudflare part)
#
# It (1) deploys the analysis API to Cloud Run in us-central1, capped at 2 instances,
# (2) asks you for a Cloudflare API token (typed, not shown, not saved), and
# (3) deploys the site + gateway Worker to farmread.discomp.cloud with the secrets set.
# Re-running it is safe: it updates both in place and keeps the same origin key.
set -euo pipefail
PROJECT=${1:?usage: bash farmread/deploy/deploy.sh GCP_PROJECT_ID [--site-only]}
SITE_ONLY=${2:-}
REGION=${REGION:-us-central1}        # same region as the Sentinel-2 bucket: free, fast reads
SERVICE=farmread-api
cd "$(git rev-parse --show-toplevel)"

DAILY_CAP=${DAILY_CAP:-100}   # 100 scans/day at 1 vCPU stays inside Cloud Run's monthly free allowance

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
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
# Source deploys build with the default compute service account; newer projects don't give it build rights.
NUM=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
gcloud projects add-iam-policy-binding "$PROJECT" --condition=None --quiet \
  --member="serviceAccount:${NUM}-compute@developer.gserviceaccount.com" --role=roles/run.builder >/dev/null \
  && echo "Build service account can build (roles/run.builder)"
KEY=$(gcloud run services describe "$SERVICE" --region "$REGION" \
        --format='value(spec.template.spec.containers[0].env[?name=="KP_ORIGIN_KEY"].value)' 2>/dev/null || true)
if [ "$SITE_ONLY" = "--site-only" ]; then
  [ -n "$KEY" ] || { echo "No $SERVICE service yet. Run without --site-only first."; exit 1; }
  echo "Skipping the Cloud Run deploy (--site-only)"
else
  KEY=${KEY:-$(openssl rand -hex 24)}
  gcloud run deploy "$SERVICE" --source . --region "$REGION" --allow-unauthenticated \
    --cpu 1 --memory 1Gi --concurrency 2 --max-instances 2 --min-instances 0 --timeout 300 --cpu-boost \
    --set-env-vars "KP_ORIGIN_KEY=$KEY,KP_DAILY_CAP=$DAILY_CAP,KP_MAX_CONCURRENT=2,KP_WORKERS=48,KP_DEADLINE_S=170"
fi
URL=$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')
echo "API is at $URL (it refuses requests without the origin key)"
# /health, not /healthz: Cloud Run's front end reserves paths ending in z and answers them with its own 404.
if curl -fsS --retry 3 --retry-delay 5 "$URL/health" >/dev/null; then echo "API health check passed"
else echo "API health check failed. Logs: gcloud run services logs read $SERVICE --region $REGION --limit 50"; exit 1; fi

echo "== 2/3 Cloudflare token"
cd farmread/worker
# Cloud Shell's IPv6 route to api.cloudflare.com often fails ("fetch failed"); prefer IPv4.
export NODE_OPTIONS="--dns-result-order=ipv4first ${NODE_OPTIONS:-}"
npm ci --no-audit --no-fund
echo "Create one at dash.cloudflare.com > My Profile > API Tokens > Create Token >"
echo "'Edit Cloudflare Workers' template, Account: yours, Zone: discomp.cloud."
echo "Paste it below with Ctrl+Shift+V or right-click > Paste. Nothing shows while you paste; press Enter after."
for try in 1 2 3; do
  if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then read -rsp "Cloudflare API token: " CLOUDFLARE_API_TOKEN; echo; fi
  CLOUDFLARE_API_TOKEN=$(printf '%s' "$CLOUDFLARE_API_TOKEN" | tr -d '[:space:]')
  if [ -z "$CLOUDFLARE_API_TOKEN" ]; then echo "The token came through empty. Paste it again."; continue; fi
  export CLOUDFLARE_API_TOKEN
  if curl -4 -sS https://api.cloudflare.com/client/v4/user/tokens/verify \
       -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" | grep -q '"success":true'; then
    echo "Cloudflare token works (${#CLOUDFLARE_API_TOKEN} characters)"; break; fi
  echo "Cloudflare didn't accept that token (or couldn't be reached)."
  unset CLOUDFLARE_API_TOKEN
  [ "$try" = 3 ] && { echo "Last lines of the wrangler log:"; tail -25 "$(ls -t ~/.config/.wrangler/logs/*.log 2>/dev/null | head -1)" 2>/dev/null; exit 1; }
done

echo "== 3/3 Worker + site on farmread.discomp.cloud"
if ! npx wrangler deploy --var "DAILY_GLOBAL:$DAILY_CAP"; then
  echo "Worker deploy failed. Last lines of the wrangler log:"
  tail -25 "$(ls -t ~/.config/.wrangler/logs/*.log 2>/dev/null | head -1)" 2>/dev/null; exit 1
fi
printf '%s' "$URL" | npx wrangler secret put ORIGIN_URL
printf '%s' "$KEY" | npx wrangler secret put ORIGIN_KEY
sleep 8
curl -fsS --retry 5 --retry-delay 5 https://farmread.discomp.cloud/api/health && echo && echo "Live: https://farmread.discomp.cloud"
