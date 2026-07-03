import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        surface: {
          base: "var(--surface-base)",
          raised: "var(--surface-raised)",
          input: "var(--surface-input)",
          border: "var(--surface-border)",
        },
        fg: {
          display: "var(--fg-display)",
          DEFAULT: "var(--fg-default)",
          secondary: "var(--fg-secondary)",
          soft: "var(--fg-soft)",
          muted: "var(--fg-muted)",
          subtle: "var(--fg-subtle)",
          dim: "var(--fg-dim)",
        },
        accent: {
          DEFAULT: "#15803d",
          muted: "#22c55e",
          dim: "#e1e6e3",
        },
      },
      fontFamily: {
        sans: ["ui-sans-serif", "system-ui", "Inter", "sans-serif"],
      },
      keyframes: {
        "fade-slide-in": {
          from: { opacity: "0", transform: "translateY(-6px)" },
          to: { opacity: "1", transform: "translateY(0)" },
        },
      },
      animation: {
        "fade-slide-in": "fade-slide-in 0.22s ease-out both",
      },
    },
  },
  plugins: [],
};

export default config;
