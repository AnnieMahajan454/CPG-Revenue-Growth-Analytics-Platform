#!/usr/bin/env bash
# Package the pipeline for AWS Glue and (optionally) upload it.
#   ./aws/package_glue_job.sh                 # build aws/build/cpg_pipeline.zip
#   ./aws/package_glue_job.sh my-cpg-lake     # build + upload to s3://my-cpg-lake/artifacts/
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p aws/build
rm -f aws/build/cpg_pipeline.zip
# pipeline/ (ETL code), src/features.py (re-used brand/size parsing), config/ (rules)
zip -qr aws/build/cpg_pipeline.zip pipeline src/__init__.py src/features.py config \
    -x '*/__pycache__/*'
echo "built aws/build/cpg_pipeline.zip"

if [[ $# -ge 1 ]]; then
  BUCKET="$1"
  aws s3 cp aws/build/cpg_pipeline.zip "s3://${BUCKET}/artifacts/cpg_pipeline.zip"
  aws s3 cp aws/glue/glue_pipeline_job.py "s3://${BUCKET}/artifacts/glue_pipeline_job.py"
  echo "uploaded to s3://${BUCKET}/artifacts/"
fi
