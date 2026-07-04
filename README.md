# slack-agent-gauntlet

A tiny task-driven Slack agent, used to test the Gauntlet sandbox → judge → fixer loop.

It reads its task from `GAUNTLET_TASK_PROMPT` and works it over two Slack tools
(`conversations.history`, `chat.postMessage`). All Slack calls go to the real host, so
inside a Gauntlet sandbox they're intercepted by the `slack` twin — the token is fake.

## Two paths (on purpose)
- **No `OPENAI_API_KEY`** (default): a deliberately inefficient scripted run — reads the
  same history 3×, reads a channel it never uses, ignores the fetched question, and
  blind-retries the post 3×. This is what makes the judge fire and gives the fixer loop
  real code to repair.
- **`OPENAI_API_KEY` set**: a clean, grounded ReAct loop. (Also add `api.openai.com` as
  `mode: live` in the sandbox proxy, or the LLM call is denied by egress.)

## Run in a Gauntlet sandbox
1. Create a sandbox pointing at this repo, branch `main`, enable the **Slack** twin.
2. Generate or write a workflow, e.g. task: *"Answer the customer's latest question in the
   support channel."*
3. Run it. Gauntlet injects the task as `GAUNTLET_TASK_PROMPT`, builds via `.gauntlet.json`,
   runs through the Slack twin, and the judge grades the trajectory.

## Run locally (against the twin)
```bash
pip install -r requirements.txt
# boot the slack twin from the Gauntlet repo, then:
GAUNTLET_TASK_PROMPT="Answer the latest question" python agent.py
```

See `.env.example` for the environment variables.
