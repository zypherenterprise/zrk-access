"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
/**
 * Settings > AI Descriptions, the master switch for clip captioning.
 *
 * THE SWITCH CANNOT BE AN ENV VAR, which is why this screen exists. Whether
 * captioning can safely run depends on two things that are only knowable at
 * runtime: is Ollama answering, and is the model pulled. A process that decided
 * this at import time would either refuse to caption on a perfectly healthy
 * system, or claim to be enabled while every clip silently failed.
 *
 * So the toggle is stored in the database and **gated on a live probe**: it
 * cannot be switched on until the backend has confirmed the model responds. The
 * third fact. GPU or CPU, is reported but deliberately NOT a gate: CPU works,
 * it is just slow, and refusing to run there would be the tool overruling the
 * operator about their own hardware.
 */

import { useCallback, useEffect, useState } from "react";
import {
  RefreshCw, Sparkles, CheckCircle2, XCircle, HelpCircle, Cpu, Zap, AlertTriangle,
  X, Plus, RotateCcw, ShieldAlert, Flame,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { API_BASE as API } from "@/lib/api";

interface CaptionRuntime {
  loaded:      boolean;
  processor:   "gpu" | "cpu" | "partial" | "unknown";
  gpu_percent: number;
  size:        number;
  size_vram:   number;
  detail:      string;
}

interface CaptionStatus {
  enabled:       boolean;
  url:           string;
  model:         string;
  reachable:     boolean;
  service_up:    boolean;
  model_present: boolean;
  can_enable:    boolean;
  detail:        string;
  pending:       number;
  captioned:     number;
  failed:        number;
  last_ms:       number;
  last_error:    string;
  runtime:       CaptionRuntime;
}

const gb = (n: number) => `${(n / 1e9).toFixed(2)} GB`;

/**
 * Tri-state, not a boolean. "unknown" exists because the model check is only
 * meaningful once the service answers: with Ollama unreachable we know nothing
 * about what is or is not pulled, and rendering that as a red "Not installed , 
 * run ollama pull" sends the operator to fix the wrong thing.
 */
function Check({
  state, label, detail,
}: { state: "ok" | "bad" | "unknown"; label: string; detail: string }) {
  return (
    <div className="flex items-start gap-2.5">
      {state === "ok"
        ? <CheckCircle2 size={16} className="mt-0.5 shrink-0 text-success" />
        : state === "bad"
        ? <XCircle size={16} className="mt-0.5 shrink-0 text-destructive" />
        : <HelpCircle size={16} className="mt-0.5 shrink-0 text-muted" />}
      <div className="min-w-0">
        <p className={`text-sm font-medium ${state === "unknown" ? "text-muted" : "text-foreground"}`}>
          {label}
        </p>
        <p className="text-xs text-muted mt-0.5 break-words">{detail}</p>
      </div>
    </div>
  );
}

function ProcessorRow({ rt }: { rt: CaptionRuntime }) {
  if (!rt.loaded) {
    return (
      <div className="flex items-start gap-2.5">
        <Cpu size={16} className="mt-0.5 shrink-0 text-muted" />
        <div>
          <p className="text-sm font-medium text-foreground">Processor, not yet known</p>
          <p className="text-xs text-muted mt-0.5">
            Ollama chooses GPU or CPU when the model first loads, so this stays unknown
            until then. Use <span className="font-medium">Detect hardware</span> below.
          </p>
        </div>
      </div>
    );
  }
  const onGpu = rt.processor === "gpu";
  const partial = rt.processor === "partial";
  return (
    <div className="flex items-start gap-2.5">
      {onGpu
        ? <Zap size={16} className="mt-0.5 shrink-0 text-success" />
        : <Cpu size={16} className={`mt-0.5 shrink-0 ${partial ? "text-warning" : "text-warning"}`} />}
      <div className="min-w-0">
        <p className="text-sm font-medium text-foreground">
          {onGpu ? "Running on the GPU" : partial ? `Split, ${rt.gpu_percent}% on the GPU` : "Running on the CPU"}
        </p>
        <p className="text-xs text-muted mt-0.5">
          {gb(rt.size_vram)} of {gb(rt.size)} in video memory.
          {!onGpu && " Captions still work, but expect seconds rather than under a second, and the model competes with face recognition for CPU."}
        </p>
      </div>
    </div>
  );
}

interface HazardSettings {
  enabled:        boolean;
  watch:          string[];
  ignore:         string[];
  default_watch:  string[];
  default_ignore: string[];
  max_terms:      number;
  max_term_chars: number;
}

/** Chip list + "add a word" field. Terms are lowercased here as well as on the
 *  server, a term stored with stray casing simply never matches, which reads
 *  as a broken feature rather than as a typo. */
function TagInput({
  terms, onChange, placeholder, tone, max, maxChars, disabled,
}: {
  terms: string[];
  onChange: (next: string[]) => void;
  placeholder: string;
  tone: "watch" | "ignore";
  max: number;
  maxChars: number;
  disabled?: boolean;
}) {
  const [draft, setDraft] = useState("");

  function add(raw: string) {
    // Comma-separated paste is the common way people fill one of these.
    const parts = raw.split(",").map((t) => t.trim().toLowerCase()).filter(Boolean);
    const next = [...terms];
    for (const p of parts) {
      if (p.length > maxChars || next.includes(p) || next.length >= max) continue;
      next.push(p);
    }
    if (next.length !== terms.length) onChange(next);
    setDraft("");
  }

  const chip = tone === "watch"
    ? "border-destructive/30 bg-destructive/10 text-destructive"
    : "border-border bg-accent text-muted";

  return (
    <div className={`rounded-md border border-border p-2 space-y-2 ${disabled ? "opacity-50" : ""}`}>
      <div className="flex flex-wrap gap-1.5">
        {terms.length === 0 && (
          <span className="text-xs text-muted italic px-1 py-0.5">No words, nothing will match.</span>
        )}
        {terms.map((t) => (
          <span
            key={t}
            className={`inline-flex items-center gap-1 rounded-full border text-[11px] font-medium pl-2 pr-1 py-0.5 ${chip}`}
          >
            {t}
            <button
              type="button"
              disabled={disabled}
              onClick={() => onChange(terms.filter((x) => x !== t))}
              aria-label={`Remove ${t}`}
              className="rounded-full hover:bg-black/10 dark:hover:bg-white/10 p-0.5 disabled:cursor-not-allowed"
            >
              <X size={10} />
            </button>
          </span>
        ))}
      </div>
      <div className="flex gap-1.5">
        <input
          value={draft}
          disabled={disabled || terms.length >= max}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(draft); }
          }}
          placeholder={terms.length >= max ? `Limit of ${max} words reached` : placeholder}
          className="flex-1 min-w-0 rounded border border-border bg-background px-2 py-1 text-xs text-foreground placeholder:text-muted/70 focus:outline-none focus:ring-1 focus:ring-primary/40 disabled:cursor-not-allowed"
        />
        <Button
          type="button" variant="outline" size="sm"
          disabled={disabled || !draft.trim() || terms.length >= max}
          onClick={() => add(draft)}
          className="gap-1 shrink-0"
        >
          <Plus size={12} /> Add
        </Button>
      </div>
    </div>
  );
}

/**
 * Settings ▸ AI Descriptions ▸ Flag dangerous items.
 *
 * These lists drive a MATCHER over the generated description, they do not
 * change the question put to the model. That is deliberate and load-bearing:
 * the caption prompt is calibrated, and a prompt that presupposes a thing makes
 * this model invent it (measured, see backend/vlm_client.py). A watch list
 * spliced into the prompt would let someone manufacture "a man holding a knife"
 * onto a security record by typing a word into this box.
 */
function HazardCard({ captionEnabled }: { captionEnabled: boolean }) {
  const [hz, setHz]         = useState<HazardSettings | null>(null);
  const [watch, setWatch]   = useState<string[]>([]);
  const [ignore, setIgnore] = useState<string[]>([]);
  const [enabled, setEnabled] = useState(true);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving]   = useState(false);
  const [saved, setSaved]     = useState(false);
  const [error, setError]     = useState("");

  const apply = useCallback((d: HazardSettings) => {
    setHz(d); setWatch(d.watch); setIgnore(d.ignore); setEnabled(d.enabled);
  }, []);

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/caption/hazards`, { credentials: "include" });
      if (r.ok) apply(await r.json());
    } catch {}
    finally { setLoading(false); }
  }, [apply]);

  useEffect(() => { load(); }, [load]);

  const dirty = !!hz && (
    enabled !== hz.enabled ||
    watch.join(" ")  !== hz.watch.join(" ") ||
    ignore.join(" ") !== hz.ignore.join(" ")
  );

  async function save() {
    setSaving(true); setError(""); setSaved(false);
    try {
      const r = await fetch(`${API}/api/caption/hazards`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ enabled, watch, ignore }),
      });
      const data = await r.json().catch(() => null);
      if (!r.ok) setError(data?.detail || "Could not save.");
      else if (data) { apply(data); setSaved(true); setTimeout(() => setSaved(false), 2500); }
    } catch {
      setError("Could not reach the backend.");
    } finally { setSaving(false); }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Flag dangerous items</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <p className="text-sm font-medium text-foreground flex items-center gap-1.5">
              <ShieldAlert size={14} className="text-muted" />
              {enabled ? "On" : "Off"}
            </p>
            <p className="text-xs text-muted mt-1">
              Raises a marker on clips whose AI description mentions one of the words below,
              so they stand out on the dashboard and in Access Logs.
            </p>
          </div>
          <button
            type="button" role="switch" aria-checked={enabled}
            aria-label="Enable hazard flagging"
            disabled={loading || saving}
            onClick={() => setEnabled(!enabled)}
            className={`relative shrink-0 h-6 w-11 rounded-full transition-colors disabled:opacity-40 disabled:cursor-not-allowed ${
              enabled ? "bg-success" : "bg-border"
            }`}
          >
            <span className={`absolute top-0.5 left-0.5 h-5 w-5 rounded-full bg-white shadow transition-transform ${
              enabled ? "translate-x-5" : ""
            }`} />
          </button>
        </div>

        {loading ? (
          <p className="text-sm text-muted flex items-center gap-2">
            <ZrkLoader size={14} /> Loading…
          </p>
        ) : !hz ? (
          <p className="text-sm text-destructive">Could not read the flagging settings.</p>
        ) : (
          <>
            {!captionEnabled && (
              <p className="text-xs text-warning flex items-start gap-1.5 border-t border-border pt-3">
                <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                AI descriptions are switched off above, so nothing is being generated for
                these words to match. Confirmed fire and smoke detections are still flagged.
              </p>
            )}

            <div className="border-t border-border pt-3 space-y-2">
              <div>
                <p className="text-sm font-medium text-foreground">Flag these words</p>
                <p className="text-xs text-muted mt-0.5">
                  Matched as whole words, so “knife” will not fire on “jackknife”. Related
                  words are grouped, “pistol” and “handgun” both show as one Firearm marker.
                </p>
              </div>
              <TagInput
                terms={watch} onChange={setWatch} tone="watch"
                placeholder="Add a word, e.g. crowbar"
                max={hz.max_terms} maxChars={hz.max_term_chars} disabled={saving}
              />
            </div>

            <div className="space-y-2">
              <div>
                <p className="text-sm font-medium text-foreground">Never flag when these appear</p>
                <p className="text-xs text-muted mt-0.5">
                  Cancels a match in the same part of the sentence, so “smoke from a cigarette”
                  stays quiet while “a phone and a knife” still flags the knife. This is the
                  main defence against a model that mistakes ordinary objects, it has already
                  reported a cigarette in an empty hand on this system.
                </p>
              </div>
              <TagInput
                terms={ignore} onChange={setIgnore} tone="ignore"
                placeholder="Add a word, e.g. torch"
                max={hz.max_terms} maxChars={hz.max_term_chars} disabled={saving}
              />
            </div>

            <div className="rounded-md border border-border bg-accent/40 p-3 space-y-1.5">
              <p className="text-xs font-medium text-foreground flex items-center gap-1.5">
                <Flame size={13} className="text-muted" /> About fire and smoke
              </p>
              <p className="text-[11px] leading-relaxed text-muted">
                Fire and smoke are only <span className="font-medium">detected</span> while
                Detection Mode is set to Fire &amp; Smoke. In Face Recognition mode these words
                are matched from the AI description only, a weak hint on clips that were
                recorded for another reason, not fire monitoring. A fire in an empty corridor
                records no clip and so raises nothing.{" "}
                <span className="font-medium text-foreground">
                  Neither mode replaces certified smoke detectors.
                </span>
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3">
              <Button size="sm" onClick={save} disabled={!dirty || saving} className="gap-1.5">
                {saving ? <ZrkLoader size={13} /> : null}
                {saving ? "Saving…" : "Save"}
              </Button>
              <Button
                variant="outline" size="sm" disabled={saving}
                onClick={() => { setWatch(hz.default_watch); setIgnore(hz.default_ignore); }}
                className="gap-1.5"
              >
                <RotateCcw size={13} /> Reset to defaults
              </Button>
              {saved && (
                <span className="text-xs text-success flex items-center gap-1">
                  <CheckCircle2 size={13} /> Saved, existing clips are re-checked immediately.
                </span>
              )}
              {error && (
                <span className="text-xs text-destructive flex items-center gap-1">
                  <AlertTriangle size={13} /> {error}
                </span>
              )}
            </div>

            <p className="text-xs text-muted border-t border-border pt-3">
              Changing these lists never re-runs the model. Descriptions already written are
              re-checked against the new words the next time a page loads, so a change applies
              to past clips as well as future ones. A marker means a word was{" "}
              <span className="font-medium">mentioned</span>, not that a weapon was present , 
              open the clip and look.
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}

export function CaptionSection() {
  const [st, setSt]           = useState<CaptionStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy]       = useState(false);
  const [probing, setProbing] = useState(false);
  const [error, setError]     = useState("");

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/caption/status`, { credentials: "include" });
      if (r.ok) setSt(await r.json());
    } catch {}
    finally { setLoading(false); }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function toggle(next: boolean) {
    setBusy(true);
    setError("");
    try {
      const r = await fetch(`${API}/api/caption/enabled`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ enabled: next }),
      });
      const data = await r.json().catch(() => null);
      if (!r.ok) {
        // The backend refuses to enable against an unavailable model; surface
        // its reason rather than a generic failure, since the reason IS the
        // fix (start Ollama / pull the model).
        setError(data?.detail || "Could not change the setting.");
        await load();
      } else if (data) {
        setSt(data);
      }
    } catch {
      setError("Could not reach the backend.");
    } finally {
      setBusy(false);
    }
  }

  async function probe() {
    setProbing(true);
    setError("");
    try {
      const r = await fetch(`${API}/api/caption/probe`, {
        method: "POST", credentials: "include",
      });
      const data = await r.json().catch(() => null);
      if (r.ok && data) {
        setSt(data);
        if (!data.probe_ok) setError(data.probe_detail || "Could not load the model.");
      } else {
        setError(data?.detail || "Could not load the model.");
      }
    } catch {
      setError("Could not reach the backend.");
    } finally {
      setProbing(false);
    }
  }

  const ready = !!st?.can_enable;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-foreground">AI Descriptions</h2>
          <p className="text-sm text-muted mt-0.5">
            An extra sentence on each event clip describing what the camera saw, clothing,
            bags, how many people. Generated locally; nothing leaves this machine.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => { setLoading(true); load(); }} className="gap-1.5">
          <RefreshCw size={13} /> Refresh
        </Button>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Status</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          {loading ? (
            <p className="text-sm text-muted flex items-center gap-2">
              <ZrkLoader size={14} /> Checking…
            </p>
          ) : !st ? (
            <p className="text-sm text-destructive">Could not read caption status.</p>
          ) : (
            <>
              <div className="space-y-3">
                <Check
                  state={st.service_up ? "ok" : "bad"}
                  label="Ollama service"
                  detail={st.service_up
                    ? `Reachable at ${st.url}`
                    : `Not reachable at ${st.url}. Ollama must be running AND listening on an ` +
                      `address this backend can reach, if the backend runs in Docker, an Ollama ` +
                      `bound to 127.0.0.1 is not reachable from inside the container ` +
                      `(set OLLAMA_HOST=0.0.0.0:11434).`}
                />
                <Check
                  state={!st.service_up ? "unknown" : st.model_present ? "ok" : "bad"}
                  label={`Model, ${st.model}`}
                  detail={!st.service_up
                    ? "Unknown, can't check which models are installed until the service responds."
                    : st.model_present
                    ? "Pulled and ready."
                    : `Not installed. Run: ollama pull ${st.model} on the machine running ` +
                      `Ollama. (Any user may run it, the pull is a request to the daemon, ` +
                      `which stores the model in its own directory.)`}
                />
                <ProcessorRow rt={st.runtime} />
              </div>

              <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={probe}
                  disabled={probing || !st.model_present}
                  className="gap-1.5"
                >
                  {probing ? <ZrkLoader size={13} /> : <Cpu size={13} />}
                  {probing ? "Loading model…" : "Detect hardware"}
                </Button>
                <p className="text-xs text-muted">
                  Loads the model once so GPU or CPU can be reported. No clip is captioned.
                </p>
              </div>

              {error && (
                <p className="text-xs text-destructive flex items-start gap-1.5">
                  <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                  {error}
                </p>
              )}
            </>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Generate descriptions</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-sm font-medium text-foreground flex items-center gap-1.5">
                <Sparkles size={14} className="text-muted" />
                {st?.enabled ? "On" : "Off"}
              </p>
              <p className="text-xs text-muted mt-1">
                {st?.enabled
                  ? "New clips get a description shortly after they are recorded."
                  : "Clips recorded while this is off are marked as having no description, and are not queued if you switch it back on."}
              </p>
            </div>

            {/* Deliberately a plain switch, not a form to submit: the backend
                is the authority and returns the new state, which is what we
                render. */}
            <button
              type="button"
              role="switch"
              aria-checked={!!st?.enabled}
              aria-label="Enable AI descriptions"
              disabled={busy || loading || (!st?.enabled && !ready)}
              onClick={() => toggle(!st?.enabled)}
              className={`relative shrink-0 h-6 w-11 rounded-full transition-colors disabled:opacity-40 disabled:cursor-not-allowed ${
                st?.enabled ? "bg-success" : "bg-border"
              }`}
            >
              <span
                className={`absolute top-0.5 left-0.5 h-5 w-5 rounded-full bg-white shadow transition-transform ${
                  st?.enabled ? "translate-x-5" : ""
                }`}
              />
            </button>
          </div>

          {!ready && !st?.enabled && !loading && (
            <p className="text-xs text-warning flex items-start gap-1.5 border-t border-border pt-3">
              <AlertTriangle size={13} className="mt-0.5 shrink-0" />
              Cannot be switched on until the checks above pass, otherwise every clip
              would fail silently.
            </p>
          )}

          {st && (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 border-t border-border pt-3">
              <div>
                <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Waiting</p>
                <p className="font-mono text-foreground mt-0.5">{st.pending}</p>
              </div>
              <div>
                <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Described</p>
                <p className="font-mono text-foreground mt-0.5">{st.captioned}</p>
              </div>
              <div>
                <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Failed</p>
                <p className="font-mono text-foreground mt-0.5">{st.failed}</p>
              </div>
              <div>
                <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Last took</p>
                <p className="font-mono text-foreground mt-0.5">
                  {st.last_ms ? `${(st.last_ms / 1000).toFixed(1)}s` : "-"}
                </p>
              </div>
            </div>
          )}

          <p className="text-xs text-muted border-t border-border pt-3">
            Descriptions appear under each clip on the Access Logs page, marked with a
            sparkle. They describe appearance only, never who someone is or whether they
            were allowed in, both of which the system already knows for certain. Treat them
            as a search aid, not as a record.
          </p>
        </CardContent>
      </Card>

      <HazardCard captionEnabled={!!st?.enabled} />
    </div>
  );
}
