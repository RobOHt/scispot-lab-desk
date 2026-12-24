#!/bin/sh
# Packs the Lambda code with its one library. boto3 is already on Lambda.
set -eu
cd "$(dirname "$0")/.."
rm -rf build/lambda
mkdir -p build/lambda
uv pip install -q --target build/lambda --python-platform aarch64-manylinux2014 --python-version 3.13 pika==1.3.2
cp -R backend/lab backend/handlers.py build/lambda/
find build/lambda -name __pycache__ -type d -prune -exec rm -rf {} +
