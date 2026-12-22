import type { Metadata, Viewport } from 'next';
import { ProductNameProvider } from '@/components/product-name';
import { appName } from '@/lib/auth-runtime';
import './fonts.css';
import './globals.css';
export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
  viewportFit: 'cover',
  interactiveWidget: 'resizes-content',
  themeColor: '#0E1114',
};
// MODEL_DECK_NAME is a runtime setting, so every page renders on request.
export const dynamic = 'force-dynamic';
export function generateMetadata(): Metadata {
  return {
    title: appName(),
    description:
      'Your private workspace for local models, live requests, and conversations.',
    robots: { index: false, follow: false },
    applicationName: appName(),
    icons: {
      icon: [
        { url: '/favicon.svg?v=model-deck', type: 'image/svg+xml' },
        { url: '/favicon.ico?v=model-deck', sizes: '16x16 32x32 48x48' },
      ],
      apple: [{ url: '/apple-touch-icon.png?v=model-deck', sizes: '180x180' }],
    },
  };
}
export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className="dark">
      <body>
        <ProductNameProvider name={appName()}>{children}</ProductNameProvider>
      </body>
    </html>
  );
}
