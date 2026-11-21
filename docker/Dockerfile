# One image for Airflow (webserver/scheduler) and for running the pipeline
# CLI / tests. PySpark runs in local mode inside the container, so the only
# extra system dependency is a Java 17 runtime.
FROM apache/airflow:2.10.5-python3.11

USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-17-jre-headless procps \
 && apt-get clean && rm -rf /var/lib/apt/lists/*
ENV JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
# Mount point of the lake volume; a new named volume inherits this ownership.
RUN mkdir -p /data && chown airflow:root /data

USER airflow
COPY requirements-pipeline.txt /tmp/requirements-pipeline.txt
# Optional local package cache: drop pre-downloaded sdists/wheels (e.g. the
# 317 MB pyspark sdist) into ./wheels to avoid re-downloading on every build.
COPY wheels/ /tmp/wheels/
# Airflow's own pinned packages (pandas, pyarrow, psycopg2, fsspec) are kept;
# only the pipeline-specific extras are added.
RUN pip install --no-cache-dir --find-links /tmp/wheels -r /tmp/requirements-pipeline.txt

ENV PYTHONPATH=/opt/project \
    PIPELINE_CONFIG_DIR=/opt/project/config
WORKDIR /opt/project
