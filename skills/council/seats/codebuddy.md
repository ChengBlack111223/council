# Seat: codebuddy (CodeBuddy Code CLI, `codebuddy -p`)

Verified live on Windows 11 with CodeBuddy Code v2.189.0 (`@tencent-ai/codebuddy-code`).

## When this seat is used

In `ask.py`, `dialogue.py`, and `watch.py` (aliases: `codebuddy`, `cb`, `tencent`). It is **not** part of `runner.py`'s `PROVIDERS` tuple (`claude`, `codex`, `gemini`) yet, so formal plan-review `runner.py` roles remain unchanged.

## Launch and shim resolution

On Windows, npm installs a `.cmd` shim at `...\npm\codebuddy.cmd` wrapping `node_modules\@tencent-ai\codebuddy-code\bin\codebuddy`. `runner.py:cli_prefix("codebuddy")` unwraps `.cmd`/`.bat`/`.ps1` shims directly to `[node, ".../node_modules/@tencent-ai/codebuddy-code/bin/codebuddy"]` (never launching through `cmd.exe`), avoiding command-string quoting hazards.

## How `ask.py` calls it

- **Base flags:** `-p --output-format stream-json --verbose`
- **Prompt delivery:** standard input (`stdin`), written from the round's `rN-brief.md` file handle.
- **Model override:** `--model <id>` (omitted when not requested; persists across follow-ups).
- **Effort override:** `--effort <level>` (`minimal`, `low`, `medium`, `high`, `xhigh`, `max`).
- **Session resume:** `--resume <session_id>` (only continues if the terminal `result` event confirms the same `session_id`).
- **Extra abilities:** `--allow shell` is accepted only in write rounds (`standard`/`own`).

### Supported models (from `codebuddy --help` on v2.189.0)

`hy4std`, `hy4.1-flash`, `hy4.1-flash-paid`, `hy4flash-free`, `hy4flash`, `minimax-m4`, `minimax-m4-highspeed`, `qwen4-max`, `deepseek-v4.1-flash`, `deepseek-v4-pro`, `kimi-k3.2-flash`, `glm-5.4`, `glm-5.3`, `glm-5.3-flash`, `glm-5.3-flashx`, `glm-5.2`, `space-bunny`, `minimax-m3.1-flash`, `minimax-m3-pay`, `minimax-m2.7`, `kimi-k3.1-pro-highspeed`, `kimi-k3.1-pro`, `kimi-k3-2`, `kimi-k2.8-preview`, `step-5`, `mimo-v2.6-pro`.

(`hy4flash-free` and `hy4flash` may vary by account/release; `ask.py` forwards any `--model` string without hardcoding an enum.)

## Read rounds (critical defense-in-depth rule)

Verified trap on v2.189.0: `system/init.tools` **still lists all built-in tools** even when `--tools Read,Glob,Grep` is passed. Do not rely on `--tools` alone for read-only enforcement.

`ask.py` enforces layered defense-in-depth in read-only rounds:

1. `--tools Read,Glob,Grep,WebSearch,WebFetch`
2. `--disallowedTools Write,Edit,Bash,PowerShell,NotebookEdit,EnterWorktree,LeaveWorktree,ComputerUse,REPL,CronCreate,CronDelete,Agent,TeamCreate,CreateColleague`
3. `--strict-mcp-config`
4. `--setting-sources ""`
5. `--permission-mode dontAsk`
6. Per-round `--settings <rN-settings.json>` containing:
   ```json
   {
     "permissions": {
       "deny": ["Write(*)", "Edit(*)", "Bash(*)", "PowerShell(*)", "NotebookEdit(*)"]
     },
     "disableAllHooks": true
   }
   ```

## Write rounds (`--write <folder>`)

- **`standard` (default) and `locked`:** adds `Edit,Write` to `--tools` (plus `Bash` only with `--allow shell`), scopes `allow` rules to the read folders and the target write folder, keeps `--strict-mcp-config`, `--setting-sources ""`, `--permission-mode dontAsk`, `disableAllHooks: true`, and `--disallowedTools` blocking non-workspace/delegation tools (`Bash`/`PowerShell` remain denied unless `--allow shell` is passed).
- **`own`:** runs with the user's own CodeBuddy settings, connectors, MCP servers, and hooks; the runner settings file only adds folder `allow` rules. The write folder is a working directory, not a hard boundary.

## Wire format (`stream-json --verbose`)

JSONL events emitted on stdout and parsed by `ask.py` and `watch.py:parse_events`:

- `{"type":"system","subtype":"init","session_id":...,"model":...,"tools":[...],"mcp_servers":[]}`
- `{"type":"assistant","message":{"content":[{"type":"thinking","thinking":"..."},{"type":"text","text":"..."},{"type":"tool_use","id":...,"name":...,"input":{...}}]}}`
- `{"type":"system","subtype":"usage_update","_meta":{"codebuddy.ai/contextUsed":...,"codebuddy.ai/sessionCost":{"total":{"credits":...,"usage":{"inputTokens":...,"outputTokens":...}}}}}`
- `{"type":"result","subtype":"success","is_error":false,"result":"...","session_id":...,"duration_ms":...,"usage":{...},"modelUsage":{"<model>":{"contextWindow":...,"maxOutputTokens":...}}}`

`ask.py` trusts `session_id` only from the terminal `result` event (never from `init` alone) and captures `usage`, `context_used`, `credits`, `duration_ms`, and `modelUsage` metadata when present.
