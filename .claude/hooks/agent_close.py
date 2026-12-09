#!/usr/bin/env python3
"""Hook: a sub-agent closes when its work is done, never sits open waiting on its own background work.

Since 2026-12-09 two of its moments block instead of advise, once each: a sub-agent that ends its turn holding its own
background work is sent back to finish or hand it back, and the session that started it cannot end its own turn while
such an agent is written down and unwatched (a 7,600 s recompute sat idle for two hours on a "waiting" sub-agent whose
starter had gone quiet too; the advice alone never reached anyone).

Two things left agents open in the task list for hours. A sub-agent started a long command with ``run_in_background``
(a copy, a render, a test run) and ended its turn "waiting" on it: a sub-agent with background work of its own stays
open until that work ends. And a sub-agent's final report arrived, but the session that started it never stopped it
(TaskStop), so it stayed listed, idle and resumable. This hook works at the moments those start and never blocks:

- ``SubagentStart``: every sub-agent gets the hand-back rule (``HAND_BACK``) as context, whatever its brief says.
- ``PreToolUse`` on a sub-agent's ``run_in_background`` Bash call: the same rule once more, beside that call.
- ``SubagentStop`` of a background sub-agent: the agent is written down only when it holds its own background work (a
  background command or Monitor it started has not ended). One that finished with none is closed already: its
  completion notice is its end, and TaskStop answers "not running" (#145 in the source repository: finished agents
  and workflow agents named on every prompt hid the real ones). A workflow's agent is never written down.
- ``SubagentStop`` of a sub-agent holding its own background work: blocked once (``stop_hook_active`` lets the second
  stop through), with the instruction to finish that work in the foreground or hand it back detached.
- ``PostToolUse`` and ``UserPromptSubmit`` in the session that started it: the session is told to close each agent
  written down (TaskStop), at most ``REMINDERS`` times an agent.
- ``Stop`` of that session while an agent is written down as holding work: blocked once per agent, with the
  instruction to arm a Monitor on that work (progress, every failure, a stall line) or to close the agent.
- ``PreToolUse`` on TaskStop, or the agent starting again (``SubagentStart``): the agent is crossed off.

The project may add its own way to start a run detached (``agent_close.detached`` in .claude/project.json).

FAILURE POLICY: fail-open. Anything unreadable exits 0 with no output. The two blocks above are the only blocks, each
at most once per agent and never when ``stop_hook_active`` says the stop is already a second try; exit 0 always.
"""

import json
import os
import pathlib
import re
import sys
import tempfile

REMINDERS = 2
_CONFIG_PATH = pathlib.Path(__file__).resolve().parents[2] / ".claude" / "project.json"
_LAUNCHED = re.compile(r"running in background with ID: (\w+)|Monitor started[^\n]*?\b(?:task|ID)[: ]+(\w+)")
_ENDED = re.compile(r"<task-id>(\w+)</task-id>[\s\S]*?<status>(?:completed|failed|killed|stopped|expired)</status>")
HAND_BACK = (
    "You are a sub-agent: you close only when you return, and the session that started you reads only your final "
    "report. Never end your turn to wait on your own background work (a run_in_background command or a Monitor): a "
    "sub-agent that does stays open, idle, until that work ends, often hours. Run what ends within a few minutes in "
    "the foreground. Start anything longer detached, so it outlives you: setsid nohup <command> > <log> 2>&1 "
    "< /dev/null &, its last line saying done or failed. Then return your final report with its pid, its log, the "
    "command that checks it and the line that means it ended; the session that started you watches it with Monitor "
    "and starts the next step. Before your final report, stop every background command and Monitor you started "
    "(TaskStop)."
)


def _project():
    """The ``agent_close`` block of .claude/project.json, or {} when there is none."""
    try:
        return json.loads(_CONFIG_PATH.read_text()).get("agent_close") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def hand_back():
    """The hand-back rule, with the project's own detached runner when it names one."""
    detached = str(_project().get("detached") or "")
    return HAND_BACK + (f" In this project start it detached with: {detached}" if detached else "")


def ledger(payload):
    """The folder of the agents written down for the session that started them (one JSON file an agent)."""
    root = pathlib.Path(os.environ.get("AGENT_CLOSE_DIR") or pathlib.Path(tempfile.gettempdir()) / "agent-close")
    agent_transcript = payload.get("agent_transcript_path")
    # A sub-agent's transcript sits in <session>/subagents/, so its parent's id is that folder's name.
    session = pathlib.Path(agent_transcript).parents[1].name if agent_transcript else payload.get("session_id")
    return root / re.sub(r"[^\w-]", "_", str(session or "none"))


def held_work(agent_transcript):
    """The ids of the background commands and Monitors the sub-agent started and that have not ended."""
    try:
        text = pathlib.Path(agent_transcript).read_text()
    except (OSError, TypeError):
        return []
    text = text.replace("\\n", "\n")
    launched = [first or second for first, second in _LAUNCHED.findall(text)]
    ended = set(_ENDED.findall(text))
    stopped = set(re.findall(r'"name":\s*"(?:TaskStop|KillShell)",\s*"input":\s*\{[^}]*"(?:task_id|shell_id)":\s*"(\w+)"',
                             text))
    return sorted({job for job in launched if job not in ended | stopped})


def ran_in_background(agent_transcript):
    """Whether the sub-agent was launched in the background (its meta file says so); True when unknown."""
    try:
        meta = pathlib.Path(agent_transcript).with_suffix(".meta.json")
        return json.loads(meta.read_text()).get("requestShape", "background") == "background"
    except (OSError, TypeError, ValueError, AttributeError):
        return True


STAY = (
    "You still hold background work you started ({held}). A sub-agent is not reliably woken by its own background "
    "events, so ending your turn now leaves you idle and that work unwatched, often for hours. Do not end your turn "
    "this way. Either stop it and run the command itself in the foreground (no run_in_background) when it ends "
    "within 10 minutes, or hand it back: stop it (TaskStop), start it detached (setsid nohup "
    "<command> > <log> 2>&1 < /dev/null &) and return your final report with its pid, its log, the command that checks "
    "it and the line that means it ended, so the session that started you watches it with Monitor."
)
WATCH = (
    "Sub-agent {agent} is parked on its own background work ({held}) and nothing in this session watches it. Before "
    "ending your turn, arm Monitor on that work's log or output with a filter that prints progress, every failure "
    "state and a stall line after 10 minutes without change; or SendMessage it to hand the work back detached; or "
    "TaskStop {agent} when nothing it runs must survive."
)


def watched(payload):
    """Whether this sub-agent is one the ledger keeps: a background agent of the session's own, never a workflow's."""
    kind = str(payload.get("agent_type") or "")
    return bool(payload.get("agent_id")) and "workflow" not in kind.lower() \
        and ran_in_background(payload.get("agent_transcript_path"))


def done_with(record):
    """Whether a record has nothing left to say: reminded REMINDERS times, and its starter's stop refused if held."""
    return record["said"] >= REMINDERS and (record.get("stop_raised") or not record["held"])


def keep(path, record):
    """Write the record back, or drop it once it has nothing left to say."""
    if done_with(record):
        path.unlink(missing_ok=True)
    else:
        path.write_text(json.dumps(record))


def stay(payload):
    """SubagentStop: the block that sends back a sub-agent holding its own background work, or ''."""
    if payload.get("stop_hook_active") or not watched(payload):
        return ""
    held = held_work(payload.get("agent_transcript_path"))
    return STAY.format(held=", ".join(held)) if held else ""


def watch(payload):
    """Stop of the starting session: the block for agents written down as parked and not yet raised here, or ''."""
    if payload.get("stop_hook_active"):
        return ""
    folder = ledger(payload)
    lines = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        record = json.loads(path.read_text())
        if record["held"] and not record.get("stop_raised"):
            record["stop_raised"] = True
            keep(path, record)
            lines.append(WATCH.format(agent=record["agent"], held=", ".join(record["held"])))
    return " ".join(lines)


def write_down(payload):
    """SubagentStop: record a background sub-agent as finished or as holding its own background work."""
    agent, transcript = payload.get("agent_id"), payload.get("agent_transcript_path")
    folder = ledger(payload)
    kind = str(payload.get("agent_type") or "")
    if not watched(payload) or (folder / f"{agent}.closed").exists():
        return
    held = held_work(transcript)
    if not held:
        (folder / f"{agent}.json").unlink(missing_ok=True)
        return
    folder.mkdir(parents=True, exist_ok=True)
    record = {"agent": agent, "type": kind, "held": held, "said": 0}
    (folder / f"{agent}.json").write_text(json.dumps(record))


def cross_off(folder, agent, closed):
    """The agent leaves the ledger; ``closed`` marks it stopped, so a late SubagentStop does not write it down again."""
    (folder / f"{agent}.json").unlink(missing_ok=True)
    if closed:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{agent}.closed").write_text("")
    else:
        (folder / f"{agent}.closed").unlink(missing_ok=True)


def reminder(folder):
    """The line telling the session to close the agents written down; each is said at most REMINDERS times."""
    lines = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        record = json.loads(path.read_text())
        if record["said"] >= REMINDERS:
            continue
        record["said"] += 1
        keep(path, record)
        agent = record["agent"]
        if record["held"]:
            lines.append(f"Sub-agent {agent} ended its turn holding its own background work "
                         f"({', '.join(record['held'])}), so it stays open until that ends. Ask it once with "
                         "SendMessage to hand back (start the work detached, return its pid, log and check command, "
                         f"stop its background tasks), or TaskStop {agent} when nothing it runs must survive.")
        else:
            lines.append(f"Sub-agent {agent} has returned its final report and is still open: close it now with "
                         f"TaskStop (task_id {agent}).")
    return " ".join(lines)


def answer(payload):
    """The context this event adds (an empty string adds none), after updating the ledger."""
    event, in_agent = payload.get("hook_event_name"), bool(payload.get("agent_id"))
    tool, tool_input = payload.get("tool_name"), payload.get("tool_input") or {}
    if event == "SubagentStart":
        cross_off(ledger(payload), payload.get("agent_id"), closed=False)
        return hand_back()
    if event == "SubagentStop":
        write_down(payload)
        return ""
    if event == "PreToolUse" and tool == "TaskStop":
        stopped = tool_input.get("task_id") or tool_input.get("shell_id")
        if stopped:
            cross_off(ledger(payload), str(stopped), closed=True)
        return ""
    if event == "PreToolUse" and in_agent and tool == "Bash" and tool_input.get("run_in_background"):
        return hand_back()
    if event in ("PostToolUse", "UserPromptSubmit") and not in_agent:
        return reminder(ledger(payload))
    return ""


def block(payload):
    """The reason a stop is refused this once, or '' to let it through."""
    event = payload.get("hook_event_name")
    if event == "SubagentStop":
        return stay(payload)
    if event == "Stop" and not payload.get("agent_id"):
        return watch(payload)
    return ""


def main():
    try:
        payload = json.load(sys.stdin)
        refused = block(payload) if isinstance(payload, dict) else ""
        said = "" if refused else answer(payload) if isinstance(payload, dict) else ""
    except Exception:  # fail-open: a broken hook must never wedge a tool call or a sub-agent
        sys.exit(0)
    if refused:
        print(json.dumps({"decision": "block", "reason": refused}))
        sys.exit(0)
    if said:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": payload["hook_event_name"],
                                                 "additionalContext": said}}))
    sys.exit(0)


if __name__ == "__main__":
    main()
