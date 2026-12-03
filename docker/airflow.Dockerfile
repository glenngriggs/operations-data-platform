ARG AIRFLOW_VERSION=3.4.0
FROM apache/airflow:${AIRFLOW_VERSION}-python3.12
ARG AIRFLOW_VERSION

# LightGBM needs the OpenMP runtime.
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
USER airflow

COPY --chown=airflow:root pyproject.toml /opt/ops/
COPY --chown=airflow:root ops_platform /opt/ops/ops_platform
COPY --chown=airflow:root dbt /opt/ops/dbt
COPY --chown=airflow:root dags /opt/ops/dags

# Pinning Airflow stops pip from upgrading or downgrading it to fit dbt's requirements.
RUN pip install --no-cache-dir "apache-airflow==${AIRFLOW_VERSION}" -e "/opt/ops[dbt,ml]"

# Compose runs the container as the host user with group 0, so group 0 needs write
# access for dbt's target and log folders.
USER root
RUN chmod -R g+w /opt/ops
USER airflow
