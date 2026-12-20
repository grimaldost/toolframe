// Content delivery of Claude Code plugins (skills, commands, agents, MCP servers and the output style). The plugin
// calls `register` from each of opencode's skill, command, agent and MCP transforms at setup, `onContext` from the
// `context` hook and `onShellCreate` from `shell.create.before`. None of them delivers anything yet, and none runs a
// hook entry: a command's expansion is to reach the prompt entries only through the plugin's `sendPrompt`.

// `domain` is one of "skill", "command", "agent" and "mcp"; `editor` is what opencode's transform hands over.
export const register = async (domain, editor, bridge) => {};

export const onContext = async (event, bridge) => {};

export const onShellCreate = async (event, bridge) => {};
