import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        background:  "hsl(var(--background) / <alpha-value>)",
        foreground:  "hsl(var(--foreground) / <alpha-value>)",
        muted:       "hsl(var(--muted) / <alpha-value>)",
        border:      "hsl(var(--border) / <alpha-value>)",
        card:        "hsl(var(--card) / <alpha-value>)",
        accent:      "hsl(var(--accent) / <alpha-value>)",
        primary: {
          DEFAULT:    "hsl(var(--primary) / <alpha-value>)",
          light:      "hsl(var(--primary-light) / <alpha-value>)",
          foreground: "hsl(var(--primary-foreground) / <alpha-value>)",
        },
        success:     "hsl(var(--success) / <alpha-value>)",
        destructive: "hsl(var(--destructive) / <alpha-value>)",
        warning:     "hsl(var(--warning) / <alpha-value>)",
        ring:        "hsl(var(--ring) / <alpha-value>)",
      },
      fontFamily: {
        sans: ["var(--font-inter)", "system-ui", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Consolas", "monospace"],
      },
      borderRadius: {
        sm:  "4px",
        md:  "6px",
        lg:  "8px",
        xl:  "8px",
        "2xl": "8px",
      },
      boxShadow: {
        card: "0 1px 2px rgba(16,24,40,0.04), 0 1px 3px rgba(16,24,40,0.06), 0 4px 8px rgba(16,24,40,0.04)",
        "card-hover": "0 2px 4px rgba(16,24,40,0.06), 0 4px 8px rgba(16,24,40,0.08), 0 8px 16px rgba(16,24,40,0.06)",
      },
      animation: {
        "fade-in":     "fade-in 0.25s ease-out",
        "slide-up":    "slide-up 0.25s ease-out",
        "overlay-in":  "overlay-in 0.2s ease-out",
        "overlay-out": "overlay-out 0.15s ease-in",
        "content-in":  "content-in 0.2s ease-out",
        "content-out": "content-out 0.15s ease-in",
      },
      keyframes: {
        pulse: {
          "0%, 100%": { opacity: "1" },
          "50%":      { opacity: "0.35" },
        },
        "fade-in": {
          from: { opacity: "0" },
          to:   { opacity: "1" },
        },
        "slide-up": {
          from: { opacity: "0", transform: "translateY(8px)" },
          to:   { opacity: "1", transform: "translateY(0)" },
        },
        "overlay-in":  { from: { opacity: "0" }, to: { opacity: "1" } },
        "overlay-out": { from: { opacity: "1" }, to: { opacity: "0" } },
        "content-in": {
          from: { opacity: "0", transform: "translate(-50%, -48%) scale(0.97)" },
          to:   { opacity: "1", transform: "translate(-50%, -50%) scale(1)" },
        },
        "content-out": {
          from: { opacity: "1", transform: "translate(-50%, -50%) scale(1)" },
          to:   { opacity: "0", transform: "translate(-50%, -48%) scale(0.97)" },
        },
      },
    },
  },
  plugins: [],
};

export default config;
