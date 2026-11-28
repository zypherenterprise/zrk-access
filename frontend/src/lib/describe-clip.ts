/** Clip sentence. Mirrors backend/clip_description.py::describe_clip. */
const HAZARDS = new Set(["fire", "smoke"]);
const MAX_LISTED = 3;

function pretty(name: string): string {
  return name.replace(/_/g, " ").split(/\s+/).filter(Boolean).map((word) => word.slice(0, 1).toUpperCase() + word.slice(1)).join(" ");
}

function joinList(items: string[]): string {
  if (!items.length) return "";
  if (items.length === 1) return items[0];
  if (items.length > MAX_LISTED) {
    const others = items.length - MAX_LISTED;
    return `${items.slice(0, MAX_LISTED).join(", ")} and ${others} other${others === 1 ? "" : "s"}`;
  }
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

function plural(n: number, word: string): string {
  return n === 1 ? `${n} ${word}` : `${n} ${word}s`;
}

function where(gateLabel: string, cameraName: string): string {
  const gate = (gateLabel || "").trim();
  if (gate) return ` at ${gate}`;
  const cam = (cameraName || "").trim();
  if (cam) return ` on ${cam}`;
  return "";
}

export function describeClip(input: {
  names: string[];
  authorizedCount: number;
  unauthorizedCount: number;
  missingCount: number;
  gateLabel: string;
  cameraName: string;
}): string {
  const hazards: string[] = [];
  const known: string[] = [];
  for (const raw of input.names) {
    const n = (raw || "").trim();
    if (!n) continue;
    if (HAZARDS.has(n.toLowerCase())) hazards.push(n.toLowerCase());
    else if (n !== "Unknown") known.push(pretty(n));
  }
  const hazardList = [...new Set(hazards)].sort();
  const knownList = [...new Set(known)].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
  const clauses: string[] = [];
  const place = () => (clauses.length ? "" : where(input.gateLabel, input.cameraName));
  const also = () => (clauses.length ? "also " : "");

  if (hazardList.length) clauses.push(`${joinList(hazardList)} detected${place()}`);
  if (knownList.length) {
    const who = joinList(knownList);
    const verb = knownList.length === 1 ? "was" : "were";
    if (input.unauthorizedCount && input.authorizedCount) {
      clauses.push(`${who} ${verb} seen${place()}, with ${plural(input.unauthorizedCount, "zone violation")}`);
    } else if (input.unauthorizedCount) {
      clauses.push(`${who} ${verb} refused entry${place()} - not cleared for this zone`);
    } else {
      clauses.push(`${who} ${verb} granted access${place()}`);
    }
  }
  if (input.missingCount === 1) clauses.push(`an unrecognized person was ${also()}seen${place()}`);
  else if (input.missingCount > 1) {
    clauses.push(`${input.missingCount} unrecognized detections were ${also()}recorded${place()}`);
  }
  if (!clauses.length) clauses.push(`motion recorded${place()}`);
  return clauses.map((clause) => clause.slice(0, 1).toUpperCase() + clause.slice(1)).join(". ") + ".";
}
