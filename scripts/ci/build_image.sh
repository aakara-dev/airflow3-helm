#!/usr/bin/env bash
# Build, test and push the platform image with ACR Tasks (no docker-in-docker, no registry creds).
# Skips when the tag already exists, so the job is idempotent and cheap on every pipeline.
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
require_env ACR_NAME
az_login
TAG="$(image_tag)"
REPO="airflow3-platform"

if az acr repository show --name "${ACR_NAME}" --image "${REPO}:${TAG}" --output none 2>/dev/null; then
  log INFO "image ${REPO}:${TAG} already in ${ACR_NAME}; skipping build"
  exit 0
fi

log INFO "running image tests (target=test) for ${REPO}:${TAG}"
az acr build --registry "${ACR_NAME}" --target test --no-push --platform linux/amd64 docker/

# Vulnerability gate on the exact image filesystem: fails on fixable CRITICAL not accepted in
# docker/.trivyignore; fixable HIGH is reported in the log.
log INFO "scanning image (target=scan) for ${REPO}:${TAG}"
az acr build --registry "${ACR_NAME}" --target scan --no-push --platform linux/amd64 docker/

log INFO "building and pushing ${REPO}:${TAG}"
az acr build --registry "${ACR_NAME}" --image "${REPO}:${TAG}" --platform linux/amd64 \
  --build-arg BUILDKIT_INLINE_CACHE=1 docker/
