// PostToolBatch, the boundary of a model step. Every `execute.after` of one step shares the step's `messageID` and
// fires before the next request's `context` hook, which opencode awaits. The plugin keeps, per session, each call's
// `execute.before` event with its number from the plugin's event counter (`noteBefore`, from `events/pre.js`), its
// `execute.after` event (`noteAfter`, from `events/post.js`) and, for a call the plugin refused, the refusal text
// the model received (`noteRefused`). At each `context` hook, and at `experimental.idle` for the last step, the steps
// of that session that ended since the last run (calls that ran or were refused) run the PostToolBatch entries once
// per step, in the order of the steps' first calls, each with its calls in the order they started (`runSteps`). A
// step whose every call was refused still runs. Nothing an entry gives is honoured and nothing is refused: a failed
// runner call is logged. A call that started and never ended (an aborted call) is dropped at the next step's batch
// or at idle, with a `batch-call-dropped` log line. With no PostToolBatch entry planned, no call is kept.
import { isObject, text } from "../lib/runner_call.js";
import { budgetMs, note, planned } from "./session.js";

const callKey = (event) => JSON.stringify([event?.id ?? null, event?.tool ?? null]);

const store = (bridge) => {
  bridge.batch ??= { calls: [] };
  return bridge.batch;
};

const kept = (event) => {
  const found = {};
  for (const key of ["tool", "id", "sessionID", "messageID", "agent", "input", "status", "result", "error"]) {
    if (isObject(event) && key in event) found[key] = event[key];
  }
  return found;
};

const wanted = (bridge) => !bridge.state.failure && planned(bridge, "PostToolBatch");

// A call's `execute.before`, with its number from the plugin's event counter.
export const noteBefore = (bridge, event, seq) => {
  if (!wanted(bridge) || !isObject(event) || typeof event.sessionID !== "string") return;
  store(bridge).calls.push({ key: callKey(event), seq, sessionID: event.sessionID, messageID: event.messageID ?? null,
    before: kept(event), after: null, refused: null });
};

// The refusal text of a call the plugin refused in `execute.before`.
export const noteRefused = (bridge, event, seq, message) => {
  if (!wanted(bridge)) return;
  const call = store(bridge).calls.find((c) => c.seq === seq && c.key === callKey(event));
  if (call) call.refused = message;
};

// A call's `execute.after`: the oldest kept call of its id and tool still under way, or a new one.
export const noteAfter = (bridge, event) => {
  if (!wanted(bridge) || !isObject(event) || typeof event.sessionID !== "string") return;
  const { calls } = store(bridge);
  const call = calls.find((c) => c.key === callKey(event) && c.after === null && c.refused === null);
  if (call) {
    call.after = kept(event);
    if (call.messageID === null) call.messageID = event.messageID ?? null;
    return;
  }
  calls.push({ key: callKey(event), seq: Number.MAX_SAFE_INTEGER, sessionID: event.sessionID,
    messageID: event.messageID ?? null, before: kept(event), after: kept(event), refused: null });
};

// The ended steps of a session, taken out of the store: [{messageID, calls}] in the order of their first calls. A
// call of the session that started before the newest call taken and has neither ended nor been refused was aborted
// (every call of a step ends before the next request's `context` hook, measured): it is dropped and logged, and so is
// every call of the session still open at idle.
const takeSteps = (bridge, sessionID, atIdle = false) => {
  const batch = store(bridge);
  const mine = batch.calls.filter((c) => c.sessionID === sessionID);
  const ended = mine.filter((c) => c.after !== null || c.refused !== null);
  const newest = ended.reduce((most, c) => Math.max(most, c.seq), -Infinity);
  const aborted = mine.filter((c) => !ended.includes(c) && (atIdle || c.seq < newest));
  batch.calls = batch.calls.filter((c) => !ended.includes(c) && !aborted.includes(c));
  for (const call of aborted) {
    note(bridge, "batch-call-dropped", { sessionID, messageID: call.messageID }, null,
      { dropped_call: call.before?.id ?? null });
  }
  ended.sort((a, b) => a.seq - b.seq);
  const steps = new Map();
  for (const call of ended) {
    const key = call.messageID ?? `(no message id) ${call.seq}`;
    if (!steps.has(key)) steps.set(key, { messageID: call.messageID, calls: [] });
    steps.get(key).calls.push(call);
  }
  return [...steps.values()];
};

// Run the PostToolBatch entries once per ended step of the session; `route` names the point (`context` or
// `experimental.idle`).
export const runSteps = async (bridge, sessionID, route) => {
  if (!wanted(bridge) || typeof sessionID !== "string") return;
  const steps = takeSteps(bridge, sessionID, route === "experimental.idle");
  if (!steps.length) return;
  const root = await bridge.rootOf({ sessionID }, null, null);
  for (const step of steps) {
    const event = { sessionID, messageID: step.messageID };
    try {
      await bridge.runRunner("batch", {
        ...bridge.envelope(event, root), route,
        calls: step.calls.map((c) => ({ before: c.before, after: c.after, refused: c.refused })),
      }, budgetMs(bridge, "PostToolBatch"));
    } catch (error) {
      note(bridge, "batch-failed", event, root, { error: text(error), calls: step.calls.length });
    }
  }
};
