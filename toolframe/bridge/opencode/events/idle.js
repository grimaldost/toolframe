// `experimental.idle` of a session, where the last step's PostToolBatch entries and then the Stop entries are to
// run. The plugin does not track steps yet and the plan writes both events' entries as losses, so nothing runs.
import { runBatch } from "./batch.js";

export const onIdle = async (bridge, event) => {
  for (const step of []) await runBatch(bridge, step);
};
