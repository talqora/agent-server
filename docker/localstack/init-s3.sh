#!/bin/sh
# LocalStack ready 钩子:创建 Agent 原始文档开发桶(私有,不做匿名公开读)。
set -eu

BUCKET="${DOCUMENT_S3_BUCKET:-agent-documents}"
REGION="${DOCUMENT_S3_REGION:-us-east-1}"

echo "[init-s3] waiting for s3 ..."
until awslocal s3api list-buckets >/dev/null 2>&1; do sleep 1; done

awslocal s3api create-bucket --bucket "$BUCKET" --region "$REGION" >/dev/null 2>&1 || true

echo "[init-s3] bucket ready: ${BUCKET}"
