# syntax=docker/dockerfile:1
# Platform image for the shared multi-team Airflow 3.4 instance.
# Team DAGs are NOT baked in: they are delivered per team through WasbDagBundle.
# Base pinned by digest (apache/airflow:3.4.0-python3.12): a re-pushed tag cannot change the
# image silently. Bump tag and digest together.
ARG BASE_IMAGE=apache/airflow:3.4.0-python3.12@sha256:818f94affc5bd7ce0be0cc04f2ace09aa8382e65190a73a08881229ff32700cb
# hadolint ignore=DL3006
FROM ${BASE_IMAGE} AS platform

# A failing command in a pipe (e.g. `airflow version | grep`) must fail the build.
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG AIRFLOW_VERSION=3.4.0
ARG PYTHON_VERSION=3.12

LABEL org.opencontainers.image.title="airflow3-platform" \
      org.opencontainers.image.description="Apache Airflow ${AIRFLOW_VERSION} (Python ${PYTHON_VERSION}) with platform policies and team-aware auth"

USER airflow

# Official constraints vendored in the repo (constraints-3.4.0/constraints-3.12.txt), so the
# build never depends on GitHub and every dependency change is reviewed in a diff.
# Pin airflow itself so a provider can never pull a different core version.
COPY --chown=airflow:root requirements.txt constraints-3.4.0-python3.12.txt /tmp/
RUN pip install --no-cache-dir \
        "apache-airflow==${AIRFLOW_VERSION}" \
        -r /tmp/requirements.txt \
        --constraint /tmp/constraints-3.4.0-python3.12.txt \
    && rm /tmp/requirements.txt /tmp/constraints-3.4.0-python3.12.txt

# /opt/airflow/config holds airflow_local_settings.py (cluster policies) and the
# team-aware auth manager package. The official image does not set PYTHONPATH.
ENV PYTHONPATH=/opt/airflow/config \
    AIRFLOW__DAG_PROCESSOR__DAG_BUNDLE_STORAGE_PATH=/opt/airflow/dag_bundles

COPY --chown=airflow:root airflow_local_settings.py /opt/airflow/config/airflow_local_settings.py
COPY --chown=airflow:root platform_auth/ /opt/airflow/config/platform_auth/
COPY --chown=airflow:root plugins/ /opt/airflow/plugins/
# DAG import check used by templates/team-dag-deploy.gitlab-ci.yml in team repositories.
COPY --chown=airflow:root platform_ci/ /opt/airflow/platform_ci/

RUN mkdir -p /opt/airflow/dag_bundles \
    && python -c "import airflow_local_settings, platform_auth.team_fab_auth_manager" \
    && airflow version | grep -qx "${AIRFLOW_VERSION}"

# Test stage: `docker build --target test .` (CI runs it with `az acr build --target test --no-push`).
FROM platform AS test
COPY --chown=airflow:root tests/ /tmp/tests/
# Same pytest as uv.lock for the host-side tests.
RUN pip install --no-cache-dir pytest==9.2.0 \
    && python -m pytest -q -p no:cacheprovider /tmp/tests

# Scan stage: `docker build --target scan .` (CI: `az acr build --target scan --no-push`).
# Scans the exact image filesystem. Reports fixable HIGH+CRITICAL, fails on fixable CRITICAL
# that is not accepted in .trivyignore (reason + review date per entry). Never pushed.
# Most HIGH findings come from the upstream base image and the official constraints; they are
# reported for the Airflow upgrade cadence rather than blocking every pipeline.
FROM aquasec/trivy:0.67.2@sha256:e2b22eac59c02003d8749f5b8d9bd073b62e30fefaef5b7c8371204e0a4b0c08 AS trivy
FROM platform AS scan
COPY --from=trivy /usr/local/bin/trivy /opt/trivy/trivy
COPY .trivyignore /opt/trivy/.trivyignore
USER root
RUN scan() { /opt/trivy/trivy rootfs --no-progress --skip-version-check --scanners vuln \
        --ignore-unfixed --ignorefile /opt/trivy/.trivyignore --skip-dirs /proc --skip-dirs /sys \
        --skip-dirs /tmp --skip-dirs /opt/trivy "$@" /; }; \
    scan --severity HIGH,CRITICAL --exit-code 0 --format table \
    && scan --severity CRITICAL --exit-code 1 --format table
USER airflow

# Default (last) stage = the image that is pushed and deployed.
FROM platform AS final
