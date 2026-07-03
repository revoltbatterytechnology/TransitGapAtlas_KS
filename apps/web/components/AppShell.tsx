"use client";

import type { Route } from "next";
import Link from "next/link";
import { usePathname } from "next/navigation";
import clsx from "clsx";
import { HealthBadge } from "@/components/HealthBadge";
import { OrganizationSelector } from "@/components/OrganizationSelector";
import { StateSelector } from "@/components/StateSelector";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";

const nav = [
  { href: "/", label: "Overview" },
  { href: "/gap-analysis", label: "Gap Analysis" },
  { href: "/energy", label: "Energy" },
  { href: "/ai-insights", label: "AI Insights" },
  { href: "/about", label: "About" },
  { href: "/settings", label: "Settings" },
] as const;

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();

  return (
    <div className="flex min-h-screen flex-col bg-surface-base text-fg">
      <header className="border-b border-surface-border bg-surface-raised">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-5 py-4">
          <div className="flex flex-wrap items-center gap-8">
            <Link href="/" className="group flex flex-col leading-tight">
              <span className="text-xs font-semibold uppercase tracking-[0.2em] text-fg-muted">
                Transit
              </span>
              <span className="text-lg font-semibold tracking-tight text-fg-secondary group-hover:text-accent-muted">
                Gap Atlas
              </span>
            </Link>
            <nav className="flex flex-wrap gap-1">
              {nav.map(({ href, label }) => {
                const active =
                  href === "/"
                    ? pathname === "/"
                    : pathname === href || pathname.startsWith(`${href}/`);
                return (
                  <Link
                    key={href}
                    href={href as Route}
                    className={clsx(
                      "rounded-md px-3 py-2 text-sm font-medium transition-colors",
                      active
                        ? "bg-surface-border/50 text-fg"
                        : "text-fg-muted hover:bg-surface-border/40 hover:text-fg-soft",
                    )}
                  >
                    {label}
                  </Link>
                );
              })}
            </nav>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <OrganizationSelector />
            <StateSelector />
            <ThemeSwitcher />
            <HealthBadge />
            <span className="hidden text-xs text-fg-muted lg:inline">PoC</span>
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-7xl flex-1 px-5 py-8">{children}</main>
      <footer className="border-t border-surface-border py-4 text-center text-xs text-fg-muted">
        In partnership with{" "}
        <a
          href="https://www.nlr.gov/"
          target="_blank"
          rel="noopener noreferrer"
          className="underline text-fg-soft hover:text-fg-default"
        >
          National Laboratory of the Rockies
        </a>
      </footer>
    </div>
  );
}
