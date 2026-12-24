// The bus subscription's events (a session's compaction among them). No SessionStart entry runs yet: the plan
// writes them as losses, so this handler does nothing.
export const onBusEvent = async (bridge, event) => {};
