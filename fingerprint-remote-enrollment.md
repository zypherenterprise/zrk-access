# Remote fingerprint enrollment

**Status: SUPERSEDED (2026-09-24) — product path is on-device enroll + auto harvest.**

ZRK Access no longer starts fingerprint enrollment from the dashboard
(`RemoteFingerprintPanel` removed; `agents/zk-lan` deleted). Operators enroll
fingerprint and ZK face **on the SpeedFace reader**. The in-process device
worker harvests FP over TCP 4370 and Type=9 faces via ADMS Push biodata, then
pushes templates to every reader in the person's zones.

Camera ArcFace enrollment is a **separate** page: `/employees/enroll`.

`backend/hrm/enroll.py` STARTENROLL and `scripts/test_zk_enroll.py` remain for
lab verification only — not the product UI. Sections below document the old
Option B / agent design for history; do not implement them.

---

# Archive — original Option B plan (dashboard-started STARTENROLL)

**Historical status: IMPLEMENTED briefly in-process — STARTENROLL on SpeedFace-V5L is still a hardware risk.**
This was "Option B" of the
three fingerprint-enrollment approaches (`docs/fingerprint-enrollment-options.html`); the desk
USB-scanner approach ("Option C") is `docs/fingerprint-desk-enrollment.md`.

## 0. Handoff — how to refine this document

This plan was drafted from a read of the codebase plus the published docs and type definitions
of `zklib-ng`; **no part of it has been run against a real reader.** Option B depends far more
on the LAN agent and on reader firmware behaviour than Option C does — the entire capture
happens *through* the agent, on the device, in real time — so the engineer who owns
`agents/zk-lan` should treat §6.2 and §4 as theirs to rewrite, not just review.

### 0.1 Ownership

| Area | Owner | Sections |
|---|---|---|
| Agent behaviour: the enrollment command, progress reporting, cancel/timeout, watcher handling, device re-enable | **Agent engineer** | §4 Tests 2–4, §6.2, the agent-side half of §6.1 (command + progress contract), §11 Q1–Q5 |
| Agent ↔ backend contract (`ENROLL_FP` / `CANCEL_ENROLL` commands, `enroll-progress`, `pollHintMs`) | **Shared** — change only with both sides in the loop | §6.1 "Agent command extensions", §7 |
| Backend session table/routes, frontend panel, wizard step | ZRK Access side | §6.1 (rest), §6.3 |
| Go/no-go outcomes, firmware facts | Whoever runs the test writes the result into §0.4 | §4 |

Editing rules are the same as the Option C document: edit in place, mark substantive changes
`<!-- rev: <initials> <date> — why -->`, log them in §0.6, change contract *text* before contract
*code*, never weaken §0.3. Terminology: *reader* = SpeedFace wall unit (`hrm_devices` row);
*template* = the ZKFinger byte blob; *PIN* = `hrm_employees.device_pin`; *session* = one
attempt to enroll one finger of one person on one reader.

### 0.2 What the agent engineer is asked to decide or verify

Answer each **in this document**, in the section named, and flip the matching §0.4 row from
`ASSUMED` to `VERIFIED <date> <firmware>` or `FALSE — <what instead>`:

1. **Does `zk.enroll.fingerprint()` work on the SpeedFace-V5L at all?** (§4 Test 2.) The library
   documents the wire sequence `DISABLEDEVICE → STARTENROLL → CMD_REG_EVENT×N` as captured on
   firmware 6.60. Confirm: STARTENROLL is ACKed, per-press `REG_EVENT` packets arrive with a
   quality byte, and the completion event reports result 0. If the device instead runs
   enrollment through its own touchscreen flow and ignores the command, this option is dead and
   §11 should say so.
2. **Does the reader go back to normal operation afterwards?** `enrollUser` sends
   `DISABLEDEVICE` first. Does the library send `ENABLEDEVICE` on success, on failure, *and* on
   cancel/timeout? If not, the agent must — a reader left disabled is a locked gate with no
   alarm (§4 Test 4).
3. **`onProgress` semantics.** Is `index` 1-based, does it fire once per accepted press only, or
   also for rejected presses (low quality)? Is `score` 0–100? The UI's "1/3 … 3/3" and the
   "press again" message depend on this.
4. **Cancel path.** Does `zk.enroll.cancel()` (`CMD_CANCELCAPTURE`) abort an in-progress
   STARTENROLL cleanly, and does the device then re-enable? Does the pending `enrollUser()`
   promise reject or hang? A hang means the agent needs its own deadline around the call.
5. **Can the realtime `watch()` session stay open during enrollment**, or must it be stopped
   (as §6.2 assumes)? If stopped: reconnect cost, and whether punches during the gap backfill.
6. **The user must pre-exist on the device.** Confirm `users.set` + `enable` immediately before
   `enroll.fingerprint` is sufficient (no delay/refresh needed), and that the device's assigned
   `uid` is what `templates.list()` keys by afterwards, so the harvest picks the right template.
7. **Harvest right after completion.** Does `templates.list()` return the new template
   immediately, or does the device need a moment / a reconnect? Is its `fid` the requested
   `fingerId`?
8. **Enrolling on a reader that is NOT in the person's zones** (an "enrollment station"
   reader). After harvest the person must not remain active on that reader (§0.3 zone rule):
   is `users.enable(pin, false)` enough, or should the agent delete the temporary user? Which is
   safe given `DELETE_DEVICE_USERS` semantics?
9. **Concurrency.** One session per reader at a time is enforced by the backend, but what if a
   scheduled `SYNC_USERS` or a punch pull hits the same device mid-enrollment? Propose the
   agent-side rule (skip that device while a session is active, or serialize).
10. **Fast lane.** During an active session the agent must poll `/agent/commands` every 1–2 s
    and post progress promptly. Is a short poll acceptable, or should the agent hold a
    long-poll / use the progress endpoint as the heartbeat? Choose what is safe for the device.

### 0.3 Invariants — do not change without a §11 discussion

- The reader matches locally; ZRK Access never authorises a fingerprint punch itself.
- Push targets follow the **zone rule, fail-closed** (`store.get_target_device_ids`). A reader
  used only to *enroll* someone must not leave them *active* there afterwards unless it is in
  their zones.
- **A reader is never left disabled.** Every exit path from an enrollment session (success,
  failure, cancel, timeout, agent crash) re-enables the device; the backend times out a session
  it stops hearing about and queues a `CANCEL_ENROLL` so the agent re-enables.
- A **deleted** employee's PIN is **disabled on every reader unconditionally** (fix shared with
  Option C, §6.0).
- Every stored template carries `fp_version`; a template is never pushed to a reader whose known
  `fp_version` differs.
- Templates are never logged or printed by any component. Anything printed is ASCII.
- One active enrollment session per reader, and one per employee, at any time.

### 0.4 Claims ledger — verified vs assumed

`CODE` = read in this repo · `LIBDOC` = from the library's docs/types, not exercised ·
`ASSUMED` = plausible, must be tested

| # | Claim | Basis | Where used |
|---|---|---|---|
| 1 | `zklib-ng` exposes `zk.enroll.fingerprint({userId, fingerId?, onProgress?})`, `enroll.cancel()`, `enroll.regEvent(flags)`; `enrollUser` returns `true` on completion result 0 | LIBDOC (`dist/types/commands/enroll.d.ts`) | §6.2 |
| 2 | The wire sequence is `DISABLEDEVICE(0) → STARTENROLL(<24s b b>) → REG_EVENT packets (1-byte = press score, ≥2-byte = completion, uint16 result)` | LIBDOC — "captured from the official zkemkeeper SDK (firmware 6.60)" | §4 Test 2 |
| 3 | **The SpeedFace-V5L honours STARTENROLL over Pull SDK** | **ASSUMED** — library says advanced features verified on 6.60 only; "encrypted-channel firmware (newest models) is not supported" | §4 Test 2 — gates everything |
| 4 | The device rejects enroll for an unknown user and for privilege-14 (super-admin) users | LIBDOC (comment in `enroll.d.ts`) | §6.2 pre-push |
| 5 | The library re-enables the device after enrollment on all exit paths | **ASSUMED** — not stated in the types | §4 Test 4, §0.3 |
| 6 | The reader is unusable for door access while enrollment is active (~30 s) | **ASSUMED** from `DISABLEDEVICE` | §5, §9 |
| 7 | Agent already pushes users with `users.setMany` + `users.enable`, harvests with `templates.list()`, and the harvested template is accepted by another reader | CODE for the calls; **ASSUMED** for cross-reader matching — Option C's Test 2 | §6.2, §4 Test 3 |
| 8 | Reader reports `~ZKFPVersion`; backend stores it in `hrm_devices.fp_version` | CODE `hrm/zkproto.py::fp_version`, `store.touch_device` | §6.1 version stamp |
| 9 | Realtime watcher must be stopped during enrollment (two sessions on one reader) | **ASSUMED** | §6.2 |
| 10 | Agent polls `/agent/commands` once per `POLL_INTERVAL_MS` (60 s) with no faster path | CODE `index.js::main` | §6.1 fast lane |
| 11 | Deleted PIN is only purged, never disabled, unless `DELETE_DEVICE_USERS=1` | CODE `store.employees_for_device`, `index.js` 346–387 | §6.0 |
| 12 | `hrm_device_commands.command_string` is JSON and `pending_agent_commands()` already parses `op`/`backupId` from it | CODE | §6.1 |

### 0.5 Brief for the agent engineer's AI assistant

Paste this at the start of the session:

> You are refining `docs/fingerprint-remote-enrollment.md` — the plan for starting a ZKTeco
> fingerprint enrollment from the ZRK Access dashboard and running it on a SpeedFace reader
> through the LAN agent. Read, in this order, before proposing anything: `CLAUDE.md` (whole
> file), `agents/zk-lan/src/index.js`, `agents/zk-lan/README.md`, `backend/hrm/store.py`,
> `backend/hrm/routes.py`, `backend/hrm/zkproto.py`, `docs/fingerprint-desk-enrollment.md`
> (the sibling plan — §6.0 here refers to its shared groundwork), and the `zklib-ng` package's
> README plus `dist/types/commands/enroll.d.ts` and `dist/types/client.d.ts` (run
> `npm pack zklib-ng` into a scratch dir if `node_modules` is absent). Then work through §0.2.
> For each item: find the answer in code or design the smallest test the engineer can run on
> the real reader, write the answer into the section named, and update §0.4. Edit in place;
> keep headings, numbering and the §0.3 invariants; mark each change `<!-- rev: … -->` and log
> it in §0.6. §4 Tests 2–4, §6.2 and the agent half of §6.1 are yours to redesign; a change to
> the backend contract goes into the contract text in §6.1/§7 first and is flagged
> `CONTRACT CHANGE` in §0.6. Do not write feature code outside `agents/zk-lan/` from this
> brief. Anything the agent prints must be ASCII. Never log a fingerprint template. Treat "the
> reader is left disabled" as the worst outcome this feature can produce and design every exit
> path around it. When unsure whether the firmware will accept something, say so and propose
> the test rather than assuming.

### 0.6 Changelog

| Date | Who | Change |
|---|---|---|
| 2026-09-22 | ZRK Access side (initial draft) | First version from codebase read + `zklib-ng` docs; nothing tested on hardware |
| 2026-09-22 | ZRK Access | `CONTRACT CHANGE`: dashboard starts enrollment; **this backend** owns the TCP 4370 reader session (`backend/hrm/enroll.py`). No `ENROLL_FP` queue, no `/api/hrm/agent/*`, no `agents/zk-lan` work. Agent sections below are retired. `scripts/test_zk_enroll.py` covers §4 Tests 2/4 without the Node agent. STARTENROLL ACK is still **ASSUMED** on site firmware — if rejected the session fails with the §9 copy. |

## 1. Goal

Let an admin start a fingerprint enrollment from the ZRK Access wizard (or the Employees page),
have the chosen ZKTeco reader switch itself into enrollment mode, show live 1/3 → 2/3 → 3/3
progress on the dashboard while the person presses their finger on that reader, and then pull
the resulting template into ZRK Access so it is pushed to every reader in the person's zones —
no menu navigation on the reader, no extra hardware.

Where it fits: a site where a reader is beside the enrollment desk, or one spare reader is kept
on the desk as an *enrollment station*. Where the desk is far from every reader, Option C (USB
scanner) is the better answer; both can share one wizard step (§6.3).

Non-goals: ZK *face* template enrollment (a different device flow); changing attendance or
door logic.

## 2. How fingerprints flow today

Identical to `docs/fingerprint-desk-enrollment.md` §2 — read that table. In one line: the PIN
(`hrm_employees.device_pin`) is the person's identity on every reader; templates are stored in
`hrm_employees.fingerprint_template`; the LAN agent pushes users + templates to readers in the
person's zones and harvests templates back; readers match locally and emit punches that become
attendance. Option B changes only **how the first template is captured**: on a reader, but
*commanded from the dashboard* rather than from the reader's own menu.

## 3. Prerequisites

- **Every reader used for enrollment or as a push target must report `fp_version = 10`**
  (HRM ▸ Devices ▸ Refresh health), and all readers should agree — templates only move between
  readers of the same algorithm generation.
- **A reader can be dedicated as an enrollment station** (recommended): registered in
  `hrm_devices` like any other, but assigned to **no zone** (or a dedicated "Enrollment" zone no
  employee belongs to), so nobody is ever *active* on it — it only captures.
- The LAN agent must be running with the fast-lane change (§6.1) — a 60 s command poll cannot
  drive a live capture.
- The agent must be able to hold **exclusive** access to the reader for the duration of a
  session (§6.2).

## 4. Go / no-go verification (do this BEFORE writing the feature)

### Test 1 — algorithm version on every reader (5 min, no hardware)
Same as Option C Test 1. All readers `fpVersion 10`.

### Test 2 — STARTENROLL works on the SpeedFace-V5L (1 h, today's hardware)
*Owner: agent engineer. Record the result in §0.4 row 3 and the firmware string in §11 Q1.*

Write a one-off script `agents/zk-lan/src/tools/enroll-test.js --host <ip> --key <commkey>
--pin <pin> --fid 0`:
1. `users.set({uid, userId: pin, name: "ENROLL TEST", privilege: 0})`, `users.enable(pin, true)`.
2. `enroll.fingerprint({userId: pin, fingerId: 0, onProgress: log})` with a **60 s outer
   deadline** (`Promise.race`) — record every `onProgress` payload verbatim (ASCII).
3. Press the finger three times on the reader. Expect three progress callbacks and `true`.
4. `templates.list()` → confirm a template for that `uid` with `fid 0`; print its byte length.
5. **Confirm the reader is usable again**: an enrolled employee punches on it within a minute.

Pass = steps 3–5 all succeed. If step 2 is ACKed but no `REG_EVENT` arrives, or the reader
shows nothing on its screen, **this option does not work on this firmware — stop here** and
proceed with Option C only.

### Test 3 — the harvested template matches on another reader (30 min)
Push the template from Test 2 to a second reader via `SYNC_USERS`; the person presses on it.
This is Option C's Test 2 and is load-bearing for both plans and for today's multi-reader sync.

### Test 4 — every exit path re-enables the reader (30 min)
*Owner: agent engineer. Result → §0.4 row 5.*

Run the Test 2 script three more times, each time forcing one abnormal exit, and after each
confirm a punch on that reader still works:
- (a) **no finger at all** — let the outer deadline fire, then call `enroll.cancel()`;
- (b) **cancel mid-way** — after one press, call `enroll.cancel()`;
- (c) **agent killed** — `kill -9` the script after one press. Reconnect with a fresh
  `ZKDevice` and send `control.enableDevice()` (or the library's equivalent). If the reader
  stayed disabled until this step, the agent's startup must always send an enable to every
  reader it manages, and the backend's session timeout must queue `CANCEL_ENROLL` (§6.1).

## 5. Architecture

```
 Enrollment desk                         ZRK Access backend                   Factory LAN / desk
 ┌──────────────────────┐                ┌──────────────────────────┐        ┌────────────────────┐
 │ Browser: dashboard   │  1 start       │ POST /api/hrm/employees/ │        │ Enrollment reader  │
 │  wizard "Fingerprint"│───────────────▶│  {name}/fingerprints/    │        │ (SpeedFace, zone:  │
 │  step / Employees    │                │  remote-enroll           │        │  none or Enroll)   │
 │  "Add fingerprint"   │                │  → hrm_enroll_sessions   │        └─────────▲──────────┘
 │                      │  4 poll 500 ms │  → queue ENROLL_FP       │  2 poll (1–2 s) │ 3 users.set,
 │  "Place finger 2/3"  │◀──────────────▶│ GET /api/hrm/enroll-     │◀──── LAN agent ─┤   enroll.fingerprint
 │                      │                │  sessions/{id}           │──── commands ──▶│   onProgress → 5
 │  Cancel ─────────────┼───────────────▶│ POST …/{id}/cancel       │                 │
 └──────────────────────┘                │  → queue CANCEL_ENROLL   │  5 progress     │ 6 templates.list()
                                         │ POST /api/hrm/agent/     │◀────────────────┤   → POST /agent/templates
                                         │  enroll-progress         │                 │   (source reader_remote)
                                         │ → store_fingerprint(v10) │  7 PUSH_USER    │
                                         │ → queue PUSH_USER        │────────────────▶│ Zone readers A, B
                                         └──────────────────────────┘                 └────────────────────┘
```

Everything real-time goes **through the agent**: the backend never opens a Pull-SDK session
that writes (its `zkproto.py` client stays read-only, as today), because the agent already
owns device sessions and adding a second writer from inside Docker would create exactly the
two-sessions-on-one-reader problem §0.2 Q5 is about. The cost is latency: the backend cannot
push to the agent, so the agent must *poll fast* while a session is open (§6.1 fast lane).

## 6. Components

### 6.0 Shared groundwork — identical to Option C, build once

These items are specified in `docs/fingerprint-desk-enrollment.md` §6.2 and are **required
here too, unchanged**: the template record stamp (`fp_version`, `source`, `quality`,
`enrolled_at`, `enrolled_on`), `store.add_fingerprint/remove_fingerprint/
fingerprint_version_conflicts/employees_without_fingerprint`, the `hrm_employee_device_sync`
table and `record_device_sync`, the `PUSH_USER {pins}` / `HARVEST {pins}` agent ops with
per-employee `sync-result` reporting, the `pollHintMs` fast lane, the per-reader sync-status
route, and the **delete-gap fix** (deleted PINs disabled on every reader unconditionally).
`source` gains one more value for this plan: `reader_remote`. If both options are built, that
groundwork is built once and each option adds only its own capture path.

### 6.1 Backend — `backend/hrm/`

**New table** (`database.init_db`, beside the other `hrm_*` tables):

```sql
CREATE TABLE IF NOT EXISTS hrm_enroll_sessions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id   INTEGER NOT NULL,
    device_id     INTEGER NOT NULL,
    fid           INTEGER NOT NULL DEFAULT 0,
    status        TEXT    NOT NULL DEFAULT 'queued',
      -- queued | starting | waiting | pressing | merged | harvested | stored
      -- | failed | cancelled | timeout
    presses       INTEGER NOT NULL DEFAULT 0,
    last_score    INTEGER,
    error         TEXT,
    command_id    INTEGER,          -- the ENROLL_FP command row
    started_by    TEXT,             -- console user, for the audit line
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL     -- created_at + VISION_ZK_ENROLL_TIMEOUT (default 90 s)
);
CREATE INDEX IF NOT EXISTS idx_hrm_enroll_sessions_active
    ON hrm_enroll_sessions(device_id, status);
```

**Store functions** (`store.py`): `create_enroll_session(employee_id, device_id, fid, user)`
(409 if an active session exists for that device *or* that employee), `get_enroll_session`,
`update_enroll_session(id, status, presses, score, error)`, `active_session_for_device`,
`expire_stale_sessions()` — called from the agent command poll and from the status GET: any
session past `expires_at` still in an active status flips to `timeout` and **queues
`CANCEL_ENROLL`** for its device (invariant: a reader is never left disabled).

**Routes** (`routes.py`, staff router):

| Route | Bundle | Behaviour |
|---|---|---|
| `POST /api/hrm/employees/{name}/fingerprints/remote-enroll` | operator | Body `{device_id, fid: 0-9}`. `ensure_employee`; reader must exist, have a LAN IP, be **online** (`is_device_online`), and have `fp_version` compatible with the person's target readers (`fingerprint_version_conflicts`, 409 naming them); one active session per reader/employee. Creates the session, queues `ENROLL_FP {sessionId, pin, fid, name}` for that device, returns `{session_id, device, expires_at, reader_will_be_offline_secs}`. ASCII audit line. |
| `GET /api/hrm/enroll-sessions/{id}` | operator | Runs `expire_stale_sessions()` then returns the row + `targets` (readers the template will be pushed to) once `stored`. The wizard polls this at 500 ms. |
| `POST /api/hrm/enroll-sessions/{id}/cancel` | operator | Marks `cancelled` (if still active), queues `CANCEL_ENROLL {sessionId}` for the device. |
| `GET /api/hrm/devices/enrollable` | operator | Online readers with `fp_version` set, flagged `is_target` (in the person's zones — pass `?name=`) so the picker can default to a zone reader or the enrollment station. |

`permissions.py`: one new line `("/api/hrm/enroll-sessions", "operator", "operator", None)`
above the generic `/api/hrm` rule; the per-employee route rides `/api/hrm/employees`, the
`enrollable` route rides `/api/hrm/devices` (`manager` today — **lower to `operator` for this
one sub-path** with its own line, since an operator must be able to pick a reader).

**Agent command extensions** — *shared contract; see §0.1. Proposal; the agent engineer may
change it, written here first and flagged `CONTRACT CHANGE` in §0.6.*

- `AGENT_OPS` += `ENROLL_FP`, `CANCEL_ENROLL` (plus `PUSH_USER`/`HARVEST` from §6.0).
  `command_string` JSON: `{"op":"ENROLL_FP","sessionId":12,"pin":"17","fid":0,"name":"John Doe"}`
  and `{"op":"CANCEL_ENROLL","sessionId":12}`.
- `GET /api/hrm/agent/commands` → `{"commands":[...], "pollHintMs": 1000 | null}` — `1000`
  whenever an enrollment session is active or any command is pending; the agent uses it for
  its next sleep.
- **New** `POST /api/hrm/agent/enroll-progress` (agent-authenticated):
  `{"sessionId":12, "state":"starting|waiting|pressing|merged|harvested|failed|cancelled",
  "presses":2, "score":88, "error":null}` → `update_enroll_session`. Idempotent; a stale or
  unknown session id returns 200 with `{"ignored":true}` so a late message can't error the agent.
- Existing `POST /api/hrm/agent/templates` gains optional per-template fields
  `sessionId`, `fpVersion`, `source` (`"reader_remote"` here, `"harvest"` for the scheduled
  harvest), `enrolledOn` (SN). When `sessionId` is present and the template stores, the backend
  marks the session `stored`, queues `PUSH_USER {pin}` for the person's target readers, and —
  if the enrolling reader is **not** a target — queues `DISABLE_ON_DEVICE {pin}` for it (or the
  agent does this itself as part of `ENROLL_FP`; §0.2 Q8 decides).

### 6.2 LAN agent — `agents/zk-lan/src/index.js`

*Owner: agent engineer. Written without device access — rewrite against §0.2, keeping §0.3.*

`ENROLL_FP` handler, per command:

1. **Claim the reader**: mark it busy in the agent's own state so `processDevice`/scheduled
   `SYNC_USERS`/punch pulls skip it while the session runs; `stopWatcher(sn)` (§0.2 Q5).
2. Post `enroll-progress {state: starting}`.
3. `withDevice` (single session): `users.set` the PIN if absent (privilege 0, never 14),
   `users.enable(pin, true)`.
4. `enroll.fingerprint({userId: pin, fingerId: fid, onProgress})` inside a **hard deadline**
   (`VISION_ZK_ENROLL_TIMEOUT` − 10 s) via `Promise.race`; `onProgress` → post
   `{state: pressing, presses: index, score}`; before the first press post `{state: waiting}`.
5. On `true`: post `{state: merged}`; `templates.list()` filtered to this `uid`/`fid`; post to
   `/agent/templates` with `sessionId`, `fpVersion` (from `device.fingerprintVersion()`),
   `source: "reader_remote"`, `enrolledOn: sn`; post `{state: harvested}`.
6. **Always** (`finally`): if the library does not re-enable the device itself (§0.2 Q2), send
   the enable; if the reader is not one of the person's target readers, `users.enable(pin,false)`
   (Q8); restart the watcher; release the busy flag; ack the command (`ok`/`!ok` + message).
7. On deadline/error: post `{state: failed | timeout, error}` (ASCII, no template bytes), then
   step 6.

`CANCEL_ENROLL` handler: if a session for that device is running in this process, call
`enroll.cancel()` and let step 6 run; if none is running (agent restarted mid-session), open a
session and **send the device enable anyway** — that is the recovery path for §4 Test 4(c).

**Agent startup**: send an enable to every managed reader once (cheap, idempotent) so a crash
during a session can never leave a gate disabled across an agent restart.

Fast lane: honour `pollHintMs`; while a session is active the loop polls commands every 1 s
and does nothing else for that device.

### 6.3 Frontend

- **`frontend/src/components/RemoteFingerprintPanel.tsx`** (new): reader picker (from
  `/api/hrm/devices/enrollable?name=`, default = a target reader that is online, else the
  enrollment station; shows zone + "this gate will be unavailable for ~30 s"), **Start**, then
  a status view driven by `GET /api/hrm/enroll-sessions/{id}` every 500 ms: "Waiting for the
  reader…", "Place finger on *Gate A* — 1/3", "…2/3", "…3/3", "Saving…", "Done — active on Gate
  A, Gate B within ~1 min", or the error. **Cancel** → `/cancel`. A `Retry` re-creates the
  session. It calls `onStored({fid, targets})`; it does not know about the wizard.
- **Wizard step "Fingerprint"** (`EnrollWizard.tsx`, `type Step` gains `"fingerprint"`, entered
  after a successful `/enroll/commit`): a two-way choice — **Enroll on a reader now** (this
  panel) and, if Option C is also built, **Use the desk scanner** (`FingerprintCapture`) — plus
  **Skip for now**. The face is already committed; abandoning the step loses nothing.
- **Employees page**: the fingerprint badge becomes *Add fingerprint* / *Manage fingerprints*,
  opening the same panel(s) plus the per-reader sync list from §6.0.
- **Bulk mode** is possible but weaker than Option C's: each person still has to walk to the
  enrollment reader, so the assembly line is "call the next person, click Start". Build it only
  if Option C is not built.

## 7. Contracts — the two things the frontend and the agent depend on

Backend → frontend, `GET /api/hrm/enroll-sessions/{id}`:

```json
{"id":12,"employee":"john_doe","device":{"id":3,"serial":"CJ…","zone":"Main Gate"},
 "fid":0,"status":"pressing","presses":2,"last_score":88,"error":null,
 "expires_at":"2026-09-22T10:16:30Z","targets":null}
```
`targets` becomes `[{"id":3,"serial":"…","zone":"Main Gate"}, …]` once `status = "stored"`.

Agent → backend, `POST /api/hrm/agent/enroll-progress`:

```json
{"sessionId":12,"state":"pressing","presses":2,"score":88,"error":null}
```

Backend → agent, command payloads (`GET /api/hrm/agent/commands`):

```json
{"id":901,"deviceId":3,"deviceSn":"CJ…","lanIp":"192.168.1.201","zkPort":4370,"zkCommKey":0,
 "op":"ENROLL_FP","sessionId":12,"pin":"17","fid":0,"name":"John Doe"}
{"id":902,"deviceId":3,"deviceSn":"CJ…","lanIp":"…","zkPort":4370,"zkCommKey":0,
 "op":"CANCEL_ENROLL","sessionId":12}
```

## 8. Security and privacy

- Starting an enrollment binds a finger to a PIN that opens a physical lock: `operator` to
  start, `manager` to delete a finger; both write an ASCII audit line with the console user and
  the reader SN.
- `ENROLL_FP` **disables a gate** for the session's duration. The UI states this before Start,
  the backend refuses a session on a reader that already has one, and every exit path
  re-enables (§0.3). This is the one way this feature can make the site *less* safe, and it is
  why §4 Test 4 exists.
- The enrollment reader must not leave the person active there unless it is in their zones
  (§0.2 Q8) — otherwise "enroll at the front-desk reader" silently grants front-desk access.
- Templates transit agent memory and one authenticated POST; never logged. `hrm_employees`
  templates are in `scripts/backup.sh` but not the `enrollment_backup.py` zip (same as Option C).

## 9. Failure modes → what the user sees

| Situation | Detection | UI |
|---|---|---|
| Agent not running / not polling | session stays `queued` > 15 s | "The LAN agent hasn't picked this up. Check that the agent is running on the office PC." + Cancel |
| Reader offline | `is_device_online` false | Reader greyed out in the picker: "offline since 10:12" |
| Reader busy (another session) | 409 | "Gate A is already enrolling someone — wait or pick another reader" |
| Firmware rejects STARTENROLL | agent posts `failed` with the ZK error | "This reader did not accept remote enrollment. Enroll on its menu instead (PIN 17) or use the desk scanner." |
| No finger within the window | agent deadline → `timeout` | "No finger was detected in 80 s. Try again." (reader re-enabled) |
| Poor press | `score` below floor (agent decides) | "Press again — wipe the finger, press flat" |
| Algorithm mismatch with target readers | 409 at start | "Gate B uses fingerprint algorithm 9 …" |
| Agent crashes mid-session | backend `expires_at` → `timeout` + `CANCEL_ENROLL` queued; agent startup enable | "Enrollment was interrupted. The reader has been re-enabled." |
| Harvest finds no template | agent posts `failed: no template after enroll` | "The reader reported success but no fingerprint was saved. Try again." |

## 10. Rollout

| Phase | Work | Estimate | Exit criterion |
|---|---|---|---|
| 0 | Tests 1–4 (§4) with `enroll-test.js`; delete-gap fix (§6.0) | 1 day | STARTENROLL works on this firmware; reader re-enabled on every exit; template matches on a second reader |
| 1 | Shared groundwork (§6.0), if Option C hasn't already built it | 1 day | harvested template pushed to targets < 1 min, sync rows filled |
| 2 | Backend: session table, routes, `ENROLL_FP`/`CANCEL_ENROLL`, `enroll-progress`, timeout sweep, permissions | 1 day | `curl`-driven session runs queued → stored with a real finger |
| 3 | Agent: handlers, deadline, cancel, watcher stop/start, startup enable, fast lane | 1 day (agent engineer) | all §9 rows produce the listed state |
| 4 | Frontend: panel, wizard step, employee dialog | 1 day | 5 people enrolled end to end from the dashboard; all verify at the gate; attendance rows appear |

Total ≈ 4–5 days if the shared groundwork is not already built, ≈ 3–4 if it is. **Phase 0 Test 2
decides whether the rest happens at all.**

## 11. Open questions

*Answers go here, in place, with a `<!-- rev -->` mark. Agent engineer: Q1–Q5, plus §0.2.*

1. **Reader model and firmware.** `store.py` hardcodes `SpeedFace-V5L`; `docker-compose.yml`'s
   comment says "MB360". Record from *Refresh health*:
   `firmware: ______  platform: ______  fpVersion: ______  (date, who)`.
2. **Does `enroll.fingerprint` work on it?** (§4 Test 2.) Result: ______.
3. **Re-enable behaviour on each exit path** (§4 Test 4). Result: ______.
4. **Watcher during enrollment** — stop, or coexist? ______.
5. **Enrollment-station reader**: disable vs delete the temporary user afterwards. ______.
6. **Session timeout** — 90 s default (`VISION_ZK_ENROLL_TIMEOUT`); is the device's own
   STARTENROLL timeout shorter, in which case the agent deadline must sit *above* it so the
   device's own failure event is what we report?
7. **Should Option B and Option C both ship?** If C ships, B's main value is "no walk to the
   desk scanner for people already at a gate" and as a fallback when the scanner PC is down.
   Decide after Test 2; do not build both wizard branches before then.
