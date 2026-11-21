# Optional AWS deployment

> **Status:** these files are written and reviewed but have **not** been
> deployed to or tested against a real AWS account. The local Docker setup is
> the verified way to run the project. The steps below cost money (S3, Glue
> DPU-hours, Redshift), so tear resources down when you are done.

## What maps to what

| Component | Local | AWS |
|---|---|---|
| Lake storage | `/data/lake` volume | `s3://<bucket>/lake/{bronze,silver,gold,_state}` |
| Spark stages | PySpark `local[*]` in Docker | Glue 5.0 job, `aws/glue/glue_pipeline_job.py` |
| Catalog | none | Glue Data Catalog via crawlers, `aws/glue/setup_catalog.py` |
| Ad-hoc SQL on the lake | none | Athena over the catalog tables |
| Warehouse | PostgreSQL | Redshift, `aws/redshift/schema.sql` (or keep RDS PostgreSQL and the existing loader) |
| Orchestration | Airflow in Docker | Amazon MWAA running `airflow/dags/cpg_pipeline_dag.py` |

The pipeline code does not change. It reads `LAKE_ROOT`, `LANDING_DIR` and
`DQ_REPORTS_DIR` from the environment. When they are `s3a://` URIs, Spark uses
the `hadoop-aws` connector and the state store and reports use `s3fs`.
Credentials always come from the AWS provider chain: an IAM role on
Glue/MWAA, or `~/.aws` locally. They never come from code or config files.

## Steps

```bash
BUCKET=my-cpg-lake-$RANDOM
REGION=us-east-1

# 1. Bucket and source files
aws s3 mb s3://$BUCKET --region $REGION
aws s3 cp rawData/upccer.csv s3://$BUCKET/landing/upccer.csv
aws s3 cp rawData/wcer.csv   s3://$BUCKET/landing/wcer.csv

# 2. Package and upload the pipeline code
./aws/package_glue_job.sh $BUCKET

# 3. Glue job (role needs S3 read/write on the bucket + AWSGlueServiceRole)
aws glue create-job --name cpg-pipeline \
  --role <glue-role-arn> \
  --glue-version 5.0 --worker-type G.1X --number-of-workers 2 \
  --command Name=glueetl,ScriptLocation=s3://$BUCKET/artifacts/glue_pipeline_job.py,PythonVersion=3 \
  --default-arguments '{
    "--extra-py-files": "s3://'$BUCKET'/artifacts/cpg_pipeline.zip",
    "--additional-python-modules": "s3fs,PyYAML",
    "--LAKE_ROOT": "s3://'$BUCKET'/lake",
    "--LANDING_DIR": "s3://'$BUCKET'/landing",
    "--DQ_REPORTS_DIR": "s3://'$BUCKET'/reports/data_quality"
  }'

# 4. Run the stages in order (MWAA can do this with GlueJobOperator)
for STAGE in bronze silver dq-gate gold; do
  aws glue start-job-run --job-name cpg-pipeline --arguments "--STAGE=$STAGE"
  # wait for SUCCEEDED before starting the next stage
done

# 5. Register Silver/Gold in the Glue Data Catalog, then query with Athena
python aws/glue/setup_catalog.py --bucket $BUCKET --role-arn <glue-role-arn> --run

# 6. (optional) Redshift: run aws/redshift/schema.sql, then the COPY commands at its end
```

## Cost control

- Use 2 × G.1X workers. The full dataset is about 460 MB of CSV.
- Glue bills per DPU-second, with a 1-minute minimum per run.
- Use Redshift Serverless with a low base RPU, or skip Redshift and query Gold
  with Athena (billed per TB scanned; Parquet keeps scans small).
- Delete everything afterwards:
  `aws s3 rb s3://$BUCKET --force`, `aws glue delete-job --job-name cpg-pipeline`,
  and delete the crawlers and the `cpg_lake` database.
