# Multi-video queue with a combined, live-growing review list

**Date:** 2026-06-28
**Status:** Approved (design), implementing
**Author:** Steve Xu + Claude

## Problem

Auto-label (the rim detector) is slow. Today the web app processes **one video at a
time into one workdir**, and every new upload **wipes** the previous results
(`_reset_workdir` in `server.py`). So the user must sit idle while a single video is
auto-labelled, and cannot line up the next game.

## Goal

Drag in (or add, anytime) several videos. They auto-label **one at a time in the
background** while the user reviews clips that are already done. Clips from every video
accumulate into **one combined review list**, each clip traceable to its source video and
its own per-video roster. A single combined highlight reel is assembled at the end.

## Key decisions (from brainstorming)

1. **Serial background queue** — one auto-label runs at a time (ffmpeg/CPU heavy; parallel
   just contends). The user reviews finished clips while the next video processes.
2. **Per-clip source + per-video roster** — each clip remembers its source video; the
   step-2 roster filter and the `1–5` player selector resolve against *that clip's own
   video roster*. Implemented as **one workdir per video** + a combined review view, so the
   per-video pipeline (indices `1..N`, per-color roster, association) is reused unchanged.
3. **Rim box: default-then-editable per video** — the first video's rim box is copied to
   every queued video; the user may adjust any video's box before it runs. (Rim boxes are
   computed entirely client-side from the loaded `<video>` element, as today.)
4. **One combined reel** — all confirmed clips across every video concatenate into a single
   `reel.mp4` in video-then-time order.

## Architecture

### Sessions, not one workdir

`AppState` (one workdir + one job) becomes a **`SessionManager`** holding an ordered set of
**`Session`** objects. Each session owns its own workdir under `out/sessions/<id>/` and runs
the existing pipeline (detect→cut→players→associate) **unchanged**. Accumulation is achieved
by *aggregating sessions*, never by mutating a shared workdir — so per-video indices,
rosters, and `_reset_workdir` keep working inside each session.

```
out/
  sessions/
    s1/   review/ confirmed/ uncounted/ players.json clip_players.json …
    s2/   …
  reel.mp4               # combined reel across all sessions
```

### Who drives the queue: the browser

The files and rim boxes already live in the browser, and each upload is one video. So the
**client** drives sequencing: hold the dropped files, upload video *i* (with its rim box),
poll its progress, and on completion upload video *i+1*. Exactly one auto-label runs
server-side at a time. The server only needs to (a) stop wiping prior work on each upload
and (b) track the session list for a combined view.

**Trade-off:** simpler and matches the browser-centric tool; processing is still
"background" relative to reviewing. Cost: closing the tab mid-batch leaves un-started videos
unprocessed (acceptable for a local single-user tool). A true server-side queue (survives
tab close) is explicitly out of scope for v1.

## Components

### Server (`server.py`)

- **`Session`** (dataclass): `id` (`"s1"…`, used in URLs), `source` (original filename),
  `workdir`, `lock`, and the per-session job/progress fields moved off `AppState`
  (`job, phase, percent, done, error, result_snapshot, phases, video`).
- **`SessionManager`**: ordered `dict[str, Session]`; `create(source) -> Session` (allocates
  the next id + workdir), `get(id)`, `all()`, `reset()` (rmtree `out/sessions/`, clear map),
  guarded by its own lock.
- **Endpoints**
  - `POST /api/upload` / `POST /api/autolabel` — **create a new session** (new workdir) and
    run its pipeline there; respond `{"started": true, "session_id": "s2"}`. No reset of
    other sessions.
  - `GET /api/state` — combined: `{"sessions": [{id, source, status, roster, clips:[…]}]}`.
    Each clip entry gains `session_id` and `source`; clip `src` is
    `/media/<session_id>/<where>/<name>`.
  - `GET /api/progress?session=<id>` — that session's progress record.
  - `POST /api/confirm` — body gains `session_id`; fans out per session (labels/dataset are
    per-video).
  - `POST /api/assemble_combined` — concatenate confirmed clips across all sessions
    (session-add order, then index) into top-level `reel.mp4`, reusing the existing ffmpeg
    concat helper. `GET /reel` serves it.
  - `POST /api/reset` — `SessionManager.reset()` (new batch).
  - `GET /media/<session_id>/<rel>` — resolve the file within that session's workdir.
- The `409 "a job is already running"` guard is **kept per session** as a safety net; the
  client won't start the next upload until the current finishes.

### Frontend (`index.html`)

- **Multi-file input** (`<input multiple>` + multi-file drop).
- **Queue panel** (new section, between upload and review): one row per video —
  `source.mp4 · [rim-box thumbnail, editable] · status (▶ running 47% / ✓ done / ✗ failed)`.
  Each row defaults to the first video's rim box, editable inline (client-side) before it
  runs. Auto-starts the serial run.
- **Combined review list** (step 3): clips from all done sessions, each **badged with its
  source video**, appearing live as each session finishes (existing poll). Play-all,
  keep/deny/not-counted, jersey box, and the `1–5` selector operate per the clip's session.
- **Per-video roster** drives that session's clips' filter (a per-source roster strip / the
  queue row).
- **Step 4** — a single **Combined reel** button → `reel.mp4`.

### Data model & clip identity

Clips are unique by **`(session_id, index)`**. Frontend state maps (`state.kept`,
`uncounted`, `shooter`, `selectedPlayer`) key on that composite (e.g. `"s1:3"`). The `1–5`
selector and player filter resolve against the clip's session roster, so game-A's
`p01 (red)` and game-B's `p01 (blue)` never collide.

## Error handling & edge cases

- A video that fails auto-label (bad rim box → "no makes", ffmpeg error) is marked **✗
  failed** in the queue; the client continues to the next. The user can re-draw its box and
  retry just that one.
- Empty roster / no clips for a video → that session contributes nothing; others unaffected.
- Disk pre-flight free-space check runs per session (existing behaviour).
- Duplicate filenames across videos → disambiguated by `session_id`.

## Testing

- **Server (pytest):** `SessionManager` create/track/reset; combined `/api/state` shape;
  per-session confirm fan-out; combined assemble across sessions. Existing 238 stay green
  (per-session pipeline unchanged).
- **Frontend:** not unit-tested → `node --check` on the embedded JS + manual verification
  with two short clips.

## Build phases (sequenced; app + tests green after each)

1. **Server sessions + combined state** — `Session`/`SessionManager`, per-session workdirs,
   `/api/state` combined shape, `/api/progress?session=`, media-by-session, relaxed
   reset-on-upload. Verify via pytest + curl.
2. **Frontend multi-drop + queue panel + per-video rim box + serial upload driver.**
3. **Combined review list** — source badges, session-keyed state maps, session-aware
   filter/selector.
4. **Combined reel + per-session confirm/dataset wiring.**

## Out of scope (v1)

- Server-side queue that survives a browser-tab close.
- True parallel auto-label.
- Cross-video roster merging / a shared manual roster.
- Per-video reels.
