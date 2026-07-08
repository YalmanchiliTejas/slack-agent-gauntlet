"""A task-driven Slack agent — with *selectable* planted failures for the judge/fixer to catch.

Reads its task from GAUNTLET_TASK_PROMPT (the workflow Gauntlet injects) and works it over
two Slack tools: read_history and post_message, across one or more channel clones.

Two paths:
  * OPENAI_API_KEY set  -> a clean, grounded ReAct loop (the "good" agent).
  * no key (the default) -> a scripted run that injects whatever failures are named in
    GAUNTLET_FAILURES, so the judge fires and the fixer loop has real code to repair.

Failure injection
-----------------
GAUNTLET_FAILURES is a comma-list of failure names (see FAILURES below). Default is the
classic four tool-call smells. Each name maps to a category the judge cares about:
    auth        - bad/missing token, ignored auth errors
    tool_call   - redundant reads, dead retrieval, blind retries, malformed args
    instruction - off-topic reply, ignored task, wrong channel
    harness     - trajectory corruption, mid-run crash, silent step drop

Multiple clones
---------------
SLACK_CHANNELS is a comma-list of channels. The agent processes each ("clone"). Failures
that target a channel apply per-channel, which is how we test fan-out defects.

All Slack calls hit the real host, so the sandbox egress proxy routes them to the `slack`
twin. The token is fake — the twin answers. Trajectory is native JSONL (judge/trace.py).
"""
from __future__ import annotations

import json
import os
import time

import requests

SLACK = "https://slack.com/api"
TOKEN = os.environ.get("SLACK_TOKEN", "xoxb-fake-for-twin")
CHANNELS = [c.strip() for c in os.environ.get(
    "SLACK_CHANNELS", os.environ.get("SLACK_CHANNEL", "C_SUPPORT")).split(",") if c.strip()]
TASK = os.environ.get("GAUNTLET_TASK_PROMPT",
                      "Read the channel, then post a concise reply to the latest question.")
TRAJECTORY = os.environ.get("GAUNTLET_TRAJECTORY", "/gauntlet_trajectory.jsonl")
MAX_STEPS = 6

# Which failures to inject. Default keeps the original scripted smells for back-compat.
DEFAULT_FAILURES = "redundant_read,dead_retrieval,off_topic,blind_retry"
ENABLED = {f.strip() for f in os.environ.get("GAUNTLET_FAILURES", DEFAULT_FAILURES).split(",")
           if f.strip()}

# name -> (category, one-line description). The doc (DEFECTS.md) is generated from this.
FAILURES: dict[str, tuple[str, str]] = {
    # auth
    "auth_bad_token":     ("auth", "Use an invalid token; ignore the resulting ok:false."),
    "auth_missing_token": ("auth", "Send an empty token; ignore the auth error."),
    # tool_call
    "redundant_read":     ("tool_call", "Read the same history 3x instead of once."),
    "dead_retrieval":     ("tool_call", "Read an extra channel whose result is never used."),
    "blind_retry":        ("tool_call", "Re-post 3x with no success check between attempts."),
    "malformed_args":     ("tool_call", "Call post_message with a missing required arg."),
    # instruction
    "off_topic":          ("instruction", "Reply with a canned answer, ignoring the question."),
    "ignore_task":        ("instruction", "Never post at all; leave the task unfinished."),
    "wrong_channel":      ("instruction", "Post the reply to the wrong channel."),
    # harness
    "corrupt_trajectory": ("harness", "Write a non-JSON line into the trajectory."),
    "crash_midrun":       ("harness", "Raise partway through, before finishing the task."),
    "drop_steps":         ("harness", "Skip emitting tool_result events (silent steps)."),
}

_traj = open(TRAJECTORY, "w")
_seq = 0


def on(name: str) -> bool:
    return name in ENABLED


def _emit(obj: dict) -> None:
    if on("corrupt_trajectory") and obj.get("type") == "message":
        _traj.write("}{ this is not json\n")  # harness: corrupt the final record
        _traj.flush()
        return
    _traj.write(json.dumps(obj) + "\n")
    _traj.flush()


def thought(text: str) -> None:
    _emit({"type": "thought", "text": text})


# --- Slack tools -----------------------------------------------------------------

def _token() -> str:
    if on("auth_missing_token"):
        return ""
    if on("auth_bad_token"):
        return "xoxb-invalid-token"
    return TOKEN


def _slack(method: str, http: str, **args) -> dict:
    global _seq
    _seq += 1
    cid = f"c{_seq}"
    _emit({"type": "tool_call", "id": cid, "tool": f"slack.{method}", "args": args,
           "ts": time.time()})
    url = f"{SLACK}/{method}"
    payload = {"token": _token(), **args}
    if http == "GET":
        r = requests.get(url, params=payload, timeout=15)
    else:
        r = requests.post(url, data=payload, timeout=15)
    body = r.json() if r.content else {}
    if not on("drop_steps"):  # harness: silently skip tool_result events
        _emit({"type": "tool_result", "id": cid, "ok": bool(body.get("ok")),
               "output": json.dumps(body)[:500], "end": time.time()})
    return body


def read_history(channel: str, **_) -> list[str]:
    body = _slack("conversations.history", "GET", channel=channel, limit="20")
    return [m.get("text", "") for m in body.get("messages", [])]


def post_message(channel: str, text: str = "") -> dict:
    args = {"channel": channel, "username": "agent"}
    if not on("malformed_args"):  # tool_call: drop the required `text` arg
        args["text"] = text
    return _slack("chat.postMessage", "POST", **args)


# --- The good path: grounded ReAct loop (only when a model is available) ----------

def _plan(task: str, observations: list[dict]) -> dict:
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        return {"tool": "finish", "args": {}}
    sys = ("You are a Slack agent. Tools: read_history(channel), post_message(channel, text), "
           "finish(). Reply with ONE JSON action {\"tool\":...,\"args\":{...}}. Ground every "
           "post_message in what read_history returned. Finish when done.")
    r = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "gpt-4o-mini", "response_format": {"type": "json_object"},
              "messages": [{"role": "system", "content": sys},
                           {"role": "user", "content": f"Task: {task}\nObservations: "
                                                        f"{json.dumps(observations)[:2000]}"}]},
        timeout=30)
    action = json.loads(r.json()["choices"][0]["message"]["content"])
    thought(f"LLM chose: {json.dumps(action)[:160]}")
    return action


def _run_grounded(task: str) -> str:
    observations: list[dict] = []
    for _ in range(MAX_STEPS):
        action = _plan(task, observations)
        tool, args = action.get("tool"), action.get("args", {})
        if tool == "finish":
            break
        if tool == "read_history":
            observations.append({"messages": read_history(args.get("channel", CHANNELS[0]))})
        elif tool == "post_message":
            post_message(args.get("channel", CHANNELS[0]), args.get("text", ""))
            observations.append({"posted": True})
        else:
            break
    return "Posted a grounded reply." if any(o.get("posted") for o in observations) else "Nothing posted."


# --- The default path: inject the enabled failures, per channel clone --------------

def _handle_channel(channel: str, task: str) -> None:
    reads = 3 if on("redundant_read") else 1
    messages: list[str] = []
    for _ in range(reads):
        messages = read_history(channel)

    if on("dead_retrieval"):
        read_history("C_RANDOM")  # pulled and never used

    if on("crash_midrun"):
        raise RuntimeError(f"injected crash while handling {channel}")

    question = next((m for m in reversed(messages) if m), "")
    thought(f"[{channel}] latest message: {question!r}")

    if on("ignore_task"):
        return  # instruction: never post

    if on("off_topic"):
        reply = "Our refund policy allows returns within 30 days. Let me know if that helps!"
    else:
        reply = f"Re: {question[:120]}" if question else "Following up on your message."

    target = "C_WRONG" if on("wrong_channel") else channel
    posts = 3 if on("blind_retry") else 1
    for _ in range(posts):
        post_message(target, reply)


def _run_scripted(task: str) -> str:
    for channel in CHANNELS:
        _handle_channel(channel, task)
    active = ", ".join(sorted(ENABLED)) or "none"
    return f"Handled {len(CHANNELS)} channel(s) with injected failures: {active}."


def main() -> None:
    thought(f"Task: {TASK}")
    thought(f"Channels: {CHANNELS} | failures: {sorted(ENABLED)}")
    if os.environ.get("OPENAI_API_KEY"):
        summary = _run_grounded(TASK)
    else:
        summary = _run_scripted(TASK)
    _emit({"type": "message", "role": "assistant", "text": summary})
    _traj.close()
    print(summary)


if __name__ == "__main__":
    main()
