import type { Metadata } from "next";
import "./globals.css";
import { AppShell } from "@/components/AppShell";
import { StateScopeProvider } from "@/components/StateSelector";
import { OrganizationScopeProvider } from "@/components/OrganizationSelector";
import { THEME_STORAGE_KEY } from "@/lib/theme";

const themeBootScript = `(function(){try{var k=${JSON.stringify(THEME_STORAGE_KEY)};var t=localStorage.getItem(k);if(t==='dark')document.documentElement.classList.add('dark');else document.documentElement.classList.remove('dark');}catch(e){}})();`;

export const metadata: Metadata = {
  title: "Transit Gap Atlas",
  description:
    "Multi-state transit continuity, gap analysis, and energy planning.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className="min-h-screen bg-surface-base font-sans text-fg antialiased">
        <script dangerouslySetInnerHTML={{ __html: themeBootScript }} />
        <OrganizationScopeProvider>
          <StateScopeProvider>
            <AppShell>{children}</AppShell>
          </StateScopeProvider>
        </OrganizationScopeProvider>
      </body>
    </html>
  );
}
