// `execute.after`: for a watched type with a listed PostToolUse entry, starts the runner's `post` and waits for it;
// opencode offers no way to refuse there, so a failure is a written loss, not a throw.
import { isObject } from "../lib/runner_call.js";

export const onExecuteAfter = async (bridge, event) => {
  const { state, runRunner, envelope, budgetMs } = bridge;
  await bridge.ready;
  // After the call opencode offers no way to refuse: a failure here leaves its state unwritten, a written loss.
  if (state.failure || !isObject(event) || typeof event.tool !== "string") return;
  const plan = state.plan;
  if (!plan.known_tools.includes(event.tool)) return;
  const profile = bridge.profileOf(event.tool);
  if (profile === null || !plan.watched_types.includes(profile)) return;
  if (!plan.entries.some((e) => e.event === "PostToolUse" && e.types.includes(profile))) return;
  const root = await bridge.rootOf(event, event.id, event.tool);
  try {
    await runRunner("post", envelope(event, root), budgetMs("PostToolUse", profile));
  } catch {
    // See above: nothing can be refused after the call.
  }
};
