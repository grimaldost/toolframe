// `execute.after`: for a watched type with a listed PostToolUse entry, starts the runner's `post` and waits for it;
// opencode offers no way to refuse there, so a failure (the runner past its deadline included) is a written loss, a
// `post-failed` line in the bridge log, not a throw. The call takes the number its
// `execute.before` kept under its id and tool name (`events/pre.js`), the oldest first, and the runner's envelope
// carries it as `call_seq`, null when none was kept.
//
// Every `execute.after` is handed to `events/batch.js` first, for its step's PostToolBatch. The contexts the
// runner's `post` answer hands on (a JSON `additionalContext` or a block's reason) reach the model by the post route
// (`deliverPost`).
import { isObject, text } from "../lib/runner_call.js";
import { noteAfter } from "./batch.js";
import { callKey, callState } from "./pre.js";
import { note } from "./session.js";

export const POST_ROUTE = "synthetic";

// The post route: the contexts of one call, joined by blank lines, are admitted as one synthetic message in
// `execute.after`. Both measured candidates (that message, and an instruction entry put there) reached the same
// execution's next model request without starting a new turn; the synthetic message is one-shot, as Claude Code's
// PostToolUse context is, while an instruction entry stays in the system prompt after the call it was about, even
// once emptied (measured).
const deliverPost = async (bridge, event, root, answer) => {
  const texts = [];
  for (const ending of Array.isArray(answer?.entries) ? answer.entries : []) {
    if (!isObject(ending) || typeof ending.entry !== "string") continue;
    if (typeof ending.context === "string" && ending.context) texts.push(ending.context);
  }
  if (!texts.length) return;
  try {
    await bridge.ctx.session.synthetic({ sessionID: event.sessionID, text: texts.join("\n\n") });
  } catch (error) {
    note(bridge, "post-context-failed", event, root, { error: text(error) });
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
  } catch (error) {
    // See above: nothing can be refused after the call, so the loss is written.
    note(bridge, "post-failed", event, root, { call_id: event.id ?? null, tool: event.tool, error: text(error) });
    return;
  }
  await deliverPost(bridge, event, root, answer);
};
