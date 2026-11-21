#!/bin/sh
# Runs once, on first start of the Postgres container.
# Creates two databases with separate owners:
#   - the data warehouse (POSTGRES_DB / POSTGRES_USER, created by the image)
#   - the Airflow metadata database (AIRFLOW_DB_USER / AIRFLOW_DB_PASSWORD)
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    CREATE USER ${AIRFLOW_DB_USER} WITH PASSWORD '${AIRFLOW_DB_PASSWORD}';
    CREATE DATABASE airflow OWNER ${AIRFLOW_DB_USER};
EOSQL
