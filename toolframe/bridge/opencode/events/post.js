// `execute.after`: for a watched type with a listed PostToolUse entry, starts the runner's `post` and waits for it;
// opencode offers no way to refuse there, so a failure is a written loss, not a throw. The call takes the number its
// `execute.before` kept under its id and tool name (`events/pre.js`), the oldest first, and the runner's envelope
// carries it as `call_seq`, null when none was kept.
import { isObject } from "../lib/runner_call.js";
import { callKey, callState } from "./pre.js";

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
  // After the call opencode offers no way to refuse: a failure here leaves its state unwritten, a written loss.
  if (state.failure || !isObject(event) || typeof event.tool !== "string") return;
  const plan = state.plan;
  if (!plan.known_tools.includes(event.tool)) return;
  const profile = bridge.profileOf(event.tool);
  if (profile === null || !plan.watched_types.includes(profile)) return;
  if (!plan.entries.some((e) => e.event === "PostToolUse" && e.types.includes(profile))) return;
  const root = await bridge.rootOf(event, event.id, event.tool);
  try {
    await runRunner("post", { ...envelope(event, root), call_seq: seq }, budgetMs("PostToolUse", profile));
  } catch {
    // See above: nothing can be refused after the call.
  }
};
