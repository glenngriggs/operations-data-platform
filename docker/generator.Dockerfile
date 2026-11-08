FROM python:3.12-slim

WORKDIR /opt/ops
COPY pyproject.toml ./
COPY ops_platform ./ops_platform
COPY dbt/seeds ./dbt/seeds
# Editable, so the package finds the seed files next to it in /opt/ops.
RUN pip install --no-cache-dir -e .

USER nobody
ENTRYPOINT ["python", "-m", "ops_platform.generator"]
