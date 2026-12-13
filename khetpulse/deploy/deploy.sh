#!/usr/bin/env bash
# One-step KhetPulse deploy. Run in Google Cloud Shell (shell.cloud.google.com):
#
#   git clone https://github.com/HarshilShukla05/rural-company && cd rural-company
#   bash khetpulse/deploy/deploy.sh YOUR_GCP_PROJECT_ID
#
# It (1) deploys the analysis API to Cloud Run in us-central1, capped at 2 instances,
# (2) asks you for a Cloudflare API token (typed, not shown, not saved), and
# (3) deploys the site + gateway Worker to khet.discomp.cloud with the secrets set.
# Re-running it is safe: it updates both in place and keeps the same origin key.
set -euo pipefail
PROJECT=${1:?usage: bash khetpulse/deploy/deploy.sh GCP_PROJECT_ID}
REGION=${REGION:-us-central1}        # same region as the Sentinel-2 bucket: free, fast reads
SERVICE=khetpulse-api
cd "$(git rev-parse --show-toplevel)"

echo "== 1/3 Cloud Run API in project $PROJECT"
gcloud config set project "$PROJECT" >/dev/null
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
KEY=$(gcloud run services describe "$SERVICE" --region "$REGION" \
        --format='value(spec.template.spec.containers[0].env[?name=="KP_ORIGIN_KEY"].value)' 2>/dev/null || true)
KEY=${KEY:-$(openssl rand -hex 24)}
gcloud run deploy "$SERVICE" --source . --region "$REGION" --allow-unauthenticated \
  --cpu 2 --memory 2Gi --concurrency 2 --max-instances 2 --min-instances 0 --timeout 300 --cpu-boost \
  --set-env-vars "KP_ORIGIN_KEY=$KEY,KP_DAILY_CAP=150,KP_MAX_CONCURRENT=2,KP_WORKERS=48,KP_DEADLINE_S=150"
URL=$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')
echo "API is at $URL (it refuses requests without the origin key)"
curl -fsS "$URL/healthz" >/dev/null && echo "API health check passed"

echo "== 2/3 Cloudflare token"
echo "Create one at dash.cloudflare.com > My Profile > API Tokens > Create Token >"
echo "'Edit Cloudflare Workers' template, Zone Resources: discomp.cloud. Paste it below."
if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then read -rsp "Cloudflare API token: " CLOUDFLARE_API_TOKEN; echo; fi
export CLOUDFLARE_API_TOKEN

echo "== 3/3 Worker + site on khet.discomp.cloud"
cd khetpulse/worker
npm ci --no-audit --no-fund
npx wrangler deploy
printf '%s' "$URL" | npx wrangler secret put ORIGIN_URL
printf '%s' "$KEY" | npx wrangler secret put ORIGIN_KEY
sleep 5
curl -fsS https://khet.discomp.cloud/api/health && echo && echo "Live: https://khet.discomp.cloud"
