import type { NextConfig } from 'next';

const nextConfig: NextConfig = {
  output: 'standalone',
  // The workspace is never framed, so no other page can overlay its controls.
  // vinext's '/:path*' does not match the root, so it is listed on its own.
  async headers() {
    const headers = [
      { key: 'Content-Security-Policy', value: "frame-ancestors 'none'" },
      { key: 'X-Frame-Options', value: 'DENY' },
    ];
    return [
      { source: '/', headers },
      { source: '/:path*', headers },
    ];
  },
};

export default nextConfig;
