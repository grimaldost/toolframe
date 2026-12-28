// SessionStart, carried at two points: the prompt hook of a root session (`runSessionStart`, called by
// `events/prompt.js` before the prompt's own entries) and the bus event `session.compaction.ended` of a root session
// (`onBusEvent`). Also the helpers the session events share: the plan's budget per event, and the plugin's own log
// lines with their extra fields.
//
// - Sources: `startup` when `ctx.session.context` returns no message for the session; `resume` for a session with
//   history that this plugin process has not seen before (each `opencode run` is a new process, so every run of a
//   continued session is a resume), with the detail `fork` when `ctx.session.get` shows the session's `fork`, else
//   `continued`; `compact` at `session.compaction.ended`. A session seen once in a process gets no second start
//   there. No subagent session gets a SessionStart, and `clear` has no counterpart in opencode.
// - The session's `location.directory`, from `ctx.session.get`, is the payload's `start_folder`.
// - Delivery (the session route): each entry's context is put as the session's instruction entry named by
//   `entryKey`: opencode 2.2.5 refuses a key outside `^[a-z0-9][a-z0-9._-]*$` (measured), so `toolframe/<entry id>`
//   cannot be put as written; the key is `toolframe.`, the entry id lowercased with `/` written `.` and every other
//   character outside that set written `-`, then `.` and the first 8 hex digits of the id's SHA-256, which keeps two
//   ids that read alike apart; a SessionStart key ends with `.` and the source (`startup`, `resume`, `compact`), so
//   a later start does not supersede an earlier one: with one key per entry, a compaction at the end of a run was
//   superseded by the next run's resume before any request showed it (measured). Put before the session's first
//   request it renders in the system prompt; it persists across processes and is rendered again after compaction; a
//   changed value arrives as an update message. An entry that hands on nothing after it put a text under the same
//   key in this process puts the empty value.
// - The compaction's run starts at the bus event `session.compaction.ended`, and the session's next `context` hook
//   awaits it (`awaitCompaction`). On opencode 2.2.5 the bus delivers `ended` after the next request's `context`
//   hook has fired, and `session.compaction.started` before it (measured), so the wait opens at `started` and settles
//   when the run ends or at `session.compaction.failed`; each compaction opens its own wait. The hook waits for the
//   run to start within the largest SessionStart timeout plus 30 s, then for the run within that budget plus 2 s from
//   the run's own start. An instruction entry put while a `context` hook runs reaches the request after that hook's
//   own (measured), so a hook that found the run still open also adds each of its contexts to its own request's
//   system parts, written as opencode renders an instruction entry (`<context key="...">`); the requests after it
//   carry the instruction entry.
// - Nothing here refuses anything: a failed lookup, read, runner call or put is logged and the prompt goes on.
import { createHash } from "node:crypto";
import { appendFileSync } from "node:fs";
import { join } from "node:path";
import { MARGIN_S, isObject, text } from "../lib/runner_call.js";

const COMPACTION_STARTED = "session.compaction.started";
const COMPACTION_ENDED = "session.compaction.ended";
const COMPACTION_FAILED = "session.compaction.failed";

// The instruction entry key of a hook entry id, as the module's head says.
export const entryKey = (entryId, source = null) => {
  const readable = String(entryId).toLowerCase().replaceAll("/", ".").replace(/[^a-z0-9._-]/g, "-");
  const digest = createHash("sha256").update(String(entryId), "utf8").digest("hex").slice(0, 8);
  return source ? `toolframe.${readable}.${digest}.${source}` : `toolframe.${readable}.${digest}`;
};

// One plugin log line with the fields of the plugin's own lines and the extra `fields`; a lost line changes nothing.
export const note = (bridge, command, event, root, fields = {}) => {
  const line = {
    time: new Date().toISOString(), source: "plugin", command,
    native_session_id: isObject(event) ? event.sessionID ?? null : null,
    root_session_id: root ? root.id : null, root_lookup: root ? root.lookup : null,
    call_id: null, tool: null, type: null, entries: [], decision: null,
    losses: bridge.state.plan?.losses ?? [], refusals: [], test_options: bridge.state.plan?.test_options ?? {},
    ...fields,
  };
  try {
    appendFileSync(join(bridge.data, "bridge-log.jsonl"), JSON.stringify(line) + "\n");
  } catch {
    // The log is evidence beside the event; losing a line changes nothing.
  }
};

// Whether the plan runs any entry of `eventName`.
export const planned = (bridge, eventName) => Array.isArray(bridge.state.plan?.entries)
  && bridge.state.plan.entries.some((entry) => entry.event === eventName);

// The plugin's wait for a runner call of `eventName`: the largest timeout of the plan's entries of that event, plus
// the plugin's margin (30 s, or the test option `test_margin_s`; the margin alone with no entry).
export const budgetMs = (bridge, eventName) => {
  let largest = 0;
  for (const entry of bridge.state.plan?.entries ?? []) {
    if (entry.event === eventName) largest = Math.max(largest, entry.timeout_s);
  }
  return Math.round((largest + (bridge.marginS ?? MARGIN_S)) * 1000);
};

const sessionState = (bridge) => {
  bridge.sessions ??= { seen: new Set(), put: new Map(), compactions: new Map() };
  return bridge.sessions;
};

// The source of a root session's start at its prompt, or null when this process has seen the session already.
const startOf = async (bridge, sessionID) => {
  const { seen } = sessionState(bridge);
  if (seen.has(sessionID)) return null;
  seen.add(sessionID);
  const history = await bridge.ctx.session.context({ sessionID });
  let info = null;
  try {
    info = await bridge.ctx.session.get({ sessionID });
  } catch {
    info = null;
  }
  const folder = isObject(info) && isObject(info.location) && typeof info.location.directory === "string"
    ? info.location.directory : null;
  if (Array.isArray(history) && history.length === 0) return { source: "startup", detail: "new", folder };
  if (isObject(info) && info.fork) return { source: "resume", detail: "fork", folder };
  return { source: "resume", detail: "continued", folder };
};

// Run the session start's entries and put what each hands on as the session's instruction entry; the contexts put,
// as [{key, text}].
const runAndPut = async (bridge, event, root, start, route) => {
  const contexts = [];
  const answer = await bridge.runRunner("session-start", {
    ...bridge.envelope(event, root), source: start.source, session_start_detail: start.detail,
    start_folder: start.folder, route,
  }, budgetMs(bridge, "SessionStart"));
  const { put } = sessionState(bridge);
  const held = put.get(root.id) ?? new Map();
  put.set(root.id, held);
  const keyOf = (entryId) => entryKey(entryId, start.source);
  for (const ending of Array.isArray(answer.entries) ? answer.entries : []) {
    if (!isObject(ending) || typeof ending.entry !== "string") continue;
    const context = typeof ending.context === "string" ? ending.context : "";
    if (!context && !held.get(keyOf(ending.entry))) continue;
    try {
      await bridge.ctx.session.instructions.entry.put({ sessionID: root.id, key: keyOf(ending.entry),
        value: context });
      held.set(keyOf(ending.entry), context);
      if (context) contexts.push({ key: keyOf(ending.entry), text: context });
    } catch (error) {
      note(bridge, "session-start-put-failed", event, root, { entry: ending.entry, error: text(error) });
    }
  }
  return contexts;
};

// At a root session's prompt, before its UserPromptSubmit entries: SessionStart by the session's source, once per
// session and process; a start whose session read or runner call threw is tried again at the next prompt, while one
// the runner answered is not, even with its own failure inside (no entries, `clean` false). Never throws.
export const runSessionStart = async (bridge, event, root) => {
  if (!planned(bridge, "SessionStart") || typeof root?.id !== "string") return;
  let start;
  try {
    start = await startOf(bridge, root.id);
  } catch (error) {
    sessionState(bridge).seen.delete(root.id);
    note(bridge, "session-start-failed", event, root, { error: `the session could not be read: ${text(error)}` });
    return;
  }
  if (start === null) return;
  try {
    await runAndPut(bridge, event, root, start, "prompt");
  } catch (error) {
    sessionState(bridge).seen.delete(root.id);
    note(bridge, "session-start-failed", event, root, { start_source: start.source, error: text(error) });
  }
};

const compactionSession = (event) => {
  const data = isObject(event?.data) ? event.data : isObject(event?.properties) ? event.properties : {};
  const id = data.sessionID ?? event?.sessionID;
  return typeof id === "string" && id ? id : null;
};

// The wait a session's next `context` hook takes for its compaction. A wait opens at `session.compaction.started`
// (or at `ended` with none open), records when its run starts (`runStart`, so the hook can bound the run from its own
// start) and settles when the run ends or the compaction fails. A wait whose compaction already ran or settled is
// replaced by a fresh one at the next `started`, so two compactions with no request between them each run.
const openWait = (bridge, sessionID) => {
  let done;
  let started;
  const wait = { ran: false, settled: false, contexts: [], runStart: null };
  wait.promise = new Promise((resolve) => { done = resolve; });
  wait.started = new Promise((resolve) => { started = resolve; });
  wait.done = () => { wait.settled = true; done(); };
  wait.begin = () => { wait.ran = true; wait.runStart = Date.now(); started(); };
  sessionState(bridge).compactions.set(sessionID, wait);
  return wait;
};

const currentWait = (bridge, sessionID) => {
  const wait = sessionState(bridge).compactions.get(sessionID);
  return wait && !wait.ran && !wait.settled ? wait : null;
};

// The bus subscription's events: `session.compaction.started` opens the session's wait; a root session's
// `session.compaction.ended` runs its SessionStart with the source `compact` and settles the wait when the run ends
// (a second `ended` for a compaction already running is ignored); `session.compaction.failed` settles it.
export const onBusEvent = async (bridge, event) => {
  if (!isObject(event) || ![COMPACTION_STARTED, COMPACTION_ENDED, COMPACTION_FAILED].includes(event.type)) return;
  const sessionID = compactionSession(event);
  if (sessionID === null) return;
  if (event.type === COMPACTION_STARTED) {
    if (!currentWait(bridge, sessionID)) openWait(bridge, sessionID);
    return;
  }
  if (event.type === COMPACTION_FAILED) {
    currentWait(bridge, sessionID)?.done();
    return;
  }
  const kept = sessionState(bridge).compactions.get(sessionID);
  if (kept && kept.ran && !kept.settled) return;
  const wait = currentWait(bridge, sessionID) ?? openWait(bridge, sessionID);
  // Seen at once, so a prompt hook that lands while the run looks the session up starts no resume beside it.
  sessionState(bridge).seen.add(sessionID);
  wait.begin();
  (async () => {
    await bridge.ready;
    if (bridge.state.failure || !planned(bridge, "SessionStart")) return;
    const root = await bridge.rootOf({ sessionID }, null, null, true);
    if (root.lookup !== "not-needed") return;
    let folder = null;
    try {
      const info = await bridge.ctx.session.get({ sessionID });
      folder = isObject(info?.location) && typeof info.location.directory === "string" ? info.location.directory : null;
    } catch {
      folder = null;
    }
    wait.contexts = await runAndPut(bridge, { sessionID }, root, { source: "compact", detail: "compaction", folder },
      COMPACTION_ENDED);
  })().catch((error) => note(bridge, "session-start-failed", { sessionID }, null,
    { start_source: "compact", error: text(error) })).finally(() => wait.done());
};

const RUN_MARGIN_MS = 2000;

const timer = (ms) => {
  let handle;
  const promise = new Promise((done) => { handle = setTimeout(() => done("late"), Math.max(0, ms)); });
  return { promise, clear: () => clearTimeout(handle) };
};

// At a session's `context` hook: wait for the session's compaction run. Before the run starts, the wait is bounded by
// the largest SessionStart timeout plus 30 s from the hook's start; once it starts, by the same budget plus 2 s from
// the run's own start, so an entry near its timeout is not cut short. With no SessionStart entry planned nothing is
// awaited. When the run was still open as the hook arrived,
// its contexts are added to the hook's system parts: a run that ended before the hook already reached this request as
// the checkpoint's update message.
export const awaitCompaction = async (bridge, event) => {
  const sessionID = event.sessionID;
  const { compactions } = sessionState(bridge);
  const wait = compactions.get(sessionID);
  if (!wait) return;
  if (!planned(bridge, "SessionStart")) {
    compactions.delete(sessionID);
    return;
  }
  const openAtArrival = !wait.settled;
  const budget = budgetMs(bridge, "SessionStart");
  let outcome = "done";
  if (!wait.settled) {
    const first = timer(budget);
    outcome = await Promise.race([wait.promise.then(() => "done"), wait.started.then(() => "started"), first.promise]);
    first.clear();
    if (outcome === "started" && !wait.settled) {
      const second = timer(wait.runStart + budget + RUN_MARGIN_MS - Date.now());
      outcome = await Promise.race([wait.promise.then(() => "done"), second.promise]);
      second.clear();
    } else if (outcome === "started") {
      outcome = "done";
    }
  }
  // A wait whose run never started (no end event came: the bus subscription may have ended) is dropped once a hook
  // waited it out, so the session's later hooks do not wait again; a later end event opens a new one.
  if (compactions.get(sessionID) === wait && (wait.settled || !wait.ran)) compactions.delete(sessionID);
  if (outcome === "late") {
    note(bridge, "session-start-late", { sessionID }, null, { start_source: "compact" });
    return;
  }
  if (openAtArrival && Array.isArray(event.system)) {
    for (const { key, text: value } of wait.contexts) {
      event.system.push({ type: "text", text: `<context key="${key}">\n${value}\n</context>` });
    }
  }
};
