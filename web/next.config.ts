import type { NextConfig } from 'next'

// Plain files, served from S3 through CloudFront. The API is on the same address, under /api.
const config: NextConfig = { output: 'export', reactStrictMode: true }
export default config
