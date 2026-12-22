// `execute.before`: a tool of a watched type starts the runner's `pre`, and a deny throws with the runner's reasons;
// a known tool with no watched type passes with no runner, unless the guard option `real_guard` is true, which sends
// every call of a typed tool to `pre` (the guarded routing); an unknown tool passes and is logged, unless the plan
// says no known tool fills a watched type, and then it throws.
//
// A session whose last prompt was not recorded has its watched calls refused here too, with the call's listed
// entries still run and their reasons shown beside the refusal; a call sent only by the guarded routing is not
// refused for it. Under the test-only option `test_control` this refusal is off, as the runner's is.
import { TAG, isObject, text } from "../lib/runner_call.js";

export const onExecuteBefore = async (bridge, event) => {
  const { state, runRunner, envelope, budgetMs } = bridge;
  await bridge.ready;
  if (state.failure) bridge.fail();
  if (!isObject(event) || typeof event.tool !== "string" || !event.tool) {
    throw new Error(`${TAG} the call's event names no tool, so it cannot be typed and is refused`);
  }
  const plan = state.plan;
  const tool = event.tool;
  if (!plan.known_tools.includes(tool)) {
    if (plan.unfilled_watched_types.length) {
      throw new Error(`${TAG} opencode ${bridge.version ?? "(version not read)"}: no known tool fills the watched `
        + `types ${plan.unfilled_watched_types.join(", ")}, so the unknown tool ${tool} is refused`);
    }
    bridge.log("unknown-tool", event, null, event.id, tool);
    return;
  }
  const profile = bridge.profileOf(tool);
  const watched = profile !== null && plan.watched_types.includes(profile);
  if (!watched && !(profile !== null && bridge.options.real_guard === true)) return;
  const root = await bridge.rootOf(event, event.id, tool);
  // A session whose last prompt was not recorded: its listed entries still run, and the call is refused with
  // their reasons beside this one. Under the test-only control option this refusal is off, as the runner's is.
  const unrecordedRefusal = watched && bridge.unrecorded.has(root.id) && plan.test_options?.test_control !== true
    ? `${TAG} prompt not recorded: the last prompt of session ${root.id} was not recorded by every listed `
      + "UserPromptSubmit entry, so calls of watched types are refused until a later prompt is recorded"
    : null;
  let answer;
  try {
    answer = await runRunner("pre", envelope(event, root), budgetMs("PreToolUse", profile));
  } catch (error) {
    if (unrecordedRefusal === null) throw error;
    throw new Error(`${text(error)}\n${unrecordedRefusal}`);
  }
  const reasons = Array.isArray(answer.reasons) ? answer.reasons.filter((r) => typeof r === "string" && r) : null;
  if (unrecordedRefusal !== null) {
    // The runner's own mark refusal says it already; it is not repeated.
    const said = (reasons ?? []).some((r) => r.includes("prompt not recorded"));
    const shown = said ? [...reasons] : [unrecordedRefusal, ...(reasons ?? [])];
    if (reasons === null) shown.push(`${TAG} the runner's pre answered no decision the plugin reads`);
    throw new Error(shown.join("\n"));
  }
  if (answer.decision === "none" && reasons !== null) return;
  if (answer.decision === "deny" && reasons !== null) {
    throw new Error(reasons.length ? reasons.join("\n") : `${TAG} the runner denied the call with no reason`);
  }
  throw new Error(`${TAG} the runner's pre answered no decision the plugin reads, so the call is refused`);
};
