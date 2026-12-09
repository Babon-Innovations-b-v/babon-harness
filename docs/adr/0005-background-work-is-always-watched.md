# Background work is always watched, never waited on

**Status:** accepted

A long job (a build, a recompute, a test run, an upload) is watched by the session that started it, with a Monitor whose filter prints progress, every failure state and a stall line after 10 minutes without change. A sub-agent never ends its turn holding its own background work, because a sub-agent is not reliably woken by its own background events: it runs the work in the foreground when it ends within 10 minutes, or starts it detached and hands back its pid, its log and the line that means it ended, so its starter watches it.

The alternative was advice only: `agent_close.py` used to write a parked sub-agent down and mention it on the starter's next tool call. That call never comes when the starter has gone quiet too, which is the common case: on 2026-12-09 a sub-agent sat idle for two hours on a finished dry run while nobody was told. So the rule is enforced in the shared hook. A sub-agent's stop while it holds background work is refused once; the starting session's stop is refused once per parked sub-agent until it arms a Monitor, has the work handed back or closes the agent. Each refusal happens once (`stop_hook_active` lets the second try through), so a session can never be trapped, and a workflow's agents are never refused because the workflow owns them.
