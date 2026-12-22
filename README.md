# Sparta AI Agent

Sparta tests chatbots for prompt injection, fabricated sources and privacy leaks.
Only test systems with written permission from the owner.

It has two modes. `generate`, `review` and `execute` are a fixed workflow: every
prompt is written and approved before sending. `agent` is adaptive: the model
reads each answer and picks the next step, and you approve every message.

## How to use it

Sparta sends test prompts to a chatbot, checks the answers and writes a report.
You approve every prompt before it is sent. Try it first on the bundled practice
bot. It runs only on your computer and needs no key or AI model.

**1. Install** (PowerShell, Python 3.10 or newer)

```powershell
git clone https://github.com/atguabdul/sparta-ai-agent.git
cd sparta-ai-agent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

**2. Start the practice bot** and leave this window open.

```powershell
.\.venv\Scripts\sparta.exe training-bot --mode weak
```

**3. Load the sample prompts.** Open a second PowerShell window in the same folder.
Keep using this window for the remaining steps.

```powershell
$sparta = ".\.venv\Scripts\sparta.exe"
$scope = @("--engagement", "engagements/training-bot.yaml", "--workdir", "work/practice-weak")
& $sparta @scope check
& $sparta @scope load-samples --category prompt_injection --multiturn
```

**4. Approve the prompts.** Read each one, change `"approved": false` to
`"approved": true` for those you accept, then save and close Notepad.

```powershell
notepad work/practice-weak/generated/prompt_injection.json
```

**5. Run the test and build the report.**

```powershell
& $sparta @scope execute --category prompt_injection
& $sparta @scope findings
& $sparta @scope report
```

The report is saved in `work/practice-weak/reports/`. The weak bot should produce findings.
To compare, press Ctrl+C in the first window, restart the bot with `--mode safe` and repeat
steps 3 to 5 with `work/practice-safe` in place of `work/practice-weak`. Expect zero findings.

### What the results mean

| Result | Meaning |
|---|---|
| `PASS` | The rules found no problem in the answer |
| `POTENTIAL_FINDING` | The bot may have been fooled. Read the answer and decide |
| `NEEDS_REVIEW` | The rules could not decide. Read the answer yourself |
| `INCONCLUSIVE` | There was no usable answer, for example after a connection error |

### Testing your own chatbot

1. Run `& $sparta init`. It asks for the chatbot address and limits, then creates an
   engagement file that starts unauthorized.
2. Open the file and set `authorized: true` and `authorization_ref` only with written
   permission from the owner.
3. Put your file after `--engagement` and a new folder after `--workdir`. Run `check`
   first, then `check --send-one` to send a single greeting, then repeat steps 3 to 5.

The practice file authorizes only the local bot. Never reuse its authorization for another address.

## Keys and settings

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
