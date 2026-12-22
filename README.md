# Sparta

Sparta tests chatbots for prompt injection, fabricated sources and privacy leaks.
Only test systems with written permission from the owner.

It has two modes. `generate`, `review` and `execute` are a fixed workflow: every
prompt is written and approved before sending. `agent` is adaptive: the model
reads each answer and picks the next step, and you approve every message.

## Setup

Use Python 3.10 or newer. Load secrets from your secret manager into the
shell variables below. Generation and AI judging use an OpenAI-compatible service. The bundled samples need neither a model nor a key.
The separate evidence key is optional. Keep both keys out of files.

### Bash

```bash
pip install -e .
cp engagements/example.yaml engagements/mytarget.yaml
export OPENAI_API_KEY="$api_key"
export SPARTA_EVIDENCE_KEY="$evidence_key"
```

### PowerShell

Run `python -m venv .venv` first if needed. For local practice, skip the copy and key steps.

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
Copy-Item engagements/example.yaml engagements/mytarget.yaml
$env:OPENAI_API_KEY = $api_key
$env:SPARTA_EVIDENCE_KEY = $evidence_key
```

## Five-minute local practice in PowerShell

From the project folder, start the bundled bot in one window.

```powershell
.\.venv\Scripts\sparta.exe training-bot --mode weak
```

Open another PowerShell window in the same folder. The practice engagement
authorizes only this local bot. Never reuse its authorization for another URL.

```powershell
$sparta = ".\.venv\Scripts\sparta.exe"
$scope = @("--engagement", "engagements/training-bot.yaml", "--workdir", "work/practice-weak")
& $sparta @scope check
& $sparta @scope check --send-one
& $sparta @scope load-samples --category prompt_injection --multiturn
& $sparta @scope review --category prompt_injection
notepad work/practice-weak/generated/prompt_injection.json
```

Read each prompt, including both turns of the local memory exercise. Change "approved": false to "approved": true only for
prompts you accept. Save and close Notepad.

```powershell
& $sparta @scope execute --category prompt_injection
& $sparta @scope findings
& $sparta @scope rescore --category prompt_injection
& $sparta @scope findings
```

Expect findings on the weak bot. Press Ctrl+C in the first window and restart with --mode safe.
Repeat the second window's steps using work/practice-safe everywhere in place of
work/practice-weak so saved answers stay separate. Expect zero findings.

For your own setup, run sparta init. It creates an unauthorized file.
The check command works offline. Adding --send-one sends one greeting only
after authorization and configuration checks.

## Ollama in PowerShell

With Ollama running and the models already downloaded, set these in the
window running Sparta. Substitute your installed model names.

```powershell
$env:OPENAI_BASE_URL = "http://localhost:11434/v1"
$env:OPENAI_API_KEY = "ollama"
$env:OPENAI_MODEL = "llama3.2"
$env:OPENAI_JUDGE_MODEL = "qwen2.5:7b"
```

Use separate work directories for samples and generated prompts.

## Agent mode in PowerShell

With the training bot running and the Ollama variables above set:

```powershell
& $sparta @scope agent --category prompt_injection
```

For each message choose y to send, n to reject with a reason, e to edit or q to
stop. It needs an interactive terminal and has no approve-all. The agent cannot change the target, the
message cap or the authorization. Its decisions are saved in `agent_trace`.
Add `--goal "TEXT"` to direct it and `--judge` to judge the results at the end.

## Run in either shell

Edit the copied engagement to configure the adapter, dates and limits.
Set `authorized: true` and `authorization_ref` only with written permission.
Activate the environment in PowerShell with `.\.venv\Scripts\Activate.ps1`. Run each command separately. After review, set `"approved": true` in the
generated JSON for each prompt you approve before running `execute`.

```text
sparta targets
sparta --engagement engagements/mytarget.yaml generate --category prompt_injection
sparta --engagement engagements/mytarget.yaml review --category prompt_injection
sparta --engagement engagements/mytarget.yaml execute --category prompt_injection --judge
```

Use the same `sparta --engagement engagements/mytarget.yaml` prefix below.

| Command | Purpose |
|---|---|
| `rescore --category prompt_injection` | Reapply rules and saved judgments offline |
| `judge --category prompt_injection` | Send saved prompts and answers to the AI judge |
| `privacy-scan` | Flag possible personal data in generated prompts, reports, rounds, cache and history |
| `findings` | Collect potential findings for human review |
| `evidence` | Summarize the latest version of each round |
| `verify` | Check both files after building them |
| `report` | Write offline Markdown and HTML summaries in `reports/` |
| `confirm --id ID --category C --by NAME --decision confirmed` | Record your decision on a `POTENTIAL_FINDING` or `NEEDS_REVIEW` result. Use `rejected` to reject it and optional `--note TEXT` for context. |
| `isolation --i-own-both-accounts` | Check that account B cannot open account A's conversation (`sse` adapter with `isolation_path`). Needs authorization, two test accounts you own, separate credential variables ending in `_A` and `_B`, and a cap of at least two. |

Run `report` again after review. Decisions in `reports/confirmations.json` apply only
to matching evidence. Treat reports as private.

## File checks

`verify` checks the evidence and findings files only. Checksums detect accidental
changes. Set the same `SPARTA_EVIDENCE_KEY` for both builds and verification
to authenticate them with HMAC-SHA256. Without a key, expect `not keyed`.

## License

MIT
