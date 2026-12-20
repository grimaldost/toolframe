// The `context` hook, awaited before each model request, where the PostToolBatch entries of the steps that ended
// since the last request are to run. The plugin does not track steps yet and the plan writes PostToolBatch entries
// as losses, so no step is handed on and nothing runs.
import { runBatch } from "./batch.js";

export const onContext = async (bridge, event) => {
  for (const step of []) await runBatch(bridge, step);
};
