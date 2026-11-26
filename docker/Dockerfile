# syntax=docker/dockerfile:1
# Platform image for the shared multi-team Airflow 3.4 instance.
# Team DAGs are NOT baked in: they are delivered per team through WasbDagBundle.
ARG AIRFLOW_VERSION=3.4.0
ARG PYTHON_VERSION=3.12
FROM apache/airflow:${AIRFLOW_VERSION}-python${PYTHON_VERSION} AS platform

ARG AIRFLOW_VERSION=3.4.0
ARG PYTHON_VERSION=3.12
ARG AIRFLOW_CONSTRAINTS_URL="https://raw.githubusercontent.com/apache/airflow/constraints-${AIRFLOW_VERSION}/constraints-${PYTHON_VERSION}.txt"

LABEL org.opencontainers.image.title="airflow3-platform" \
      org.opencontainers.image.description="Apache Airflow ${AIRFLOW_VERSION} (Python ${PYTHON_VERSION}) with platform policies and team-aware auth"

USER airflow

# Pin airflow itself so a provider can never pull a different core version.
COPY --chown=airflow:root requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir \
        "apache-airflow==${AIRFLOW_VERSION}" \
        -r /tmp/requirements.txt \
        --constraint "${AIRFLOW_CONSTRAINTS_URL}" \
    && rm /tmp/requirements.txt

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

# Default (last) stage = the image that is pushed and deployed.
FROM platform AS final
