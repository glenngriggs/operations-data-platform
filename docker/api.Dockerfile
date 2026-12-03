FROM python:3.12-slim

# LightGBM needs the OpenMP runtime.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/ops
COPY pyproject.toml ./
COPY ops_platform ./ops_platform
COPY dbt/seeds ./dbt/seeds
RUN pip install --no-cache-dir -e ".[ml,api]"

USER nobody
EXPOSE 8000
CMD ["uvicorn", "ops_platform.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
