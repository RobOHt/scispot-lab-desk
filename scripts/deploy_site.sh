#!/bin/sh
# Builds the website and puts it live. Needs AWS_PROFILE.
set -eu
cd "$(dirname "$0")/../web"
npx tsc --noEmit
npx vitest run --silent >/dev/null
npx next build >/dev/null
bucket=$(cd ../infra && tofu output -raw site_bucket)
aws s3 sync out/_next "s3://$bucket/_next" --quiet --cache-control "public,max-age=31536000,immutable"
aws s3 sync out "s3://$bucket" --quiet --exclude "_next/*" --cache-control "no-cache"
aws cloudfront create-invalidation --distribution-id "$(cd ../infra && tofu output -raw distribution)" --paths "/*" --query Invalidation.Status --output text
