import type { Metadata, Viewport } from "next";

import { AppProvider } from "@/components/app-context";
import { AppShell } from "@/components/shell";
import "./globals.css";

export const metadata: Metadata = {
  title: {
    default: "RankSEO",
    template: "%s · RankSEO",
  },
  description:
    "Evidence-driven organic growth intelligence. RankSEO explains why each optimisation opportunity exists, using your own Search Console data.",
  robots: { index: false, follow: false },
  applicationName: "RankSEO",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#fbfbfc" },
    { media: "(prefers-color-scheme: dark)", color: "#0c0e12" },
  ],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en-GB">
      <body>
        <AppProvider>
          <AppShell>{children}</AppShell>
        </AppProvider>
      </body>
    </html>
  );
}
