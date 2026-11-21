"""Register the lake's Silver and Gold tables in the AWS Glue Data Catalog.

Creates (idempotently) a Glue database and one crawler per layer. After the
crawlers run, the Parquet tables are queryable from Amazon Athena and from
Redshift Spectrum without loading them anywhere.

    python aws/glue/setup_catalog.py --bucket my-cpg-lake --role-arn arn:aws:iam::<acct>:role/<glue-role> [--run]

Credentials come from the standard AWS provider chain; nothing is hard-coded.
"""
from __future__ import annotations

import argparse

import boto3
from botocore.exceptions import ClientError

DATABASE = "cpg_lake"
LAYERS = {
    "silver": ["sales", "products"],
    "gold": ["fact_sales", "dim_product", "dim_store", "dim_date", "dim_promotion"],
}


def ensure_database(glue) -> None:
    try:
        glue.create_database(DatabaseInput={
            "Name": DATABASE,
            "Description": "CPG Data Engineering & Analytics Platform - medallion lake"})
        print(f"created database {DATABASE}")
    except ClientError as e:
        if e.response["Error"]["Code"] != "AlreadyExistsException":
            raise
        print(f"database {DATABASE} exists")


def ensure_crawler(glue, name: str, role_arn: str, paths: list[str], prefix: str) -> None:
    spec = {
        "Role": role_arn,
        "DatabaseName": DATABASE,
        "Targets": {"S3Targets": [{"Path": p} for p in paths]},
        "TablePrefix": prefix,
        # Only add new partitions/columns; never drop tables automatically.
        "SchemaChangePolicy": {"UpdateBehavior": "UPDATE_IN_DATABASE", "DeleteBehavior": "LOG"},
        "RecrawlPolicy": {"RecrawlBehavior": "CRAWL_NEW_FOLDERS_ONLY"},
    }
    try:
        glue.create_crawler(Name=name, **spec)
        print(f"created crawler {name}")
    except ClientError as e:
        if e.response["Error"]["Code"] != "AlreadyExistsException":
            raise
        glue.update_crawler(Name=name, **spec)
        print(f"updated crawler {name}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bucket", required=True)
    p.add_argument("--prefix", default="lake")
    p.add_argument("--role-arn", required=True)
    p.add_argument("--region", default=None)
    p.add_argument("--run", action="store_true", help="start the crawlers after creating them")
    a = p.parse_args()

    glue = boto3.client("glue", region_name=a.region)
    ensure_database(glue)
    for layer, tables in LAYERS.items():
        name = f"cpg-{layer}-crawler"
        paths = [f"s3://{a.bucket}/{a.prefix}/{layer}/{t}/" for t in tables]
        ensure_crawler(glue, name, a.role_arn, paths, prefix=f"{layer}_")
        if a.run:
            glue.start_crawler(Name=name)
            print(f"started {name}")


if __name__ == "__main__":
    main()
