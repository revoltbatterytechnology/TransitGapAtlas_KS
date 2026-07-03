"use client";

import { useLayoutEffect, useState } from "react";
import clsx from "clsx";
import {
  THEME_STORAGE_KEY,
  applyTheme,
  type ThemeMode,
} from "@/lib/theme";

function resolvedMode(): ThemeMode {
  return document.documentElement.classList.contains("dark") ? "dark" : "light";
}

export function ThemeSwitcher() {
  const [mode, setMode] = useState<ThemeMode>("light");

  useLayoutEffect(() => {
    setMode(resolvedMode());
    const observer = new MutationObserver(() => setMode(resolvedMode()));
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["class"],
    });
    const onStorage = (e: StorageEvent) => {
      if (e.key !== THEME_STORAGE_KEY) return;
      const next =
        e.newValue === "dark" || e.newValue === "light"
          ? e.newValue
          : "light";
      applyTheme(next);
      setMode(resolvedMode());
    };
    window.addEventListener("storage", onStorage);
    return () => {
      observer.disconnect();
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  const toggle = () => {
    const next: ThemeMode = mode === "dark" ? "light" : "dark";
    applyTheme(next);
    setMode(next);
  };

  return (
    <button
      type="button"
      onClick={toggle}
      className={clsx(
        "inline-flex h-9 items-center gap-2 rounded-md border px-3 text-xs font-medium transition-colors",
        "border-surface-border bg-surface-raised text-fg-soft hover:bg-surface-border/50 hover:text-fg",
      )}
      aria-label={mode === "dark" ? "Switch to light theme" : "Switch to dark theme"}
      title={mode === "dark" ? "Light theme" : "Dark theme"}
    >
      {mode === "dark" ? (
        <>
          <SunIcon className="h-4 w-4 shrink-0 text-amber-400" aria-hidden />
          <span className="hidden sm:inline">Light</span>
        </>
      ) : (
        <>
          <MoonIcon className="h-4 w-4 shrink-0 text-emerald-600" aria-hidden />
          <span className="hidden sm:inline">Dark</span>
        </>
      )}
    </button>
  );
}

function SunIcon({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" />
    </svg>
  );
}

function MoonIcon({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
    </svg>
  );
}
