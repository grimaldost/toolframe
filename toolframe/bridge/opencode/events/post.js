// `execute.after`: for a watched type with a listed PostToolUse entry, starts the runner's `post` and waits for it;
// opencode offers no way to refuse there, so a failure is a written loss, not a throw. The call takes the number its
// `execute.before` kept under its id and tool name (`events/pre.js`), the oldest first, and the runner's envelope
// carries it as `call_seq`, null when none was kept.
//
// Every `execute.after` is handed to `events/batch.js` first, for its step's PostToolBatch. The contexts the
// runner's `post` answer hands on (a JSON `additionalContext` or a block's reason) reach the model by the post route
// (`deliverPost`).
import { isObject, text } from "../lib/runner_call.js";
import { noteAfter } from "./batch.js";
import { callKey, callState } from "./pre.js";
import { entryKey, note } from "./session.js";

export const POST_ROUTE = "instruction-entry";

// The post route, measured on opencode 2.2.5 beside a synthetic message admitted in `execute.after` (both reached the
// same execution's next model request without starting a new turn): each context is put as the session's instruction
// entry of its hook entry (`entryKey`), one key per entry, so a later call's context supersedes the earlier one and
// the entries the system prompt keeps stay bounded by the listed PostToolUse entries. opencode announces the put as a
// `<system-update>` user message in the next request.
const deliverPost = async (bridge, event, root, answer) => {
  for (const ending of Array.isArray(answer?.entries) ? answer.entries : []) {
    if (!isObject(ending) || typeof ending.entry !== "string") continue;
    if (typeof ending.context !== "string" || !ending.context) continue;
    try {
      await bridge.ctx.session.instructions.entry.put({ sessionID: event.sessionID, key: entryKey(ending.entry),
        value: ending.context });
    } catch (error) {
      note(bridge, "post-context-failed", event, root, { entry: ending.entry, error: text(error) });
    }
  }
};

// The number the call's `execute.before` kept, the oldest of its key, or null.
const takeSeq = (bridge, event) => {
  const { pending } = callState(bridge);
  const key = callKey(event);
  const kept = pending.get(key) ?? [];
  if (!kept.length) return null;
  const [seq, ...rest] = kept;
  if (rest.length) pending.set(key, rest);
  else pending.delete(key);
  return seq;
};

export const onExecuteAfter = async (bridge, event) => {
  const { state, runRunner, envelope, budgetMs } = bridge;
  await bridge.ready;
  // Taken first, so no return below leaves the number for a later call of the same id and tool.
  const seq = takeSeq(bridge, event);
  noteAfter(bridge, event);
  // After the call opencode offers no way to refuse: a failure here leaves its state unwritten, a written loss.
  if (state.failure || !isObject(event) || typeof event.tool !== "string") return;
  const plan = state.plan;
  if (!plan.known_tools.includes(event.tool)) return;
  const profile = bridge.profileOf(event.tool);
  if (profile === null || !plan.watched_types.includes(profile)) return;
  if (!plan.entries.some((e) => e.event === "PostToolUse" && e.types.includes(profile))) return;
  const root = await bridge.rootOf(event, event.id, event.tool);
  let answer;
  try {
    answer = await runRunner("post", { ...envelope(event, root), call_seq: seq },
      budgetMs("PostToolUse", profile));
  } catch {
    // See above: nothing can be refused after the call.
    return;
  }
  await deliverPost(bridge, event, root, answer);
};
