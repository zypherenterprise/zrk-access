import { prisma } from "@/lib/prisma";

const LABEL_TERMS: Record<string, string[]> = {
  knife: ["knife", "knives", "blade", "machete", "dagger", "cleaver"],
  firearm: ["gun", "guns", "firearm", "firearms", "pistol", "handgun", "revolver", "rifle", "shotgun"],
  weapon: ["weapon", "weapons"],
  fire: ["fire", "flame", "flames", "burning", "ablaze", "blaze"],
  smoke: ["smoke", "smoky", "smoke-filled", "smouldering", "smoldering"],
};

const TERM_TO_LABEL = new Map<string, string>();
for (const [label, terms] of Object.entries(LABEL_TERMS)) {
  for (const term of terms) TERM_TO_LABEL.set(term, label);
}

const DEFAULT_WATCH = Object.values(LABEL_TERMS).flat();
const DEFAULT_IGNORE = [
  "cigarette", "cigarettes", "smoking", "vape", "vaping",
  "phone", "mobile phone", "cell phone", "smartphone",
  "umbrella", "bottle", "cup", "fork", "spoon",
  "fireplace", "candle", "lighter", "campfire",
];
const LABEL_ORDER = ["fire", "smoke", "firearm", "knife", "weapon"];
const DETECTOR = ["fire", "smoke"];
const CLAUSE_SPLIT = /[,;:.!?]|\s+(?:and|but|while|whilst|although)\s+/i;
const MAX_TERMS = 64;
const MAX_TERM_CHARS = 40;

export type HazardFlag = { label: string; source: "detector" | "description"; term: string };

function normalizeTerms(terms: unknown, fallback: string[]): string[] {
  if (!Array.isArray(terms)) return fallback;
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of terms) {
    if (typeof item !== "string") continue;
    const term = item.trim().toLowerCase().split(/\s+/).join(" ");
    if (!term || term.length > MAX_TERM_CHARS || seen.has(term)) continue;
    seen.add(term);
    out.push(term);
    if (out.length >= MAX_TERMS) break;
  }
  return out;
}

function parseStored(raw: string | null | undefined, fallback: string[]): string[] {
  if (raw == null || raw === "") return fallback;
  try {
    return normalizeTerms(JSON.parse(raw), fallback);
  } catch {
    return fallback;
  }
}

export type HazardMatcher = {
  enabled: boolean;
  flagsFor(input: { caption?: string; names?: string[]; accessStatus?: string }): HazardFlag[];
};

function compile(enabled: boolean, watch: string[], ignore: string[]): HazardMatcher {
  const watchRes = watch.map((term) => ({
    term,
    rx: new RegExp(`\\b${term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "i"),
  }));
  const ignoreRe = ignore.length
    ? new RegExp(ignore.map((term) => `\\b${term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`).join("|"), "i")
    : null;

  return {
    enabled,
    flagsFor({ caption = "", names = [], accessStatus = "" }) {
      try {
        const flags: HazardFlag[] = [];
        const seen = new Set<string>();
        const detected = new Set(names.filter((n) => typeof n === "string").map((n) => n.trim().toLowerCase()));
        if (accessStatus.trim()) detected.add(accessStatus.trim().toLowerCase());
        for (const label of DETECTOR) {
          if (detected.has(label)) {
            flags.push({ label, source: "detector", term: "" });
            seen.add(label);
          }
        }
        if (enabled && caption.trim() && watchRes.length) {
          const parts = caption.split(CLAUSE_SPLIT).map((c) => c.trim()).filter(Boolean);
          const clauses = parts.length ? parts : [caption];
          const found = new Map<string, string>();
          for (const clause of clauses) {
            if (ignoreRe && ignoreRe.test(clause)) continue;
            for (const { term, rx } of watchRes) {
              rx.lastIndex = 0;
              if (rx.test(clause)) {
                const label = TERM_TO_LABEL.get(term) || term;
                if (!found.has(label)) found.set(label, term);
              }
            }
          }
          for (const [label, term] of found) {
            if (seen.has(label)) continue;
            flags.push({ label, source: "description", term });
            seen.add(label);
          }
        }
        flags.sort((a, b) => {
          const src = (a.source === "detector" ? 0 : 1) - (b.source === "detector" ? 0 : 1);
          if (src) return src;
          const ai = LABEL_ORDER.indexOf(a.label);
          const bi = LABEL_ORDER.indexOf(b.label);
          const ao = ai === -1 ? LABEL_ORDER.length : ai;
          const bo = bi === -1 ? LABEL_ORDER.length : bi;
          if (ao !== bo) return ao - bo;
          return a.label < b.label ? -1 : a.label > b.label ? 1 : 0;
        });
        return flags;
      } catch {
        return [];
      }
    },
  };
}

export async function currentMatcher(): Promise<HazardMatcher> {
  let enabledRaw: string | null = null;
  let watchRaw: string | null = null;
  let ignoreRaw: string | null = null;
  try {
    const rows = await prisma.system_settings.findMany({
      where: { key: { in: ["hazard_flagging_enabled", "hazard_watch", "hazard_ignore"] } },
    });
    for (const row of rows) {
      if (row.key === "hazard_flagging_enabled") enabledRaw = row.value;
      if (row.key === "hazard_watch") watchRaw = row.value;
      if (row.key === "hazard_ignore") ignoreRaw = row.value;
    }
  } catch {
    enabledRaw = null;
  }
  const enabled = enabledRaw == null || enabledRaw === ""
    ? true
    : ["1", "true", "yes"].includes(enabledRaw.trim().toLowerCase());
  return compile(enabled, parseStored(watchRaw, DEFAULT_WATCH), parseStored(ignoreRaw, DEFAULT_IGNORE));
}
