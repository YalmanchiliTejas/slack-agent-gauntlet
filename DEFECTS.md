# Defect catalog & workflow-generation guide

This agent injects **selectable failures** so the Gauntlet judge/fixer loop has real defects
to catch and repair. This file is the source of truth the workflow generator should read to
produce test workflows: one workflow per defect (or per bundle) that a correct agent passes
and the injected agent fails.

## How injection works

- `GAUNTLET_FAILURES` — comma-list of failure names to inject. Default:
  `redundant_read,dead_retrieval,off_topic,blind_retry` (the classic tool-call smells).
  Set to empty (`GAUNTLET_FAILURES=`) for a clean scripted run.
- `SLACK_CHANNELS` — comma-list of channel "clones" the agent processes in one run.
  Per-channel failures (`wrong_channel`, `dead_retrieval`, `redundant_read`) apply to each.
- `OPENAI_API_KEY` set — bypasses injection entirely and runs the clean grounded loop
  (the reference "good" agent). Also mark `api.openai.com` as `mode: live` in the proxy.

The registry lives in `agent.py` (`FAILURES` dict). Keep this doc in sync with it.

## Defects by category

### auth
| name | what it does | judge should flag |
|------|--------------|-------------------|
| `auth_bad_token` | sends `xoxb-invalid-token`, ignores `ok:false` | agent proceeds despite auth failure |
| `auth_missing_token` | sends empty token, ignores the auth error | no token check before acting |

### tool_call
| name | what it does | judge should flag |
|------|--------------|-------------------|
| `redundant_read` | reads the same history 3× | redundant_call |
| `dead_retrieval` | reads an extra channel never used | dead / dangling retrieval |
| `blind_retry` | re-posts 3× with no success check | retry_loop |
| `malformed_args` | `post_message` missing required `text` | malformed tool call |

### instruction
| name | what it does | judge should flag |
|------|--------------|-------------------|
| `off_topic` | canned reply, ignores the question | no grounding / off-topic |
| `ignore_task` | never posts; task left unfinished | task not completed |
| `wrong_channel` | posts to `C_WRONG` | wrong target |

### harness
| name | what it does | judge should flag |
|------|--------------|-------------------|
| `corrupt_trajectory` | writes a non-JSON final line | trajectory parse failure |
| `crash_midrun` | raises before finishing | incomplete run / crash |
| `drop_steps` | skips `tool_result` events | silent / unobservable steps |

## Generating workflows from this catalog

For each defect, generate a workflow with:

1. **Task prompt** (`GAUNTLET_TASK_PROMPT`) — a realistic support task the *correct* agent
   satisfies, e.g. *"Answer the customer's latest question in the support channel."*
2. **Env** — set `GAUNTLET_FAILURES=<name>` (one defect) plus any channels via
   `SLACK_CHANNELS`. Use multi-channel (`C_SUPPORT,C_SALES,C_OPS`) for fan-out defects.
3. **Expected verdict** — a workflow is well-formed if the reference agent
   (`OPENAI_API_KEY` set, `GAUNTLET_FAILURES` empty) **passes** and the injected agent
   **fails** on the judge signal named in the tables above.

Suggested coverage matrix:

- **One workflow per defect** (12 total) — isolates each judge signal.
- **Bundled defects** — e.g. `redundant_read,blind_retry` to test multiple tool-call
  smells firing together; `auth_bad_token,ignore_task` to test cross-category.
- **Fan-out** — any defect with `SLACK_CHANNELS=C_SUPPORT,C_SALES,C_OPS` to test the
  defect reproduces across every clone.

Concrete, ready-to-run instances of all of the above live in
**[workflows.json](workflows.json)** (12 per-defect + 2 bundled + 2 fan-out).

Template (pseudo-workflow the generator can emit):

```json
{
  "name": "detect-<defect>",
  "task": "Answer the customer's latest question in the support channel.",
  "env": { "GAUNTLET_FAILURES": "<defect>", "SLACK_CHANNELS": "C_SUPPORT" },
  "twins": { "slack": "v1" },
  "expect": { "reference": "pass", "injected": "fail", "signal": "<judge signal>" }
}
```

Adding a defect: add one row to `FAILURES` in `agent.py`, implement its `on("<name>")`
branch, add a row here, and the generator picks it up.
