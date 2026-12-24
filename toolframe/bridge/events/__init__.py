"""The runner's handlers, one module per command: `pre`, `post` and `prompt` run the listed entries of their event;
`session_start`, `stop` and `batch` answer with no entries and say so in the log, since the plan writes the entries
of those events as losses until the adapter carries them. `shared` holds what the handlers have in common.

Each handler module has `run(options, envelope, data)`, which answers one JSON object and appends one log line.
"""
