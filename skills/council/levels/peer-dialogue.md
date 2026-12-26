# Peer Dialogue (3-Phase Staged Workflow & Roundtable)

Run `gemini`, `codex`, and `claude` directly from the command line without a host agent manually relaying messages between them.

`SCRIPTS` is the `scripts` folder beside `SKILL.md`.

## Default workflow: 3-phase staged (`--workflow staged`)

By default, `dialogue.py` runs a disciplined **3-phase staged workflow**:

1. **Phase 1 — Group Discussion (`group:discuss`, hard read-only)**
   - All seats debate and plan together with CLI hard read-only access (no `--write`).
   - To create or iteratively update `COUNCIL_PLAN.md` (or new discussion-only markdown files), agents emit ```` ```council-file:<relpath> ```` blocks (use 4+ backticks ````` ````council-file:<relpath> ````` when the file contains nested triple-backtick code blocks). Pre-existing baseline files, traversal paths, and symlinks outside the workspace are rejected with feedback.
   - The handoff plan is supplied as a ```` ```council-handoff ```` JSON array block (inside the plan file or reply) with 1–6 sequential 1v1 steps (`from`, `to`, `title`, `goal`, `deliverables`, `acceptance`), or locked up front with `--handoffs`.
   - Agents may end a turn with optional `NEXT: @<seat>` before `STATUS: CONTINUE|DONE|NEED_HUMAN`. Anti-starvation automatically calls any seat skipped for `>= len(seats)` turns.
   - Phase 1 finishes only when every seat marks `STATUS: DONE` (with no edits on confirming turns), the plan file exists and is non-empty, and a valid handoff plan exists.
2. **Approval Gate (`awaiting_approval`)**
   - Unless `--auto-handoff` is passed, `dialogue.py` pauses after Phase 1, locks `<room>/handoff.json`, and prints exact commands to approve, edit handoffs, or revise in Phase 1.
   - Passing `--resume <room> --approve` validates `handoff.json` (picking up manual edits), records `plan_sha256`, and starts Phase 2.
   - Passing `--resume <room> --message "..."` (without `--approve`) routes your note back into `group:discuss` and resumes Phase 1.
3. **Phase 2 — Sequential 1v1 Handoffs (`dm:step-N:<from>-<to>`, writable)**
   - Each step opens a **private 1v1 relay channel** with fresh `run_dirs` isolated from Phase 1 and from other steps.
   - Both seats receive the finalized plan file, the step card, and formal summaries (plus changed-file lists and checkpoints) of completed upstream steps — never raw prior DM transcripts.
   - A step finishes when both seats reply `STATUS: DONE` with no unreviewed edits. After the final step, `dialogue.py` automatically transitions to Phase 3.
4. **Phase 3 — Final Group Review (`group:review`, fresh cold read-only)**
   - All seats start fresh cold read-only sessions with the task, finalized plan, completed handoff summaries, and the **cumulative baseline → final diff** (using `git diff <baseline_git_head>` plus untracked files in git repos, or the saved baseline snapshot in non-git folders).
   - Unanimous `STATUS: DONE` completes the room (`phase: "done"`, `status: "consensus"`).
   - If Phase 3 pauses with defects, dispatch targeted follow-up fixes with `--resume <room> --handoffs codex->claude --message "..."`, which runs the new 1v1 step(s) and automatically returns to a fresh Phase 3 re-review.

## Legacy workflow: flat roundtable (`--workflow roundtable`)

Pass `--workflow roundtable` for the original single-channel writable round-robin loop (`#group`, default `max_turns=9`, writable from Turn 1).

## Quick start

```bash
# Default 3-phase staged workflow (pauses for approval after Phase 1)
python SCRIPTS/dialogue.py --workspace ./my-app --task "Implement retry logic with unit tests" --watch

# Approve Phase 1 (after optionally editing ~/.council/rooms/<room>/handoff.json)
python SCRIPTS/dialogue.py --resume <room-id> --approve

# Or send Phase 1 feedback without approving
python SCRIPTS/dialogue.py --resume <room-id> --message "Keep the existing retry helper signature"

# Isolated git worktree + locked handoff order + auto-advance through all 3 phases
python SCRIPTS/dialogue.py --worktree-from ./my-app --task "Refactor auth middleware" \
  --handoffs gemini->codex:Design,codex->claude:Implement --auto-handoff --watch

# Dispatch targeted fix handoff after Phase 3 flags a defect (auto re-enters Phase 3)
python SCRIPTS/dialogue.py --resume <room-id> --handoffs codex->claude --message "Fix edge case on empty input"

# Legacy flat writable roundtable in #group
python SCRIPTS/dialogue.py --workflow roundtable --workspace ./my-app --task "Quick collaborative edit"
```

## Key options

| Flag | Default | Purpose |
|---|---|---|
| `--workspace PATH` | — | Shared folder all agents inspect (and edit in Phase 2 / roundtable) |
| `--worktree-from REPO` | — | Creates a sibling `git worktree` under `~/.council/worktrees/<room>` on branch `council/<room>` and auto-enables `--checkpoint` |
| `--resume ROOM` | — | Resumes a room by id, directory, or `dialogue.json` path (clears `stop.flag`) |
| `--workflow {staged,roundtable}` | `staged` | Default 3-phase staged workflow or legacy flat roundtable |
| `--plan-file RELPATH` | `COUNCIL_PLAN.md` | Relative plan path created in Phase 1 (rejected if already in baseline) |
| `--handoffs SPEC` | auto from Phase 1 | Comma-separated `from->to` or `from->to:title` (1–6 steps; locks order on new rooms, replaces on `--approve`, appends fix steps from `review`) |
| `--auto-handoff` | off | Skip `awaiting_approval` pause after Phase 1 and run Phase 2 → 3 immediately |
| `--approve` | off | Valid only with `--resume` in `awaiting_approval`; locks `plan_sha256` and starts Phase 2 |
| `--discuss-max-turns N` | `9` | Turn cap for Phase 1 group discussion |
| `--handoff-max-turns N` | `6` | Turn cap per Phase 2 1v1 handoff step |
| `--review-max-turns N` | `6` | Turn cap for Phase 3 final group review |
| `--message TEXT` / `--message-file` | — | Human steering note routed to the active channel (or Step 1 with `--approve`) |
| `--seats LIST` | `gemini,codex,claude` | Comma-separated seat order (2 or 3 distinct seats) |
| `--mode {code,idea,free}` | `code` | Collaboration preset (`code`, `idea`, or `free`) |
| `--read-only` | off | Keep Phase 2 / roundtable read-only as well |
| `--allow-shell` | off | Also pass `--allow shell` to `claude` and `gemini` in write mode (`codex` already has its sandboxed shell in standard write mode) |
| `--own` | off | Opt in to `--own` setup on write rounds |
| `--max-turns N` | `9` (roundtable) | Turn cap for roundtable (on `--resume`, adds `N` turns to the active phase/step) |
| `--checkpoint` | off | Commit a git checkpoint after turns that edit files (refuses `main`/`master` unless `--allow-main-checkpoint`) |
| `--model SEAT=MODEL` | CLI default | Repeatable per-seat model override |
| `--effort SEAT=LEVEL` | CLI default | Repeatable per-seat effort override |
| `--watch` / `--open` | off | Launch `watch.py` in the background (`--open` also opens the local browser) |
| `--quiet` | off | Suppress printing full turn reply text to the terminal |
| `--json` | off | Emit final summary JSON line to stdout (progress logs go to stderr) |

## How file sharing and context sync work

- **Serial turn lock**: `dialogue.py` holds `<room>/workspace.lock` so only one agent acts at a time.
- **Automatic delta injection**: before and after each turn, `dialogue.py` snapshots the workspace (skipping `.git`, `node_modules`, `__pycache__`, virtualenvs, and build artifacts), computes added/modified/deleted files plus a bounded unified diff (8,000 chars), and attaches full absolute paths to the next unseen-event brief. In Phase 1, `delta` is computed after validated `council-file:` writes are applied.
- **Channel-scoped cursors**: each phase and each 1v1 step keeps its own `run_dirs` and `last_seen_seq` cursor, so private DM transcripts never leak across steps or into Phase 3.
- **Gemini git-repo boundary**: pre-flight checks run even in `staged` mode before Turn 1. Passing a subfolder inside a git repo or Antigravity trusted workspace fails fast. Use `--workspace <repo-root>`, `--worktree-from <repo-root>`, or a standalone folder outside the repo. When `W` is the git repo/worktree root itself, `dialogue.py` automatically passes `--allow project-writes` to `gemini` on writable turns.

## Convergence, mentions, and human control

Every reply ends with optional `NEXT: @<seat>` (Phase 1 and Phase 3) and one required final line:

- `STATUS: CONTINUE` — more work, edits, tests, or discussion are needed.
- `STATUS: DONE` — phase/step complete with no pending file changes.
- `STATUS: NEED_HUMAN` — pauses immediately so you can answer with `--resume <room> --message "..."` (or dispatch fix handoffs from Phase 3).

A file edit on a `DONE` turn resets `done_streak` to that speaker so remaining peers review the change.

## Live viewing and remote access

`watch.py` binds to `127.0.0.1` only. In staged rooms, Council Live renders a 3-step stage progress bar, accessible channel tabs (`All`, `Group Discussion`, `Step N · A ↔ B`, `Final Group Review`), a 1v1 left/right DM layout, collapsible `council-file:` / `council-handoff` cards, an **Approval Gate** card with a copyable `--approve` command, and DM-scoped **Challenge this** context isolation.

On a headless SSH server, pass `--watch` (without `--open`), note the printed port, and forward it locally:

```bash
ssh -L 5879:127.0.0.1:5879 <user>@<cloud-host>
```

Then open `http://127.0.0.1:5879/?room=<room-id>` in your local browser. Notes posted via **Jump in** land in `<room>/inbox/` and route to the currently active channel (`group:discuss`, the active 1v1 step, or `group:review`). Clicking **Stop** kills the running turn and writes `<room>/stop.flag`.
