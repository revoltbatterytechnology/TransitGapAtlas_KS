export const THEME_STORAGE_KEY = "ks-transit-theme";

export type ThemeMode = "light" | "dark";

export function applyTheme(mode: ThemeMode) {
  const root = document.documentElement;
  if (mode === "dark") root.classList.add("dark");
  else root.classList.remove("dark");
  try {
    localStorage.setItem(THEME_STORAGE_KEY, mode);
  } catch {}
}
