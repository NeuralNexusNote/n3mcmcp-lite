# N3MemoryCore MCP-Lite v2.3.4 [Volatile Memory — hooks for Claude Code, MCP for other apps]
> A NeuralNexusNote™ product — **Lite (ephemeral) build**

> **What is this variant?** The Lite build is the free, marketplace-targeted edition of N3MemoryCore MCP. Storage is **Redis Stack (RediSearch)**, every entry carries a **7-day TTL**, and nothing persists beyond that window. Think of it as working memory — the **Pro build** uses SQLite + sqlite-vec to store memories permanently.
>
> **What it is made of**: MCP-Lite = N3MC-Free + MCP, with Redis as the database. Concretely: Lite's own search and save rules (this document, §3), plus Free's hooks, resident server and CLI (§3.15, §12, §13), plus a thin MCP entry for applications without hooks (§4.6). Free and Lite keep separate search and save rules.
>
> **Who is this for?** Claude Code users (through **hooks** — every message and reply is saved and searched automatically) and users of other MCP-compatible applications such as the Claude desktop app (through **MCP**), who want searchable, short-lived memory shared across sessions within a 7-day window.
>
> **Transport**: Claude Code: hooks and a CLI that talk to a resident server on `127.0.0.1` over HTTP. Other applications: Model Context Protocol over stdio (JSON-RPC) to a thin MCP entry, which forwards to the same resident server. Tested environment: Windows 11 with Python 3.12 and Redis Stack 7.x (the 1.x versions were also tested on Ubuntu). macOS is not a target.

## ⚠️ Disclaimer & Distribution Terms

This software and specification are provided **"AS-IS"** without warranty of any kind.

- **No Support**: The author provides no bug fixes, answers to questions, or guarantees of operation.
- **No Warranty / No Liability**: The author shall not be liable for any damages arising from use of this software, including but not limited to data loss, business interruption, or third-party claims.
- **Use at Your Own Risk**: You assume full responsibility for your use of this software.
- **Right to Change**: The author may modify or discontinue this software at any time without notice.

By using this software, you agree to the terms above.

- **License**: Apache License 2.0. See the `LICENSE` file for details.

> **Removal (Uninstall)**: Ask the AI "Please remove N3MC Lite" so that the hook entries are removed too, or do it yourself: (1) plugin users: `/plugin uninstall n3mc-workingmemory@neuralnexusnote`; pip users: remove the two entries of `~/.claude/settings.json` whose command runs `n3mc-lite-hook` / `n3mc-lite-stop-hook`; (2) stop the resident server: `n3mc-lite --stop-server` (or end the process whose command line contains `n3mc_mcp.cli` and `--run-server`); (3) `pip uninstall n3memorycore-mcp-lite` removes the package; (4) stop and delete the Redis container (`docker rm -f redis-stack`) to erase all stored memories instantly; (5) delete `${N3MC_DATA_DIR}` (default `~/.n3mc-workingmemory/`) to remove `config.json`, `audit.log` and the other files of §7; (6) remove the `n3mc-workingmemory` entry from the Claude desktop app's config file. `.claude/rules/n3mc-lite-behavior.md` in your project folders can be deleted by hand.
>
> **Backup?** The Lite build is **not designed to be backed up**. Entries vanish on a 7d rolling window; if you need durable memory, the **Pro build** offers persistent storage.

> **For implementation questions**: While the author cannot be contacted for support, you can load this specification into Claude and ask questions directly — Claude can assist with implementation and customization.

---

## Lite: Volatile Memory

This section captures the tradeoffs unique to the Lite build; the rest of the specification deliberately reuses the Pro-build structure so AI-driven regeneration stays simple.

| Property               | Lite (this spec)                         | Pro (separate spec)                    |
| ---------------------- | ----------------------------------------- | -------------------------------------- |
| Storage engine         | Redis Stack (RediSearch module)           | SQLite + sqlite-vec (local file)       |
| Durability             | **7 d TTL per entry**, ephemeral         | Permanent, disk-persistent             |
| Disk footprint         | `config.json` (< 1 KB); also the hook's `audit.log` (raw prompts and replies, rotated at 50 MB, up to ~100 MB) and small process files (§7) | `n3memory.db` grows with history       |
| External dependency    | User-run Redis Stack container            | None (self-contained)                  |
| `time_decay` relevance | Meaningful (3-day half-life; fresh=1.0, 7d≈0.20) | Meaningful (90-day half-life) |
| Re-indexing / repair   | `FT.CREATE` is idempotent (an index of the old form is rebuilt); no migration markers | Schema + model migration markers       |
| Intended use           | Short-term projects, working memory, marketplace | Ongoing projects                 |

**Volatility contract:**
- Every write to Redis sets a TTL equal to `ttl_seconds` (default 604 800 = 7 d).
- Both the primary record (`mem:<uuid>`) and its exact-duplicate guard key (`mem:sha:<sha1>`) share the same TTL and expire together, 7 days after the save. A search never changes a TTL (§3.3).
- No write ever creates a key without a TTL. A write to a record that already exists (a re-embedded vector, a guard reset) happens only while the record still exists, checked and written in one atomic step (§3.3).
- Expiration is delegated to Redis; no background cleanup job runs.
- Restarting the Redis container with its volume removed wipes all memory immediately.
- The contract covers Redis. The hook's `audit.log` (§7, §12) is a separate append-only file of the raw hook input with no TTL; it is the last-resort copy for a message that could not reach Redis, not a memory: nothing reads it back into search. **`audit.log` is kept as in Free** (rotated at 50 MB, at most about 100 MB), although it outlives the 7-day window.

**No cross-session guarantee beyond 7 d.** Unlike the Pro build, the Lite spec deliberately forbids any "persistence hack" — do not add RDB snapshots, AOF rewrite, or external dumps to circumvent the TTL. If durability is needed, use the Pro build.

---

## What changed in v2.0.0

v2.0.0 is a MAJOR version (Semantic Versioning): the way Lite connects to Claude Code changed. Up to v1.12.2 (whose specification was titled v1.9.1) Lite was an MCP server only; the model decided what to save. From v2.0.0 Lite is "N3MC-Free + MCP, with Redis as the database".

**Shape**

```
Claude Code ──hooks / CLI (HTTP)─────────────────────────┐
                                                         ├─▶ resident server (127.0.0.1:18524, model loaded once) ─▶ Redis Stack
Claude desktop app ─(MCP, stdio)─▶ n3mc-workingmemory ───┘
                                   (thin client, no model)
```

**Which application uses what**

| Application | Connects through | Registered by |
|---|---|---|
| Claude Code | **the hooks** (`UserPromptSubmit`, `Stop`) and the CLI `n3mc-lite` (§12, §13), **or MCP** (the thin client, §4.6), as the user chooses; both together also work | hooks: `n3mc-lite --init`; MCP: the plugin `n3mc-workingmemory` (it registers the MCP entry, as in v1.12.2) or `claude mcp add`. Method A registers both |
| Claude desktop app and other applications without hooks | **MCP only** (the thin client `n3mc-workingmemory`, §4.6) | the Claude desktop app: the AI writes its configuration file in the Method A setup; other applications: the user (§8) |

- **Claude Code connects through the hooks, through MCP, or both.** The hooks save every message and reply and put the matching memories into every turn; with MCP the model searches and saves through the tools, as in v1.12.2 (§11). The plugin `n3mc-workingmemory` registers the MCP entry, as in v1.12.2 (it registers no hooks); `n3mc-lite --init` registers the hooks and never touches an MCP registration. With both, the instructions (rules 1 and 2 of §5 (1)) tell the model not to save every turn while the hooks' block is present.
- Both paths reach **the same resident server and the same Redis**: what is said in Claude Code is found from the desktop app, and what the desktop app saves is found in Claude Code.

**What existing users see after the update**

| Before (v1.12.2) | After (v2.0.0) |
|---|---|
| Claude Code showed the seven `mcp__…n3mc-workingmemory__*` tools | **Unchanged.** The plugin registers the MCP entry as in v1.12.2, and the seven tools are shown. For the hooks, run `n3mc-lite --init` |
| Only what the model chose to pass to `save_memory` was saved | **Every non-empty message and reply is saved by the hooks** (fenced code blocks as `[code omitted]`), as `[user]` / `[claude]` records (§3.16) |
| The model called `search_memory` at the start of a turn | The `UserPromptSubmit` hook searches with every message and puts the result into Claude's context under `# Recalled Memory Context` (§12) |
| Search, list, recall and delete were MCP tools | In Claude Code the CLI gives the same: `n3mc-lite --search`, `--list`, `--recall-thread`, `--delete`, `--delete-session`, `--buffer`, `--repair` (§13). The text they print is the tool's text |
| Each application started its own MCP server and loaded the model (~1.1 GB) | One resident server loads the model once (§3.15); the MCP entry is a thin client that never loads it (§4.6) |
| No process ran between sessions | The resident server keeps running in the background after it was started |
| pip users: register the MCP server | That registration keeps working (the MCP entry is now the thin client, §4.6). For the hooks too, run `n3mc-lite --init` once (§12). Neither `--init` nor Method A removes an MCP registration (§8) |
| An old plugin or `.mcp.json` started `uvx --from n3memorycore-mcp-lite n3mc-workingmemory` (no version) | It keeps working: once `uvx` fetches 2.0.x, that registration starts the thin client, and the model searches and saves through the tools as in v1.12.2, now through the resident server (§4.6). An updated plugin pins the `uvx` version to the package version (§2) |
| `N3MC_SESSION_ID` grouped every save of a Claude Code session into one project | Hook records carry Claude Code's own `session_id` (§3.16); `N3MC_SESSION_ID` still applies to MCP saves and searches (§4.6). Use `delete_memories_by_session` / `--delete-session` with the session id shown in a record (`--list`) |
| `N3MC_REDIS_URL` in an MCP client's `env` chose the Redis | The resident server uses the environment of the process that started it (§3.15). Put `redis_url` into `config.json` so every process uses the same one; a client whose own setting differs from the running server's gets the notice `redis_url_mismatch` |
| `skip_code_blocks: true` rejected a `save_memory` with a fence | The same setting also skips every hook message or reply that contains a fence (§3.16); the default `false` stores it with `[code omitted]` |
| The first `uvx` fetch and the model download happened when the MCP server started | They happen in the background after the first hook call: the hooks do not wait for the server (§12.3), so the first messages are saved without vectors and searched with keywords only until the model is ready |
| `save_memory` without `agent_name` stored an empty name | MCP: `N3MC_AGENT_NAME`, else the client's `clientInfo.name`, else empty (§4.6); hooks: `claude-code` |
| A search reset the TTL of its top hits (`ttl_refresh_on_search`, default `true`) | **A search never changes a TTL**: every record is deleted 7 days after the save that wrote it (§3.3). `ttl_refresh_on_search` is not a setting any more; a value left in `config.json` is ignored (§6). A search writes nothing to a record: `access_count` is no longer counted and there is no frequency boost (§3.6) |
| Full-text search used the field `content` of the index `n3mc_idx` | It uses `content_fts`, the body without the role prefix and `[code omitted]` (§3.7). An index of the old form is dropped and created again once at start; the records themselves stay. Records saved before that have no `content_fts`, so until they expire BM25 finds them through `content_ngram` only (§3.7) |
| The MCP SDK checked tool arguments against the schema and answered `Input validation error: …` (for example `limit` over 100, a string `importance`, a number as `turn_id`) | Lite checks the arguments itself and answers with its own texts (§4.3, §4.6 item 5): for example a `limit` over 100 is accepted (at least 1 is used), and a `turn_id` that is not a string gets `{"status": "error", "saved": false, "reason": "turn_id must be a string (got int)"}` |
| — | `--stop` writes `.claude/rules/n3mc-lite-behavior.md` in the root folder of each project where Claude Code ends a turn (§12.4, §12.9) |
| `examples/claude_code_mcp.json` showed the MCP registration for Claude Code | Removed: to use MCP in Claude Code, install the plugin or run `claude mcp add` (§8) |
| The Redis hint and the README said `docker run … -p 6379:6379 …` (all interfaces) | **(display change)** They say `-p 127.0.0.1:6379:6379`, so the memory is not reachable from the network. A container you already created keeps its own setting; to change it, recreate it (`docker rm -f redis-stack`, then the new `docker run`) — its memories are lost then, as on any restart (§3.4) |
| Rule 0 and the search reminder named `n3mc-longtermmemory` as the persistent memory | **(display change)** They name `n3mc-pro`, `n3mc-pg` and `n3mc-longtermmemory` (the MCP registrations of N3MC MCP Pro, its PostgreSQL edition and the earlier MCP Pro) (§5 (1), (2)) |
| Method A edited `claude_desktop_config.json` | The AI backs the file up and replaces only the `n3mc-workingmemory` entry (§8 "Automatic registration") |

**What did not change**: the PyPI name `n3memorycore-mcp-lite`, the Python package `n3mc_mcp`, the MCP command and server name `n3mc-workingmemory` (aliases `n3mc-mcp-lite` and `n3memorycore-mcp-lite`), the seven tools with the same names, arguments and output texts (except that the `search_memory` text is now kept within `context_max_chars`, §3.17), the Redis layout and settings (`redis_url`, `N3MC_REDIS_URL`), the 7-day TTL counted from the save, the data folder `~/.n3mc-workingmemory` (`N3MC_DATA_DIR`), the plugin name `n3mc-workingmemory`, and the search and save rules of §3 apart from the changes in the table above. Records saved by v1.12.2 stay readable (the same keys and fields; the index is created again once, see the table).

---

## Setup

### Prerequisites

| Item                          | Requirement                                                              |
| :---------------------------- | :----------------------------------------------------------------------- |
| Python                        | 3.10 or higher                                                           |
| Client                        | Claude Code (hooks), and/or the Claude desktop app or any other MCP client (MCP) |
| Redis Stack                   | Running on `localhost:6379` (or any URL set via `N3MC_REDIS_URL`)        |
| pip packages (auto-installed) | `mcp` (**`>=1.0.0,<2.0.0`**) `redis` (`<8.0.0`) `sentence-transformers` `uuid-utils` `platformdirs` `numpy`, and `fastapi` `uvicorn` `pydantic` `psutil` (the resident server and its process checks, §3.15) |
| OS                            | Windows 11 or Linux. macOS is not a target                               |

### Quick Start

> **The primary way to use the N3MC series is to have an AI generate the implementation FROM the spec (this document).** The spec is written in detail specifically to make AI regeneration easy ("described with the same structure as the Pro build to ease AI regeneration"). Hand it to Claude (or another AI) to implement, customize, or regenerate the server. **Installing the published package via pip / marketplace is a secondary, "bonus" convenience** for trying it quickly.

Either way, start **Redis Stack** first:

```bash
# First time only (creates the container):
docker run -d --name redis-stack -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest

# Every subsequent session (container already exists):
docker start redis-stack
```
Re-running the `docker run` command after the container exists fails with `Conflict. The container name "/redis-stack" is already in use`. Use `docker start redis-stack` thereafter.

Use this `docker run` line as written. Do not use `docker run -d --name redis-stack -p 6379:6379 -p 8001:8001 redis/redis-stack:latest` from the Redis documentation: a `-p` without an address makes Docker publish the port on every network interface (`0.0.0.0`), and Lite's Redis has no password, so anyone on the same network can read, change and delete the memories (8001 is the RedisInsight web UI of the `redis/redis-stack` image, published the same way).

> **Persistence is turned off by the server, not via docker args.**
> On every connect the MCP server issues `CONFIG SET appendonly no` and
> `CONFIG SET save ""` (§3.4 `enforce_ephemeral()`), so any manual
> re-enable between sessions is reverted on the next Lite run —
> **but only when that Redis holds nothing but N3MC keys**.
> A Redis that also stores other data keeps its persistence settings,
> and the server shows a `shared_redis` notice recommending a dedicated
> container (§3.4). Do not put `--appendonly no --save ""` on the
> `docker run` line: the empty-string argument for `--save` is mangled
> by Windows PowerShell and cmd.exe quoting and can leave the container
> with a broken entrypoint, so server-side enforcement is the sole
> source of truth.
> Rationale for the ban itself: ephemerality is the product boundary
> that separates the free Lite build from the paid persistent
> N3MemoryCore — Lite is "a rolling 7-day scratchpad that truly
> forgets on restart", not "a durable store with a TTL". If the user
> wants continuous memory, they upgrade. On a dedicated container,
> `enforce_ephemeral()` makes it *mechanically impossible* to turn Lite
> into a persistent store by accident, regardless of the user's shell or
> docker flags.

#### Method A: Generate from the spec (primary, recommended)

> **Generate from this spec only (spec first)**: When generating anew from this specification, on Windows and Ubuntu alike, build the code and tests from the attached specification (the copy placed in the folder) and nothing else. Do not download, open, consult or copy any existing implementation of this product or its variants — including GitHub repositories, tags and releases, published packages, and copies in other local folders — not even to compare with or verify the spec. If the spec is missing something or contradicts itself, tell the user instead of filling the gap from an existing implementation. Downloading the dependencies and the embedding model is not covered by this restriction. "Method B" below is a separate way to install that does not generate from this spec; use it only when the user chooses it.
>
> **When the spec version goes up, use your existing code**: When updating code you have already generated to a newer version of this specification, start from the existing code in your working folder and modify it to match the new specification. The "this spec only" rule above applies to new generation. The new specification defines the behaviour; where the existing code differs from it, follow the specification.

1. **Start Redis Stack** (above).
2. **Hand the spec to an AI and ask it to implement**:
   1. **Make a folder**: in File Explorer, create one empty folder (for example `C:\Users\<you>\n3mcmcp-lite`). The code is generated in this folder and stays in use after setup; do not delete or move it later.
   2. **Put the specification in it**: copy the downloaded specification `N3MemoryCore_v2.3.4_MCP_Spec_EN.md` into that folder (put nothing else in it).
   3. **Open Claude Code in that folder**: in the Claude desktop app, open the **Code** tab at the top of the sidebar and start a new session with **+ New**. In the row under the prompt box, choose **Local** as the environment, then click the folder control beside it, choose **Open folder…** and pick the folder from step 1. (In a terminal, change to that folder and run `claude`.)
   4. **Ask**: So that Claude Code does not stop partway, send this text in the prompt box as it is.

      ```text
      Implement n3mcmcp-lite according to the specification `N3MemoryCore_v2.3.4_MCP_Spec_EN.md`. The installation folder is this folder. Carry out the prerequisite checks (folder, Python and Redis), the code generation, the installation from this folder, the registration of the hooks in Claude Code and, if the Claude desktop app is installed, of the entry in its settings file, the automated tests of §9 and the autonomous evaluation of §10, without stopping partway and without asking me to confirm. When you ask me to allow an action, continue from where you were after I allow it. But when the specification says to stop, for example because Redis Stack is not running, show me the steps and stop. When everything is done, show the results in the Evidence Report, and at the very end of your final answer tell me how to restart Claude Code. After I restart it and send "I restarted" in this session, check that memory works, run yourself the checks that can only be done after the restart, and tell me the results and what to do next.
      ```

   The AI first checks the folder, Python and Redis ([§1](#1-vision), "Setup checks") and stops with instructions if something is missing. The AI generates the package layout, RediSearch index, the resident server, the hooks, the CLI and the MCP thin client. The staged **implement → debug → self-evaluate → quality-review** four-phase workflow is in [Appendix B](#appendix-b-recommended-ai-assisted-workflow).
3. **Install and register (done by the AI)**: the AI runs `pip install -e .` in the project root, registers the **hooks** in Claude Code with `n3mc-lite --init`, writes the MCP entry (with absolute paths) into the Claude desktop app's configuration file if the app is installed (after a backup, replacing only that entry), and checks that everything starts ([§8 "Automatic registration after code generation"](#automatic-registration-after-code-generation-method-a--required)). Claude Code connects through the hooks and the Claude desktop app through MCP; setup does not register MCP in Claude Code. You do not edit any Claude Code config file.
4. **Restart the client.** The first memory search after the restart may take 30–60 seconds as the ~1.1 GB embedding model is downloaded and loaded by the resident server.

#### Method B: Install the package (bonus)

If you just want to run it quickly from the published package:

1. **Start Redis Stack** (above).
2. **Install the package** (choose one):
   - **pip** (global or venv):
     ```bash
     pip install n3memorycore-mcp-lite
     ```
   - **uvx** (zero-install, isolated env — requires [`uv`](https://docs.astral.sh/uv/)), for the Claude desktop app:
     ```bash
     uvx --from n3memorycore-mcp-lite==2.3.4 n3mc-workingmemory
     ```
   - **Claude Code plugin marketplace** (no pip/uvx command required — the plugin runs the MCP entry through `uvx` for you, but `uv` must still be on PATH):
     ```
     /plugin marketplace add NeuralNexusNote/n3mcmcp-lite
     /plugin install n3mc-workingmemory@neuralnexusnote
     ```
3. **Connect the applications**:
   - **Claude Code**: plugin users do nothing — the plugin registers the MCP entry, as in v1.12.2. For the hooks, which save every message and reply, install with pip and run `n3mc-lite --init` once (§12). Use MCP, the hooks, or both.
   - **Claude desktop app** (and other MCP clients): register the MCP entry in the application's config (see [§8](#8-client-configuration)).
4. **Restart the client.** The first memory search may take 30–60 seconds as the ~1.1 GB embedding model is downloaded and loaded by the resident server.

### Data Backup

Not applicable. See the [Lite: Volatile Memory](#lite-volatile-memory) section — the build is explicitly ephemeral. `config.json` (containing `owner_id` / `local_id` UUIDs) is the only file that matters for identity and can be copied if the user wants to keep the same owner identity across re-installs. The data folder also holds `audit.log` (the raw hook input, §12) and process files (§7); they are not memories and need no backup.

---

## 1. Vision

> **Generate in the main session; do not delegate to subagents.** The AI that implements this specification writes the code, the tests and every change to them itself, in the session the user is watching. Do not hand the implementation, a regeneration, the fixes or the tests to subagents (background agents, the Task / Agent tools): a subagent sees only the brief it is given, not this whole specification and the user's intent, it cannot ask the user, and its report sounds equally sure whether it is right or wrong. Use subagents only for read-only work (searching, comparing, reviewing), and check their findings in the main session before anything is changed.

Provide a no-commitment memory endpoint for MCP clients: hybrid search (vector + RediSearch BM25), mathematically sound ranking, 7-day automatic garbage collection. For applications without hooks, the MCP server delivers behavioral instructions so the connected LLM auto-searches at the start of each turn and auto-saves after each meaningful exchange; in Claude Code, hooks do both (below).

The Lite exists to demonstrate the N3MemoryCore MCP surface on the Claude Marketplace with zero risk to the user's disk; the **Pro build** keeps the memory permanently in SQLite + sqlite-vec (N3MC Pro, with an MCP entry in N3MC MCP Pro, whose tool set differs: §14).

**Hooks for Claude Code.** Behavioral instructions cannot make the model save (§11). For Claude Code, which has hooks, Lite uses Free's hooks: the `UserPromptSubmit` hook saves the user's message and searches with it, the `Stop` hook saves the reply, so every exchange is saved and every message gets the matching memories without any tool call. The MCP instructions stay for applications without hooks. The search and save rules are Lite's own (§3) in both paths; only the way they are called differs.

> **⚠️ Setup checks (Method A — do these first, in this order, before writing any file)**: checks 1–3 stop the setup when they fail; check 4 fixes the problem itself. These checks exist because a setup can start in a folder that already holds a copy of an earlier setup from another PC, with Docker stopped, only a Python newer than tested (for example 3.15) installed and `.mcp.json` pointing at the other PC's Python; the implementing session then can neither build nor start the server. Stop at the first of checks 1–3 that fails and show the user what to do.

> **1. Install folder check**: Method A writes the code into the folder the AI is open in (the current working directory): `pyproject.toml`, `README.md`, `tests/`, `n3mc_mcp/` and the other files of §2. That folder stays in use after setup: with `pip install -e .` the hooks, the resident server and the MCP entry run the code from it, so deleting or moving it later stops the memory.
> 1. Show the user the absolute path of the current working directory and this message: "N3MC Lite will be installed in this folder: <absolute path>. The code will stay here; deleting or moving this folder later stops the memory hooks and the memory server. Continue? (yes/no)". **Wait for the user's answer.** Continue only on a clear yes.
> 2. Before asking, look at the folder. If it contains anything other than this specification file (`N3MemoryCore_v2.3.4_MCP_Spec_EN.md` / `_JP.md`), `.claude/`, `.git/` and the files of an earlier setup of this product (`n3mc_mcp/`, `tests/`, `.mcp.json`, `pyproject.toml` whose `name` is `n3memorycore-mcp-lite`), **do not ask: abort** and display: "This folder already contains other files (for example a project of yours). Setting up here could overwrite them. Create an empty folder such as `~/n3mcmcp-lite`, open the AI there, and run this setup again." Never overwrite or mix into an existing project.
> 3. If the folder holds an earlier setup, say so in the message (with the version in its `pyproject.toml`) and ask whether to regenerate the code from this specification or keep it. An earlier setup may have been copied from another PC: any absolute path in `.mcp.json` or `.claude/settings*.json` that does not exist on this PC must be replaced with this PC's path when the server is registered (§8); never keep a path that does not exist.
> 4. Do not install into the home folder itself (`~`) or a system folder.

> **2. Python check**: run `python --version` or `python3 --version` to verify Python 3.10+ is available. Python **3.12** is the tested version (see the header). If not found, display: "Python 3.10 or higher is required. Install Python 3.12 from https://www.python.org/" and **abort setup**.
>
> **Windows note**: On Windows, `python` / `python3` may exist only as Microsoft Store shortcuts (App Execution Aliases under `%LOCALAPPDATA%\Microsoft\WindowsApps`). They open the Store or print a "Python was not found" message instead of a version. Treat this as "Python not found". Also try `py -0p` (the python.org launcher lists every installed version) before concluding. When aborting on Windows, add these steps to the message:
> 1. Install Python 3.12 from https://www.python.org/ and check "Add python.exe to PATH" in the installer, or run `winget install Python.Python.3.12`.
> 2. If `python` still opens the Microsoft Store, turn off the `python.exe` and `python3.exe` entries in Settings → Apps → Advanced app settings → App execution aliases.
> 3. **Restart required.** The AI client (Claude Code, Claude Desktop) keeps the `PATH` it started with, so it cannot see a Python installed afterwards. Close every open AI client (the Claude desktop app, terminals running Claude Code, Claude Code in VS Code and other editors).
> 4. Closing the window is not enough: the app can keep running in the background. Open the "^" at the right end of the taskbar (near the clock); if a Claude icon is there, right-click it and quit.
> 5. Sign out of Windows once and sign in again: Start menu → your account icon (bottom left) → **Sign out**. Restarting the PC also works.
> 6. After signing in, open a new terminal and confirm that `python --version` prints 3.10 or later.
> 7. Start the AI client, open the same folder, and ask it to run this setup again.
>
> Write this message for a beginner: one action per step, plain words, and say clearly that the sign-out (or restart) is required.
>
> **Newer Python than tested**: when only a Python newer than 3.12 is installed, some dependencies may not yet publish ready-built packages for it, and `pip install -e .` then tries to compile them from source and fails (for example with a message asking for Microsoft C++ Build Tools). If that happens, do not install build tools: tell the user to install Python 3.12 as above, then create the environment with that version (`py -3.12 -m venv .venv` on Windows) and install into it.
>
> Do not install Python yourself; installing Python is left to the user.

> **3. Redis check**: run `docker ps`. If Docker cannot be reached (Docker Desktop is not running), ask the user to start Docker Desktop and wait until it is running. Then check `docker ps -a --filter name=redis-stack`: if the container does not exist **on this PC**, create it with the `docker run` line in [Quick Start](#quick-start) (a container made on another PC does not exist here); if it exists but is stopped, run `docker start redis-stack`. **Then check where it listens**: `docker port redis-stack` must print exactly one line, `6379/tcp -> 127.0.0.1:6379`. A line with `0.0.0.0` or `[::]`, or a line for another port (for example `8001/tcp`), means the container is reachable from the same network without a password: tell the user so, and recreate it only with their consent (`docker rm -f redis-stack`, then the `docker run` line in Quick Start; the memories in that container are lost, as on any restart, §3.4). Do not go on with such a container until the user answers. Create the container only with the `docker run` line in Quick Start (not the `redis/redis-stack` image, not `-p 6379:6379`, not `-p 8001:8001`). Continue only when `redis-stack` is running on 127.0.0.1 only. If the user set `N3MC_REDIS_URL` to another Redis, check that it answers instead and skip Docker.
>
> **4. Windows: Visual C++ runtime (install automatically, do not ask)**: `sentence-transformers` uses PyTorch, which on Windows needs the Microsoft Visual C++ Redistributable (x64). Without it, importing `torch` fails (for example `OSError: [WinError 126]` or `[WinError 1114]` naming `c10.dll`). Before `pip install -e .`, check `reg query "HKLM\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" /v Installed`. If the key is missing or not `0x1`, install it without asking: `winget install --id Microsoft.VCRedist.2015+.x64 --silent --accept-package-agreements --accept-source-agreements`. Windows shows its administrator prompt (UAC); tell the user in one line to approve it. Do the same if `import torch` later fails with one of the errors above. If `winget` is not available, show the user the official installer https://aka.ms/vs/17/release/vc_redist.x64.exe and wait. This is a runtime, not a compiler: it does not replace Python 3.12 when a dependency fails to build (check 2).
>
> Git is not required. If the code was received as a copy instead of a `git clone`, continue without git.

> **⚠️ First-run download**: `sentence-transformers` downloads the `multilingual-e5-base` model (~1.1 GB) on first tool use. The server will appear unresponsive during this time — this is expected. Subsequent starts complete in seconds once cached.

> **Important: Character Limits (Design Constraints)**
> - Hook saves (Claude Code): every non-empty message and reply is saved whole, with no length or skip-pattern filter; long ones take the parent-document path below (§3.16).
> - Auto-save per entry (MCP `save_memory`): **50–200 characters recommended** (one fact per entry).
> - Search query: **2,000 characters** (configurable via `search_query_max_chars`).
> - Vector search: Only the first **~2,000 characters** of any record are semantically searchable (embedding model limit: 512 tokens). Beyond this, content is stored and BM25-searchable but invisible to vector similarity.
> - **Large text handling (two modes)**:
>   - **Fact extraction (preferred for fact-based memory)**: read and understand the content, extract each key fact as a separate short sentence (~50–200 chars), and call `save_memory` once per fact. Maximises search precision, access-frequency boost, and per-fact importance tuning.
>   - **Verbatim recall (whole-document save)**: when the user wants the exact original text back later ("save this setting doc, I want to see the same thing again"), pass the long body in a single `save_memory` call. The server auto-splits content longer than `chunk_threshold` (default 400 chars) into overlapping chunks while also persisting the original full text as a parent document (`doc:<uuid>`). A later `search_memory` that hits any chunk reconstructs the full verbatim content of the parent (see [§3.11](#311-verbatim-recall-parent-document--chunks-pattern)).

---

## 2. Package Structure

```
n3memorycore-mcp-lite/
├── pyproject.toml                  # Package metadata and the five console scripts (below)
├── README.md / README_JP.md        # User guide (generated from this spec)
├── LICENSE / NOTICE / CHANGELOG.md / PHILOSOPHY.md
├── N3MemoryCore_v2.3.4_MCP_Spec_EN.md / _JP.md   # this specification
├── n3mc_mcp/                       # Python package
│   ├── __init__.py                 # Version marker (__version__ = "2.3.4")
│   ├── __main__.py                 # Entry point: python -m n3mc_mcp (= the MCP thin client, run())
│   ├── server.py                   # MCP thin client: stdio, tools/list, forwards tools/call to the resident server (§4.6); run()
│   ├── tooldefs.py                 # The seven Tool definitions of §5 (3), shared by the thin client and the resident server
│   ├── tools.py                    # The tool handlers, nudges, _render_search, notices (§4.3, §5 (2)–(4)); run inside the resident server
│   ├── instructions.py             # Behavioral instructions delivered at initialize (§5 (1))
│   ├── app.py                      # Resident FastAPI server: /health /shutdown /buffer /search /repair /tools/{name} (§4.5)
│   ├── cli.py                      # CLI `n3mc-lite`: --init --stop --hook-submit --save-claude-turn --run-server --search --buffer --list --recall-thread --delete --delete-session --repair; ensure_server, _start_server, _notify (§3.15, §12, §13)
│   ├── lite_hook.py                # UserPromptSubmit hook entry: audit.log → `cli --hook-submit`
│   ├── lite_stop_hook.py           # Stop hook entry: audit.log → `cli --save-claude-turn` → `cli --stop`
│   ├── context.py                  # `# Recalled Memory Context` block, context_size, size limit (§3.17)
│   ├── database.py                 # Redis layer: index, CRUD, TTL, dedup (+ role prefixes §3.16, direct save without vectors)
│   ├── processor.py                # Embedding, ranking, CJK tokenization, lexical reranker
│   ├── config.py                   # config.json load/save + UUID generation
│   └── paths.py                    # data folder (~/.n3mc-workingmemory/) and its files (§7) + legacy platformdirs path for migration
├── plugins/n3mc-workingmemory/     # Claude Code plugin: the MCP entry, as in v1.12.2 (§8)
│   ├── .claude-plugin/plugin.json  # "mcpServers": n3mc-workingmemory through uvx
│   └── hooks/
│       ├── hooks.json              # SessionStart only
│       └── install_permissions.py  # SessionStart: permission rules for the MCP tools (§8)
├── .claude-plugin/marketplace.json # Marketplace entry; metadata.version = package version
├── tests/                          # pytest suite (§9)
│   ├── conftest.py
│   ├── test_database.py  test_processor.py  test_server.py  test_regressions.py
│   └── test_hooks.py  test_api.py  test_cli.py  test_mcp_client.py  test_context_limit.py  test_coexistence.py  test_safe_path.py  test_shaping.py  test_grounding.py
└── examples/
    └── claude_desktop_config.json  # the desktop registration of §8 (no claude_code_mcp.json: Claude Code uses hooks)
```

`config.json` lives in **`~/.n3mc-workingmemory/`** (see [§7](#7-data-location)). No database file exists on disk — memory state lives entirely in Redis.

**Console scripts**

| Script | Maps to | Purpose |
|---|---|---|
| `n3mc-workingmemory` | `n3mc_mcp.__main__:run` | MCP thin client (the command the Claude desktop app starts) |
| `n3mc-mcp-lite` | `n3mc_mcp.__main__:run` | Deprecated alias of `n3mc-workingmemory` (pre-1.5 configs) |
| `n3memorycore-mcp-lite` | `n3mc_mcp.__main__:run` | Same name as the PyPI package, so that `uvx n3memorycore-mcp-lite` (how the MCP registry entry `server.json` and other package-name launchers start a server) finds an executable |
| `n3mc-lite` | `n3mc_mcp.cli:main` | CLI for Claude Code and humans (§13) |
| `n3mc-lite-hook` | `n3mc_mcp.lite_hook:main` | UserPromptSubmit hook (§12) |
| `n3mc-lite-stop-hook` | `n3mc_mcp.lite_stop_hook:main` | Stop hook (§12) |

The resident server is started as `python -m n3mc_mcp.cli --run-server` (§3.15); `python -m n3mc_mcp.cli` is also the command form the rules file gives Claude (§12).

**`pyproject.toml`**: in the published repository, keep the current file (hatchling build backend, metadata, keywords, classifiers, `[tool.hatch…]` sections) and change only the items below. **When Method A generates into an empty folder**, write this file and then apply the same items: `[build-system]` `requires = ["hatchling>=1.21.0"]`, `build-backend = "hatchling.build"`; `[project]` `name = "n3memorycore-mcp-lite"`, `description = "N3MemoryCore MCP Lite - ephemeral 7-day hybrid-search memory over Redis Stack"`, `readme = { file = "README.md", content-type = "text/markdown" }`, `license = { file = "LICENSE" }`, `requires-python = ">=3.10"`, `authors = [{ name = "NeuralNexusNote" }]`, the dependencies below; `[tool.hatch.build.targets.wheel]` `packages = ["n3mc_mcp"]`. Without the files that `readme` and `license` point to, hatchling cannot build the metadata and `pip install -e .` fails, so Method A also writes `README.md` (a short user guide written from this spec) and `LICENSE` (the full text of the Apache License 2.0). Keywords, classifiers and URLs are optional for a local installation. The plugin files (`plugins/…/plugin.json`, `.claude-plugin/marketplace.json`) belong to the published repository only; Method A does not create them.

- `version = "2.3.4"`.
- `dependencies`: the current six (`mcp>=1.0.0,<2.0.0`, `redis>=5.0.0,<8.0.0`, `sentence-transformers>=2.7.0`, `uuid-utils>=0.6.0`, `platformdirs>=4.0.0`, `numpy>=1.26.0`) plus `fastapi>=0.110`, `uvicorn>=0.27`, `pydantic>=2.0`, `psutil>=5.9` (Free's lower bounds).
- `[project.optional-dependencies] dev`: add `httpx>=0.27` (FastAPI `TestClient`).
- `[project.scripts]`: the five scripts of the table above.
- The classifier `Operating System :: OS Independent` becomes `Operating System :: Microsoft :: Windows` and `Operating System :: POSIX :: Linux` (macOS is not a target).

`.claude-plugin/marketplace.json` `metadata.version` and `plugins/n3mc-workingmemory/.claude-plugin/plugin.json` `version` are the package version (`2.3.4`). **The `uvx` commands are pinned to the same version**: every `uvx --from n3memorycore-mcp-lite==<version>` in this document (the plugin's MCP entry, the rules file's `{cli}`, the desktop registration) names the package version; a release changes all of them together with the two `version` fields. Without the pin, the plugin and a pip installation could run different versions, whose servers have different `code_version`s and replace each other (§4.6).

**Files kept as they are (not generated from this specification)**: `SECURITY.md`, `CONTRIBUTING.md`, `.github/` (issue and PR templates, `workflows/test.yml`, `workflows/pypi-publish.yml`, `workflows/mcp-registry-publish.yml`), `server.json` (MCP registry entry), `.gitignore`, the evaluation scripts `tests/eval_*.py`, and `tests/test_cross_session.py`. Regenerating the code must not delete or rewrite them. When the CI matrix in `.github/workflows/test.yml` is edited by hand, it lists Windows and Linux only.

---

## 3. Technical Specifications (No Modifications Allowed)

> **⚠️ AI must not auto-modify**: AI must not autonomously change any of the following specifications for speed improvement or optimization. Changes to the embedding model, vector dimensions, or TTL are only permitted by a human manually editing `config.json`.

> ### 📌 Known implementation pitfalls (required reading)
>
> When re-implementing from this spec, the following are the classic traps that "look like they work but break a core feature." See the "⚠️ Implementation note" in each section for details.
>
> | # | Trap | Symptom | Fix | Detail |
> |---|------|---------|-----|--------|
> | 1 | redis-py 8.0 defaults to **RESP3** | `FT.SEARCH` always returns 0 results | Handle the RESP3 dict response (current impl) + pin `redis<8.0.0`, or `from_url(..., protocol=2)` | [§3.3](#33-redis-connection--ttl) |
> | 2 | BM25 score not fetched | Keyword search disabled (degrades to vector-only) | `.with_scores().scorer("BM25")` | [§3.6](#36-ranking-formula) |
> | 3 | NFKC normalization not applied | Full-/half-width dupes & search drift | NFKC on embedding, dedup hash and the BM25 text (not on stored `content`) | [§3.7](#37-text-tokenization--punctuation-handling) |
> | 4 | Model load **blocks** startup | MCP connection timeout (~40s) | Import the library before stdio; construct the model in the background after stdio + lock (importing in the background deadlocks on Windows) | [§3.9](#39-startup-sequence--self-recovery) |
> | 5 | `doc.id` is the **full key** (`mem:<uuid>`) | `mem:mem:...` ghost keys (TTL-less orphans) / `[doc×0]` / delete fails | Normalize to bare UUID with `_doc_bare_id()` | [§3.12](#312-uuid-tag-query-constraint--python-side-owner-filtering) |
> | 6 | `SCAN mem:*` also matches `mem:sha:*` | `HGET` fails with `WRONGTYPE` | Exclude by prefix or catch the exception | [§3.12](#312-uuid-tag-query-constraint--python-side-owner-filtering) |
> | 7 | `serverInfo.version` / `instructions` unset | Empty version / instructions not advertised | `Server(name, version=, instructions=)` | [§4.2](#42-initialize-response) |
> | 8 | No `turn_id` in `search_memory` output | `recall_thread` can't be called (workflow breaks) | Add `turn_id` to RETURN and to the markdown | [§4.3.1](#431-retrieval-extension-tools) |
> | 9 | Running pytest during the Evidence Report | `FLUSHDB` wipes live data | Stop pytest during §10 / use a separate Redis | [§9](#9-testing-pytest) |
> | 10 | Measuring "0.5s steady state" over the MCP round-trip | Looks like 5–10s, false negative | 0.5s is a pure server-side target | [§10](#10-self-evaluation-evidence-report) |
> | 11 | Tests pointed at the live Redis | `FLUSHDB` wipes the user's working memory | Tests run only against `N3MC_REDIS_TEST_URL`; there is no default | [§9](#9-testing-pytest) |
> | 12 | Control characters / CJK punctuation left in the BM25 query | `Syntax error` (BM25 silently skipped) / 0 BM25 hits for `「記憶装置」は？` | Control chars → space; strip CJK and full-width punctuation too | [§3.7](#37-text-tokenization--punctuation-handling) |
> | 13 | Redis checked only at startup / connection errors swallowed | After `docker start redis-stack` the server still says Redis is down; a Redis that stops later yields `_No memories found._` | `ensure_connected()` (PING / reconnect) before every tool; re-raise `ConnectionError` / `TimeoutError` | [§3.9](#39-startup-sequence--self-recovery) |
> | 14 | Config in `%LOCALAPPDATA%` | The Store (MSIX) Claude desktop app redirects its MCP servers' `%LOCALAPPDATA%` → two `config.json`, two `owner_id`s; memories saved from the desktop app are invisible to terminal `claude` and vice versa | Keep the config in `~/.n3mc-workingmemory/` (not redirected); migrate once | [§7](#7-data-location) |
> | 15 | Plugin auto-approve rules use the plain server name / hook failure only exits non-zero | Plugin users are prompted on every memory call; with no Python the only sign is `SessionStart hook error … python: command not found` | Allow `mcp__plugin_n3mc-workingmemory_n3mc-workingmemory__*` (+ `mcp__n3mc-workingmemory__*`); Python-free fallback prints `systemMessage` JSON and exits 0 | [§8](#auto-approve-claude-code-only) |
> | 16 | `mcp` without an upper bound | A fresh install (`uvx`, `pip`, plugin) gets `mcp` 2.x and the server dies on import: `AttributeError: 'Server' object has no attribute 'list_tools'` — `/mcp` shows only `Connection closed` | Pin `mcp>=1.0.0,<2.0.0` in `pyproject.toml` until the server is ported to the 2.x API | [Setup](#prerequisites) |
> | 17 | Model download retried on every call / degraded search not reported | Offline first run: each `save_memory` ~24 s, each `search_memory` ~12 s; keyword-only results look normal | Retry at most once a minute; notice on every degraded `search_memory`, `detail` on `save_memory` | [§3.9](#39-startup-sequence--self-recovery) |
> | 18 | Only `strip()` decides "empty" | `\x00`, a lone `U+200B` or `U+FEFF` is saved as a memory that shows as nothing | Reject content with no visible character (`has_visible_text`); store everything else verbatim | [§3.13](#313-encoding-safety) |
> | 19 | `min_score` / relative cut judged on the final score | Records older than ~2 days and every record saved before the MCP server restarted (another `session_id`) fall under 0.6 × the top score and disappear | Judge both floors on `filter_score` (no `time_decay`, no `b_session`); order by the final score | [§3.14](#314-search-result-shaping) |
> | 20 | Only `socket_connect_timeout` set | A Redis that accepts the connection but never answers (`docker pause`, sleep/resume) blocks `PING` forever; the event loop and every later tool call hang | `socket_timeout=5`; a read timeout is a lost connection | [§3.9](#39-startup-sequence--self-recovery) |
> | 21 | `config.json` created by every starting process | Two servers starting together get different `owner_id`s; one of them saves records nobody sees after the next start | Exclusive create, re-read if it exists; temp file + `os.replace` for every write | [§6](#6-configuration) |
> | 22 | Parent document written before the chunks | A failure between the two writes leaves `doc:` + `docsha:` without chunks: unsearchable, and re-saving is rejected as `duplicate` for 7 days | Embed every chunk first, then take the guard (`SET NX`) and write parent and chunks in one Lua script (`SAVE_WITH_GUARD`, §3.8) | [§3.8](#38-duplicate-rejection-exact-only) |
> | 23 | No range check on numeric config | `chunk_overlap >= chunk_threshold` loops forever; `ttl_seconds: 604800.5` or `0` makes every save fail; `embedding_dim: 768.0` stops the server at start | Per-key type and range table; `chunk_text` always advances | [§6](#6-configuration) |
> | 24 | `FT.CREATE` failure re-raised at start | A plain Redis without RediSearch (or a connection lost during start) ends the process; the client only sees a dead server | Stay up without an index, retry per call, return a "Redis Stack required" error | [§3.9](#39-startup-sequence--self-recovery) |
> | 25 | Persistence turned off on any Redis | Someone else's Redis on `localhost:6379` silently loses its RDB/AOF and its data at the next restart | Only when the connected DB is empty or holds only N3MC keys **and no other DB of the server holds keys**; otherwise notice `shared_redis` | [§3.4](#34-ephemerality-no-modifications-or-optimizations-allowed) |
> | 26 | Tool calls wait for the model lock without limit | During the first-run download (minutes) every tool call blocks and may hit the client's tool timeout | Wait at most 20 s, then continue keyword-only with a notice | [§3.9](#39-startup-sequence--self-recovery) |
> | 27 | TTL refresh skips the dedup guards; BM25 terms ANDed; unreadable `since` ignored | Frequently used records can be saved twice after 7 days; sentence-like queries get no keyword hits; `since="yesterday"` searches everything | No TTL refresh at all: a search never resets a TTL (§3.3); join terms with OR; reject unreadable time bounds | [§3.3](#33-redis-connection--ttl), [§3.7](#37-text-tokenization--punctuation-handling), [§4.3.1](#431-retrieval-extension-tools) |
> | 28 | "Does the key exist?" and the write sent as separate commands | A record deleted (`delete_memory` from another process) or expired between the check and the write comes back as a hash holding only `embedding`, **with no TTL** — it never expires and nothing deletes it; a guard reset after the record was deleted blocks saving the same content for 7 days | Check and write in **one Lua script** (`EXISTS` then `HSET` / `SET … EX`) | [§3.3](#33-redis-connection--ttl) |
> | 29 | The MCP entry imports the model or prints to stdout | Each application loads ~1.1 GB again; a stray `print()` corrupts the JSON-RPC stream | The thin client imports neither `sentence_transformers` nor `torch`; nothing but MCP messages on stdout | [§4.6](#46-mcp-thin-client) |
> | 30 | `urllib.request.urlopen` for `127.0.0.1` | With `HTTP_PROXY` set (company PCs) every request goes to the proxy; the server looks down and every hook waits | Open requests with `build_opener(ProxyHandler({}))` | [§3.15](#315-resident-server) |
> | 31 | Endpoints written as `async def` | A long `/repair` or search blocks `/health`; the CLI decides there is no server and starts another | Plain `def` for every endpoint that touches Redis or the model | [§3.15](#315-resident-server) |
> | 32 | The plugin's MCP entry (PyPI code through `uvx`) next to a generated installation's hooks and CLI | They stop and restart each other's server on every call (different `code_version`) | Method A stops and lets the user choose while the plugin is enabled (§8) | [§14](#14-coexistence-with-other-n3mc-products) |
> | 33 | Hook output longer than 10,000 characters | Claude Code moves it to a file and Claude sees a 2,000-character preview | `context_max_chars` (default 9,500) on the hook's and the MCP `search_memory`'s block | [§3.17](#317-context-size-limit) |
> | 34 | A hook that raises or exits non-zero when Redis or the server is down | Claude Code shows a hook error on every message; the prompt is lost | `audit.log` first; direct save without a vector; a notice; exit 0 | [§12](#12-claude-code-hooks) |

### 3.1 ID Hierarchy

N3MemoryCore uses 5 ID fields to identify the origin and context of each record:

| ID           | Stored in       | Generated                          | Granularity          | Purpose                                                                                            |
| ------------ | --------------- | ---------------------------------- | -------------------- | -------------------------------------------------------------------------------------------------- |
| `id` (PK)    | Redis hash      | Per record (UUIDv7, time-ordered)  | **One record**       | Unique identifier for each memory — used for deletion and dedup                                    |
| `owner_id`   | `config.json`   | First startup (UUIDv4)             | **Owner**            | Identifies whose data this is — stored as a TAG field and returned in results; filtering is done in Python (see §3.12) |
| `local_id` (agent_id)   | `config.json`   | First startup (UUIDv4)             | **Agent / install**  | UUIDv4 identifier for the install. Stored for compatibility; not used in Lite ranking.            |
| `session_id` | In-memory       | Per server process startup (UUIDv4) | **Server process**   | Identifies which process wrote the record. Override per call via the `save_memory` / `search_memory` argument or the `N3MC_SESSION_ID` env var. **Lite applies the same `b_session` ranking as Pro** (match=1.0, mismatch=0.6 by default). Pinning a consistent `session_id` per project surfaces that project's memories above unrelated cross-project rows in the same Redis instance. Also serves as the filter key for `delete_memories_by_session`. "Server process" means the MCP entry process (the thin client resolves the default — argument → its `N3MC_SESSION_ID` → its own startup UUIDv4 — and always sends it, §4.6). Hook records carry Claude Code's `session_id` from the hook input (§12). |
| `agent_name`   | Redis hash      | Per `save_memory` call (free-form) | **Agent display**    | Human-readable label (e.g. `"claude-desktop"`, `"claude-code"`). Hook records: always `"claude-code"`. MCP: the `agent_name` argument, else `N3MC_AGENT_NAME`, else the client's `clientInfo.name`, else empty (§4.6). |

### 3.2 Embeddings

- Model: `intfloat/multilingual-e5-base` (default) / Vector: `float[768]` (default)
- **The model is configurable**: set `embedding_model` (default `intfloat/multilingual-e5-base`) and `embedding_dim` (default `768`) in `config.json` so each deployment picks its own quality / resource / language tradeoff (e.g. `intfloat/multilingual-e5-large` at 1024 dims, or a domain-specific multilingual model). The product itself stays language-neutral — the choice belongs to the operator, not baked into the code. `embedding_dim` MUST match the chosen model's output dimension — the RediSearch vector index is built with this value. Changing either the model or the dimension requires a process restart and an index flush (a different dimension is incompatible with existing vectors). **AI MUST NOT auto-change these (see the §3 opening warning) — change them only via a human `config.json` edit.**
- Always specify `normalize_embeddings=True` at encoding time to guarantee L2-normalized vectors (norm=1). This matters even with cosine distance: an unnormalized input breaks the `(1 − cosine_distance)` ↔ similarity identity.
- **Input Prefixes (Required)**: Without prefixes, this model's accuracy degrades significantly:

  ```python
  # At save time (registering as a document)
  text_to_embed = "passage: " + content

  # At search time (matching as a query)
  text_to_embed = "query: " + keyword
  ```

### 3.3 Redis Connection & TTL

**Connection**: constructed from `redis_url` (config field) or the `N3MC_REDIS_URL` environment variable (env wins). Default: `redis://localhost:6379/0`. `decode_responses=False` — the client must handle binary embedding payloads. **Host `localhost`**: before building the client, try a TCP connection to `127.0.0.1:<port>` with a 0.3-second timeout; when it succeeds, build the client with `127.0.0.1` in place of `localhost` (user name, password, port and DB unchanged); otherwise use the URL as it is. The configured `redis_url` and every text that shows it stay unchanged. **Why**: Windows resolves `localhost` to `::1` first, and a Redis that listens on `127.0.0.1` only (`docker run -p 127.0.0.1:6379:6379`) then costs the whole `socket_connect_timeout` (2 seconds) on every new connection — measured 2.0 s, and 0.005–0.04 s with `127.0.0.1`.

> **⚠️ Implementation note (redis-py 8.0+ / RESP3)**: As of redis-py 8.0 the default protocol of `from_url()` became **RESP3**. Combining `decode_responses=False` with RESP3 makes `FT.SEARCH` responses arrive as a **dict keyed by bytes**, `Result.from_resp3` fails to parse, and **search always returns 0 results**. **The current implementation absorbs this by (a) pinning `redis<8.0.0` in `pyproject.toml` and (b) also handling the case where `FT.SEARCH` returns a dict response.** If you deliberately use a newer redis-py, **explicitly pass `protocol=2` (RESP2)** on connect (`redis.from_url(url, decode_responses=False, protocol=2)`). Apply this to **both** the live client and the test fixtures.

**TTL**: every `HSET` of `mem:<uuid>` is followed, in the same pipeline, by `EXPIRE mem:<uuid> <ttl_seconds>`. The sibling `mem:sha:<sha1>` guard is taken **before** that pipeline, with `SET … NX EX <ttl_seconds>` (§3.8), so it has the same TTL. Default TTL is 604 800 s (7 d).

**Atomicity and the guard**: the guard and the record(s) are written by **one Lua script**, `SAVE_WITH_GUARD` (§3.8): it runs `SET <guard> <id> NX EX <ttl>` and, only when that succeeded, `HSET` + `EXPIRE` for every record (a standalone record, or the parent document and **all** its chunks), all in one atomic step. `SET NX` still decides which of two simultaneous saves of the same content wins, a record without a TTL is not possible, and **a guard without its record is not possible either**. Do not take the guard first with its own `SET NX` and write the records afterwards in a `MULTI`/`EXEC` pipeline: even if the failure handling deletes the guard again, a process that ends in between (the server stopped, the PC shut down) leaves the guard alone, and every retry of the same text is answered `duplicate` for up to `ttl_seconds` while nothing is stored. A hook save with `written_at` (§12.6) writes a fixed end time with `PXAT` and `PEXPIREAT` instead of `EX <ttl>` and `EXPIRE` (§3.8 (A) step 4).

**A search never resets a TTL**: every record, chunk, parent document and guard is deleted `ttl_seconds` (7 days) after the save that wrote it. For a hook save, that save is the moment the hook call that carried the text wrote its `audit.log` line (§12.2, §12.6). No search, recall, list or other read changes a TTL. Do not reset the TTL of search hits (for example of the top ordinary rows, their parent documents, sibling chunks and guards): a record that kept coming up in searches would outlive the "deleted 7 days after it was saved" that the INSTRUCTIONS (§5 (1)), the tool descriptions (§5 (3)), the rules file (§12.9) and the README tell the user. That promise is the specification. `ttl_refresh_on_search` is not a setting (a value left in an existing `config.json` is ignored, §6). A record and its guard are written with the same TTL by one script (`SAVE_WITH_GUARD`, §3.8) and neither is ever reset, so they expire together without any guard refresh.

**Conditional writes to an existing record**: `HSET` creates its key when it does not exist. The one write that `save_memory` does not make itself — the re-embedded vector of `repair_memory` (§3.10) — therefore runs as **one Lua script that checks the record and writes in the same atomic step** (`KEYS` / `ARGV` as in `EVAL`):

```lua
-- HSET_IF_EXISTS   KEYS[1] = mem:<id>        ARGV[1] = field, ARGV[2] = value
if redis.call('EXISTS', KEYS[1]) == 1 then
  redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
  return 1
end
return 0
```

- `HSET` on an existing key keeps its TTL; the script never calls `EXPIRE` and never creates the record.
- Register the scripts once (redis-py `register_script`) and run them through the pipeline (`script(keys=…, args=…, client=pipe)`); redis-py loads a script the server does not know yet. A script is atomic on its own — a pipeline of scripts needs no `MULTI`.
- Plain `EXPIRE` needs no script: it never creates a key.

> **⚠️ Why**: do not check first and write later (for example `EXISTS` then `HSET` in `repair_memory`, or a guard `SET` sent after a check). A guard written again after the record was deleted rejects the same content as `duplicate` for 7 days although no record exists; a record that expires between `EXISTS` and `HSET` comes back holding only `embedding`, with no TTL. Such a hash has no `owner_id`, so no search shows it and no delete removes it — it stays in Redis forever, which breaks "every write sets a TTL" (§3.4). The gap is milliseconds wide, but the Desktop app and the terminal `claude` run separate server processes against the same Redis.

### 3.4 Ephemerality (No Modifications or Optimizations Allowed)

On `save_memory` calls, take the sha1 guard (`SET NX EX`) and write HSET + EXPIRE in one Lua script (`SAVE_WITH_GUARD`), inside the same call (§3.3, §3.8) — no batching, no queuing. The key must have a finite TTL when the `save_memory` response returns.

**The following are absolutely prohibited (even for "performance" or "persistence" reasons):**
- Writing records without an `EXPIRE` (i.e. infinite TTL).
- Enabling Redis RDB / AOF persistence policies that would survive container removal for the sole purpose of extending Lite memory lifespan. (The user may, of course, choose any Redis configuration; the spec simply doesn't rely on it.)
- TTL extension on read (`TOUCH`, `EXPIRE` or any other TTL reset in `search_memory`, `recall_thread`, `list_memories` or the hook's search). **There is no exception** (§3.3): every record is deleted 7 days after it was saved.
- Write buffering / deferred pipelines beyond the single save call.

**Reason**: the Lite build's differentiation is explicit volatility; circumventing it erodes the product distinction.

**`enforce_ephemeral()` — turning off Redis persistence**: called after every successful connect (startup and every reconnect, §3.9).

1. **Other databases first**: run `INFO keyspace`. If any database other than the connected one (the `db` of `redis_url`, default 0) holds keys, go to step 4. If `INFO` is refused, also go to step 4: the other databases cannot be checked.
2. Look at the keys of the connected DB with `SCAN` (`COUNT 1000`), stopping at the first key that does not start with `mem:`, `doc:` or `docsha:` (`mem:sha:` keys start with `mem:`). The RediSearch index itself is not a key.
3. If the connected DB is empty or holds only those keys: `CONFIG SET appendonly no` and `CONFIG SET save ""`.
4. Otherwise (a key that is not N3MC's in the connected DB, keys in another DB, or a refused `INFO`) **do not change the configuration**. Add the notice `shared_redis` (shown like the config notices of §6, on the first successful `search_memory`): `shared_redis: the Redis at <host>:<port> also holds keys that are not N3MC's, so its persistence settings were left unchanged. N3MC memories in it may survive a Redis restart. Use a dedicated container (docker run -d --name redis-stack -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest) for Lite.`
5. If `CONFIG` is refused (managed Redis, `rename-command`, ACL), print one line to stderr and add the notice `config_refused` (same wording rules: what happened, that persistence may still be on, the dedicated-container hint). Never fail the connection because of it.

> **⚠️ Why**: the default URL is `localhost:6379`, where a user may already run Redis for something else. Changing the persistence of whatever Redis Lite is pointed at would make that data disappear at the next Redis restart, without any message. Lite's 7-day promise is kept by the TTL on every key; turning persistence off only keeps N3MC data off the disk, which does not justify touching another program's data.

> **⚠️ Why the other databases are checked**: `SCAN` sees only the connected database, while `CONFIG SET` changes the whole server. Without this check, a Lite pointed at DB 0 of a Redis whose other databases hold another program's data would turn persistence off for all of them, and that data would be lost at the next Redis restart.

### 3.5 Data Layout

```
mem:<uuid>                  HASH (memory record OR chunk)
    id              string      UUIDv7 (same as the key suffix)
    content         string      original text verbatim (chunk text if chunked)
    content_ngram   string      CJK bigram expansion (BM25 side channel)
    content_fts     string      index text (the body without the role prefix and [code omitted]; §3.7)
    timestamp       string      ISO 8601 UTC
    timestamp_epoch number      unix seconds (SORTABLE)
    owner_id        string      TAG
    local_id        string      TAG
    agent_name        string      TAG
    session_id      string      TAG
    turn_id         string      TAG — the turn_id of save_memory (empty string when none)
    importance      number      0.5–2.0 (from save_memory; default 1.0)
    access_count    number      always 0 (kept so that the stored format does not change; never read)
    parent_id       string      TAG — parent doc id when this row is a chunk
                                (empty string for standalone memories)
    embedding       bytes       FLOAT32 * 768 little-endian
    TTL                         ttl_seconds (default 604 800)

mem:sha:<sha1>              STRING
    value = the associated mem id (standalone rows only;
            chunks do NOT get a per-chunk sha guard)
    TTL = same as mem:<uuid>

doc:<uuid>                  HASH (parent document — verbatim whole-body store;
                                   NOT in the RediSearch index)
    id              string      UUIDv7
    content         string      full verbatim body
    timestamp       string      ISO 8601 UTC
    timestamp_epoch number      unix seconds
    owner_id        string
    local_id        string
    agent_name        string
    session_id      string
    turn_id         string      the turn_id of save_memory (empty string when none)
    chunk_count     number      number of chunks emitted for this doc
    chunk_ids       string      space-separated list of child chunk ids (for the cascade delete, §3.5)
    TTL                         ttl_seconds

docsha:<sha1>               STRING
    value = associated doc id (parent-level exact-duplicate guard)
    TTL = same as doc:<uuid>

n3mc_idx                    RediSearch index, ON HASH PREFIX 1 mem:
    SCHEMA:
        content_fts     TEXT weight 1.0
        content_ngram   TEXT weight 0.8
        timestamp_epoch NUMERIC SORTABLE
        owner_id        TAG
        local_id        TAG
        agent_name        TAG
        session_id      TAG
        turn_id         TAG
        importance      NUMERIC
        access_count    NUMERIC
        parent_id       TAG
        embedding       VECTOR FLAT 6 TYPE FLOAT32 DIM 768 DISTANCE_METRIC COSINE
```

- **Primary Key**: UUIDv7 (time-sortable; generated at insert time). Use `uuid_utils.uuid7`.
- **Parent docs are NOT indexed**: `doc:` / `docsha:` keys live outside the `PREFIX 1 mem:` index prefix. Search always hits chunks (`mem:*`) first; the parent is looked up in a post-retrieval step (see [§3.11](#311-verbatim-recall-parent-document--chunks-pattern)).
- **Delete semantics**: `delete_memory` branches on the id:
  - Only records of the configured `owner_id` are deleted (another owner's id → `not_found`).
  - If a `doc:<uuid>` key exists with that id → delete the parent, `docsha:<sha1>`, and every chunk listed in its `chunk_ids` (older parents without `chunk_ids`: chunks whose `parent_id` matches, §3.11), in a single `MULTI`/`EXEC` pipeline (cascade). Each candidate guard — `docsha:<sha1>` and, when the parent has a `turn_id`, `docsha:<turn_id>:<sha1>` — is deleted **only when `GET` of it equals this parent's id** (§3.16 "Deleting these guards"), by a Lua script that receives the guard keys alone (`DEL_GUARD_IF_OWNED`: for each `KEYS[i]`, `if GET KEYS[i] == ARGV[1] then DEL KEYS[i]`). Never pass any other key to that script (not even a placeholder name): a key that the delete does not own must not be touched, because the Redis may hold other data. `delete_memories_by_session` deletes each parent of the session the same way.
  - Otherwise → delete `mem:<uuid>` and its sibling `mem:sha:<sha1>` — **only for a standalone record, and the guard only when it points at this record**: a child chunk (non-empty `parent_id`) owns no guard, so deleting it deletes only `mem:<uuid>`. For a standalone record, one Lua script deletes the record and deletes each candidate guard — `mem:sha:<sha1>` and, when the record has a `turn_id`, `mem:sha:<turn_id>:<sha1>` — only when `GET` of it equals this id. `delete_memories_by_session` uses the same check for each standalone record. (Deleting the guard together with a chunk would remove the guard of a standalone record with the same text, so the next save of that text would be `saved` again and the record stored twice.)

### 3.6 Ranking Formula

Identical to the Pro build:

```
Final Score = (cos_sim × 0.7 + keyword_relevance × 0.3) × time_decay × b_local × b_session
```

Where `b_local` is the **importance coefficient**:

```
b_local = clamp(0.5, 2.0, stored_importance)
```

- `stored_importance`: provided at `save_memory` time (default `1.0`, range `0.5–2.0`).
**A search writes nothing to a record**: there is no hit counter and no frequency boost. Do not increment `access_count` (or write any other field) on search hits. Writing to a hash that the index covers makes RediSearch index the document again; the stale entries stay in the inverted index until its garbage collector runs (by default only after 100 such documents), and they are counted in the document frequency of every term of the document. The BM25 of a record that is found often therefore falls with every search, down to 0 (measured: 1.623 → 0.0 after 26 increments; 2 minutes later still 0.0), and the results of a search depend on the searches before it. `access_count_enabled`, `access_count_weight`, `access_count_max_boost` and `ttl_refresh_top_k` are not settings; a value left in an existing `config.json` is ignored (§6).

`b_session` is the **session-match coefficient** (same contract as Pro):

```
b_session = b_session_match     if  row.session_id == effective_session
          = b_session_mismatch  otherwise
```

- `b_session_match`: default `1.0`. Multiplied into rows whose stored `session_id` matches the request's `effective_session` (resolved via per-call argument → `N3MC_SESSION_ID` env var → per-process startup UUID).
- `b_session_mismatch`: default `0.6`. Pushes rows from other projects sharing the same Redis instance below the current session's results.
- This is the primary signal for ChatLink-style "one chat = one session_id" workflows: surfacing the current chat's memories above unrelated cross-project noise. Pass the same `session_id` to both `save_memory` and `search_memory` to make this work.

When `effective_session` is empty, the match check always fails and every row receives `b_session_mismatch` — symmetrically, so no row gains an advantage. To explicitly disable the bias, set both `b_session_match` and `b_session_mismatch` to `1.0`.

**cos_sim** — **derived directly from RediSearch's cosine distance**:

$$cos\_sim = \max(0,\ \min(1,\ 1.0 - cosine\_distance))$$

RediSearch returns `cosine_distance ∈ [0, 2]` for normalized vectors. Clamping to `[0, 1]` discards the "opposite direction" half-space, which we treat as irrelevant for memory retrieval.

**keyword_relevance** — normalize RediSearch BM25 scores to `[0.0, 1.0]`:

1. If `|bm25_score| < bm25_min_threshold` (default `0.1`), set to `0.0`.
2. Otherwise: `|bm25_score| / max(1.0, max_|bm25_score| in result set)`.

(RediSearch BM25 scores are non-negative, but the `abs()` keeps the algorithm identical to the Pro build where FTS5 produces negative scores.)

> **⚠️ Implementation note (fetching the BM25 score — the most frequent bug)**: RediSearch `FT.SEARCH` **does not return scores by default**. Without **`.with_scores()` on the redis-py `Query`, `doc.score` is `None`**, the implementation falls back to `bm25 = 0.0`, and **keyword_relevance is always 0 → the BM25 leg of the hybrid search (weight 0.3) dies completely** (it degrades to vector-only; the lexical rerank compensates, which is what makes it deceptively appear to work). Furthermore, even with `.with_scores()`, the **default scorer is TFIDF**, which on a small corpus returns a flat `1.0` for every doc and does not reflect term frequency. **Explicitly set the scorer to `BM25`**:
> ```python
> Query(raw_q).with_scores().scorer("BM25").paging(0, k).dialect(2)
> ```
> To survive Redis version differences (`BM25` was renamed to `BM25STD`), fall back in the order `BM25` → `BM25STD` → default for robustness. Measured (two docs containing the same term 1× vs 5×), `BM25` differentiates them at `0.20` / `0.56` respectively.

**time_decay**:

$$time\_decay = 2^{-\frac{days\_elapsed}{half\_life\_days}}$$

Default `half_life_days = 3` — deliberately shorter than the 7-day TTL so that `time_decay` is actually informative in the Lite build: a fresh entry scores 1.0, a 3-day-old one exactly 0.5, and a 7-day-old (near-expiry) one ≈ 0.20. This pushes recent context ahead in ranking. This is a Lite-specific tuning; the Pro build keeps a 90-day half-life to match its permanent horizon.

**Lightweight lexical rerank** (post-fusion):

After the hybrid score above is computed, an optional CPU-only rerank pass boosts each candidate's score by:

- `coverage × rerank_weight` (default weight `0.3`), where `coverage` is the fraction of query tokens that appear in the content. **Both the query and the content are tokenized with `prepare_query` (§3.7)** — NFKC, control characters and ASCII / CJK / full-width punctuation to spaces, whitespace split **augmented with CJK bigram tokens**, lower-cased — so `note,` in the content counts as `note` (the tokens are the lower-cased `prepare_query(text).split()`: a pure-CJK run contributes only its two-character bigrams, never the whole run as one token), and Japanese/Chinese queries contribute a real coverage signal (without bigrams, `.split()` collapses a pure-CJK query into a single token and coverage degenerates to a binary whole-query-substring match). (Splitting on whitespace only would never count a word followed by punctuation.)
- `rerank_phrase_weight` (default `0.2`) added when the entire query string appears as a substring of the content (case-insensitive).

Parent-document resolution happens **before** lexical rerank: chunk hits are expanded to their full `doc:<parent_id>` body first, then rerank operates on the full verbatim content. This ensures that a query phrase appearing in a non-matching chunk of the same document still boosts the parent's rank correctly (see [§3.11](#311-verbatim-recall-parent-document--chunks-pattern)).

Set `lexical_rerank_enabled: false` in config to skip this pass (candidates are then sorted by the hybrid score only).

**Words are split once per search**: within one search, make the query tokens and the query phrase (NFKC, stripped, lower-cased) once at the start. The tokens of a row's text and its NFKC lower-cased text are also made once per distinct text (kept in a dictionary keyed by the text) and reused by the ranking of the normal rows and of the weak rows (§3.14 step 6). The dictionary is dropped when the search ends; nothing is kept across searches. `lexical_bonus(query, content, weight, phrase_weight)` calls `lexical_bonus_from(query_tokens, phrase, content_tokens, lowered, weight, phrase_weight)`, which computes the bonus from the split values. The formula and the result do not change. `cjk_bigram_expand` (§3.7) finds CJK runs with one regex whose character class holds the same ranges as `_CJK_RANGES` (no range check per character); its output is identical, character for character, to checking each character. Why: the bonus of a parent document is computed on the full text, so with many long records, splitting text into words takes most of the search time (measured: with 67 replies of median 2,533 characters added, the median search for a short question went from 277 ms to 93 ms, and for a 2,000-character message from 773 ms to 172 ms).

**The `min_score` filter is applied AFTER lexical rerank, on `filter_score` (below).** A candidate whose fused score sits just below `min_score` can still be kept if the phrase/coverage rerank boost lifts its final score over the threshold, so the score floor is enforced *after* rerank rather than at fusion time. Pruning at fusion time would discard a record that contains the exact query phrase but has a weak embedding before the reranker could rescue it — hence this ordering matters (see [§6](#6-configuration) `min_score`).

**`filter_score` — what the floors judge**: every candidate carries two values.

| Value | Formula | Used for |
|---|---|---|
| `score` | `(cos_sim × 0.7 + keyword_relevance × 0.3) × time_decay × b_local × b_session` + rerank boost | The order of the results and the `score=` shown |
| `filter_score` | `(cos_sim × 0.7 + keyword_relevance × 0.3) × b_local` + rerank boost | `min_score` (§3.6) and the relative cut (§3.14 step 5), and the order of the weak matches (§3.14 step 6) |

`time_decay` and `b_session` decide **which records come first**, not whether a record is shown: a 3-day-old record or one saved before the server restarted (another `session_id`) still appears when it is as relevant as the top hit, just lower in the list. The rerank boost is added to both values.

The shaping steps that run around this formula (vector floor, newest version first, relative cut) are in [§3.14](#314-search-result-shaping).

### 3.7 Text Tokenization & Punctuation Handling

**Tokenizer**: RediSearch's built-in tokenizer (whitespace + punctuation split, case-folded). The Porter stemmer used by the Pro build is **not** available here.

**CJK bigram expansion**: Japanese and Chinese text lacks inter-word spaces, so the raw RediSearch tokenizer collapses whole sentences into a single BM25 token and keyword relevance degenerates. To compensate, at save time the server expands every contiguous CJK run of the index text (`content_fts`, below) into **overlapping bigrams** (e.g. "記憶装置" → "記憶 憶装 装置") and stores the result in a parallel `content_ngram` TEXT field. BM25 queries apply the same expansion and run `@content_fts:(...) | @content_ngram:(...)`, giving working Japanese partial-match retrieval without touching vector search (the e5 embedding model handles Japanese natively).

**Index text** (`fts_text`): `content_fts` and `content_ngram` are built not from `content` itself but from the body (for a chunk, that chunk) before the role prefix of §3.16 (`[user] `, `[claude] `, `[user i/N] `, `[claude i/N] `) is added, with every `[code omitted]` replaced by a space. `content_fts` is that text; `content_ngram` is its form after NFKC normalization, punctuation stripping and bigram expansion, as before (§5 (5)). A `save_memory` from MCP, which has no prefix, drops `[code omitted]` the same way. The stored `content` does not change (display, the duplicate check and deletion keep using `content`). **Why**: with the prefix and `[code omitted]` in the index, a query containing `user`, `claude`, `code` or `omitted` hits, through BM25, every hook record or every record that had code, and unrelated records rise.

**An index of the old form**: only when the existing `n3mc_idx` has no `content_fts` attribute (`attributes` of `FT.INFO`) and its vector `DIM` equals `embedding_dim`, `ensure_index()` runs `FT.DROPINDEX n3mc_idx` (without `DD`: the hashes stay) and then `FT.CREATE` again. When `FT.DROPINDEX` fails with an error whose message contains `unknown index` (compared in lower case; another process dropped it first), go on to `FT.CREATE`; `already exists` is success. When the `DIM` differs, do not rebuild; add `index_dim_mismatch` as before (a rebuild would leave out every existing record whose vector has the other dimension). Records saved before the rebuild have no `content_fts`, so until they expire (`ttl_seconds` after saving; 7 days by default) BM25 finds them through `content_ngram` only (which still holds the prefix). These records are not rewritten. A server of an earlier version treats the rebuilt index as existing (`already exists`) and does not recreate it, so to go back to such a version, run `FT.DROPINDEX n3mc_idx` (without `DD`) first.

**Query cleaning** (`prepare_query`) — before submitting the user's query to RediSearch: NFKC-normalize, replace control characters with spaces, apply `strip_fts_punctuation` (ASCII **and** CJK / full-width punctuation), run CJK bigram expansion, and collapse whitespace. Every RediSearch special character is stripped, so no escaping is needed. Store raw (verbatim) `content` in the hash (the index does not use `content`: RediSearch tokenizes the index text `content_fts` above on the fly, and `content_ngram` holds its pre-expanded form, built with the same punctuation stripping).

```python
_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]')
_PUNCT_STRIP_RE = re.compile(
    r'[,.<>{}\[\]"\':;!@#$%^&*()\-+=~|\\/?`'
    r'「」『』【】（）〈〉《》〔〕［］｛｝・、。，．！？；：―─…“”‘’]'
)

def prepare_query(text: str) -> str:
    text = normalize_text(text)              # NFKC
    text = _CTRL_RE.sub(' ', text)
    text = _PUNCT_STRIP_RE.sub(' ', text)
    tokens = cjk_bigram_expand(text).split()
    # Tokens with no letter or digit (e.g. a lone '_') are not indexed by
    # RediSearch and leave an empty '@content_fts:()' → syntax error.
    return ' '.join(t for t in tokens if any(ch.isalnum() for ch in t))

def drop_lone_cjk_tokens(q: str) -> str:
    # BM25 query only: drop single-character CJK tokens (particles such as
    # は / の / を left over by bigram expansion) when other tokens remain.
    tokens = q.split()
    kept = [t for t in tokens if not (len(t) == 1 and _is_cjk(t))] or tokens
    # Hiragana-only tokens (して / ます / どう) too, when
    # another token remains.
    content = [t for t in kept if not all(
        0x3040 <= ord(c) <= 0x309F or c == 'ー' for c in t)]
    return ' '.join(content or kept)
```

`_bm25_search` uses `drop_lone_cjk_tokens(prepare_query(query))` and **joins the remaining terms with OR**:

```python
terms = drop_lone_cjk_tokens(prepare_query(query)).split()
q = "|".join(terms)
fts_query = f"(@content_fts:({q}) | @content_ngram:({q}))"
```

A record matches when it contains **any** term; BM25 scores records with more and rarer terms higher, and the lexical rerank adds the coverage of all terms, so records that contain all terms still rank higher. A single CJK character left after bigram expansion (`「記憶装置」は？` → `記憶 憶装 装置 は`) is usually a particle and would match almost every Japanese record under OR, so it is still dropped. A query that consists only of single CJK characters is kept as is.

**Hiragana-only tokens**: bigrams made only of hiragana (`して`, `ます`, `どう`) are dropped the same way when another token remains. They appear in most Japanese records, so under OR an unrelated question matched through them (`来週の株価はどうなる` matched `今日の天気はどうですか` through `はど` and `どう`). The same rule was measured in N3MC-Pro's bigram index. A query made only of hiragana-only tokens is kept as is. Lite already indexes CJK bigrams, so the other FTS rules of the SQLite editions (3-character grams, a second index) do not apply.

> **⚠️ Why OR**: RediSearch joins the terms inside `@field:(a b c)` with AND. With AND, `quick fox` finds a record, but `quick fox elephant`, `what did the quick fox do` and `記憶装置 大阪` find nothing when no record contains every term; the keyword part (30 %) of the score is then 0. Free joins the terms with OR too.

`prepare_query` also drops tokens that contain no letter or digit (`str.isalnum`), such as a lone `_`: RediSearch does not index them, so a query made only of them would become `@content_fts:()` and fail with a syntax error.

> **⚠️ Why control characters and CJK punctuation must go**: a control character such as `\x00` left in the query makes `FT.SEARCH` fail with `Syntax error`; the error is caught, so the BM25 leg silently disappears for that query. CJK punctuation is not in the ASCII set, so `「記憶装置」は？` would be expanded into bigrams such as `「記` and `は？`. With the terms joined by AND, one bigram that never occurs in any document would turn the whole BM25 leg into **0 hits** — and Japanese questions almost always end with `？` or contain `「」`. Stripping them on both sides restores keyword matching. A BM25 failure must never fail `search_memory`: catch it and continue with vector results.

**Empty-query rule**: if the cleaned query is empty after stripping, skip keyword search and rank using vector search only.

> **⚠️ Implementation note (don't forget to apply NFKC normalization)**: As defined in [§3.13](#313-encoding-safety), **NFKC normalization is applied to embedding generation, dedup-hash computation, and the BM25 text (`prepare_query` and the stored `content_ngram`)** (`unicodedata.normalize("NFKC", text)`). This makes full-/half-width (`ＡＩ`↔`AI`, `２０２６`↔`2026`) and composed/decomposed forms equivalent for search and dedup. It is **easy to forget**, so to be explicit: normalize **both** the text fed to `embed()` and the SHA1 input used to build the `mem:sha:` / `docsha:` guard keys with NFKC. **Do not apply it to the stored `content` HASH field** (preserve the verbatim contract). Run the same normalization consistently across all of save / dedup-check / delete (otherwise the hash at save time won't match the hash at delete time).

### 3.8 Duplicate Rejection (exact only)

`save_memory` branches on whether the input body exceeds `chunk_threshold` (default 400 chars).

**(A) Single-chunk path** (body ≤ `chunk_threshold`):

1. **Exact dedup (O(1))** — `EXISTS mem:sha:<sha1(content)>`. If the key exists, return `{"status": "duplicate", "saved": false}`.
2. Compute the embedding.
3. Build the record's fields.
4. **Take the guard and write the record in one Lua script** — `SAVE_WITH_GUARD` with `KEYS = [mem:sha:<sha1>, mem:<id>]` and `ARGV = [<id>, "ex", <ttl_seconds>, <number of field/value pairs>, <field>, <value>, …]`. A hook save with `written_at` (§12.6) passes `"at", <end time>` instead of `"ex", <ttl_seconds>`; the end time is `floor(written_at × 1000) + ttl_seconds × 1000` in UNIX milliseconds. With `"at"`, the script first compares Redis `TIME` (in milliseconds) with the end time; when it is past, it writes nothing and returns -1, and `save_memory` returns `{"status": "expired", "saved": false}`. The script then runs `SET <guard> <id> NX EX <ttl>` (with `"at"`: `SET <guard> <id> NX PXAT <end time>`); when that returns nothing (another save of the same content got there first) it writes nothing and returns 0, and `save_memory` returns `duplicate`; otherwise it runs `HSET` + `EXPIRE` (with `"at"`: `PEXPIREAT <end time>`) for the record and returns 1. For an `"at"` save, `ttl_seconds` in the response is the number of seconds left after the write. Why: the embedding can take seconds before the write; a TTL in seconds set at the write would move the end by that time and could even write a text whose time is already over. (Step 1 only avoids computing an embedding for an obvious duplicate; step 4 decides: an `EXISTS` followed by a separate write would let two simultaneous saves of the same content both through.) If building the fields or sending the script fails, nothing of this save is in Redis, except when the script failed half-way: then delete the guard only if it still holds this save's `<id>` and `mem:<id>` does not exist, and report the error. Never delete a guard that holds another id (it belongs to another save). (This includes a failure while the fields are built — a lone surrogate in `agent_name` / `session_id` / `turn_id`, or a value that is not a string, such as `turn_id: 12` from an older MCP SDK that does not check the input types: a guard left behind would answer the content `duplicate` for `ttl_seconds` although nothing was stored.)

**(B) Multi-chunk path** (body > `chunk_threshold`): dedup runs at the **parent-document level** against the full body.

1. **Parent-level exact dedup (O(1))** — `EXISTS docsha:<sha1(full_text)>`. If the key exists, return `{"status": "duplicate", "saved": false, "parent_id": "<existing>"}`.
2. Chunks themselves are **not** given per-chunk sha guards. Reason: sliding-window chunks are overlapping by design and would otherwise reject each other.

If the parent-level check passes, a single `save_memory` call:
1. Splits the body and **computes the embedding of every chunk first** (no Redis write yet).
2. Builds the fields of `doc:<parent_id>` and of **all** chunks (no per-chunk sha guard; each chunk's `parent_id` field is set to the parent id).
3. Takes the guard and writes them in **one** Lua script, `SAVE_WITH_GUARD` (as in (A) step 4) with `KEYS = [docsha:<sha1(full_text)>, doc:<parent_id>, mem:<chunk_id>, …]`: `SET <guard> <parent_id> NX EX <ttl_seconds>`, then `HSET` + `EXPIRE` for the parent and every chunk. `ARGV` is `[<parent_id>, "ex", <ttl_seconds>]` (or `[<parent_id>, "at", <end time>]`) followed, for each key of `KEYS` after the first and in that order, by `<number of field/value pairs>, <field>, <value>, …` (the `ARGV` of (A) step 4 is this layout with one record). When the end time is past, nothing is written: return `expired`. When the guard exists already, nothing is written: return `duplicate` with the existing `parent_id`.
4. On a failure, the same rule as (A) step 4: nothing is left half-written, the guard is deleted only when it holds this `parent_id` and `doc:<parent_id>` does not exist, and the same body can be saved again.

> **⚠️ Why**: if the parent and `docsha:` were written first and the chunk embeddings computed and the chunks written afterwards, a failure in between (connection lost, embedding exception) would leave a parent and a guard without chunks: the document could not be found (search hits chunks only), and re-saving it would be rejected as `duplicate` for 7 days.

> **⚠️ Write each record with one `HSET`**: `SAVE_WITH_GUARD` passes all field/value pairs of a record (the parent document and every chunk) to **one** `HSET` (in Lua: `redis.call('HSET', KEYS[k], unpack(ARGV, i, i + 2 * n - 1))`). Do not call `HSET` once per field. **Why**: RediSearch indexes the hash again after every `HSET`, and the old entries stay until the garbage collector runs (the same mechanism as "a search writes nothing to a record", §3.6). Writing field by field breaks the keyword scores from the moment of the save, and the search becomes vector-only (measured: 4 documents, each written with 3 `HSET` calls, score 0.0 with the `BM25` scorer; 0.637 with one call).

> **⚠️ No near-duplicate (similarity) rejection**: do not reject a new entry because an existing one has `cos_sim >= 0.95` (for short entries or for whole documents). With `multilingual-e5` that threshold cannot tell "the same content again" from "an updated version" or "a different item with the same shape": a fact saved again with a new value ("the budget is 120" after "the budget is 100"), or a setting sheet re-made with a few values changed, scores ≥ 0.95 and **the new version would be silently discarded** — the user's latest decision would never reach memory. Only exact duplicates are rejected. When both versions come back, `search_memory` puts the newest first and shows `saved=` times ([§3.14](#314-search-result-shaping)). The `dedup_threshold` config key is ignored.

> **⚠️ One Redis = one installation**: the guards `mem:sha:<sha1>` and `docsha:<sha1>` are made from the body alone — they do not contain `owner_id`. On a Redis used by one installation (the setup this document describes: one PC, a dedicated container, one `config.json`) this is the "exact duplicate" rule above. If two `owner_id`s share one Redis — several PCs or people pointing at the same Redis, or a `config.json` that was re-created with a new `owner_id` while the old records are still there — a body that one owner saved is answered `duplicate` for the other, and nothing is saved for the other owner until the guard expires with the record (`ttl_seconds`, 7 days by default). Nothing is deleted. The Lite build keeps this design; use one Redis per installation.

### 3.9 Startup Sequence & Self-Recovery

> **Where these steps run.** The Redis connection, the index and the embedding model live in the **resident server** (`python -m n3mc_mcp.cli --run-server`, §3.15), not in the MCP entry. Read this section with these substitutions:
> - "the server" / "the MCP server" / "the process" = the resident server process. `_main()` = `run_server()` in `cli.py`.
> - "before the stdio loop begins accepting requests" = before uvicorn starts listening. Steps 1–3 run there; step 4 (model) is started in a background thread by the FastAPI lifespan, so `/health` answers within seconds and a tool call that arrives during the load follows the 20-second rule below (keyword-only with the "still loading" notice).
> - The library import of the "Split the load in two" note still runs synchronously before uvicorn starts (it is harmless there and keeps one code path); the model construction runs in the background thread.
> - "the MCP client shows the server as connected" (§4.4): the thin client always answers `initialize` and `tools/list` itself (§4.6).
> - "restart the MCP client" (to apply a setting): the resident server restarts by itself on the next hook, CLI or MCP call after `config.json` changed (`code_version`, §3.15).
> - The MCP entry (thin client) runs none of these steps: it loads no model and never connects to Redis, except for the direct save of §4.6 "When the server is not available".

The server's `_main()` runs these steps in order, **before** the stdio loop begins accepting requests:

1. **Load config** (`load_config()`):
   - Read `config.json` from the data directory.
   - The config lives in `~/.n3mc-workingmemory/config.json`; on first start after upgrading from v1.6.x it is migrated from the legacy platform directory ([§7](#7-data-location)).
   - **Never overwrite a `config.json` the user mistyped** (replacing an unreadable file with defaults would lose the user's settings). See the table in [§6](#6-configuration): an unreadable file is left untouched and the server runs on defaults with in-memory UUIDs for this process; a wrongly typed item is ignored individually. Unlike the Pro build, the Lite does **not** attempt DB-based ID recovery — Redis may already be empty (TTL-expired).
   - Apply `N3MC_REDIS_URL` env-var override (takes precedence over the file).
   - If the file is readable and a field is missing, fill with defaults and persist.

2. **Redis connect & ping**:
   - Build a client from `redis_url`.
   - `PING`. **If it fails**: log a warning to `stderr` with the recovery hint (below) and continue without a working connection. The server stays up — the user can start Redis without restarting the MCP server (see "Redis availability on every tool call").
   - Build the client with `socket_connect_timeout=2` **and `socket_timeout=5`**. The connect timeout makes a reconnect attempt against a stopped Redis fail within seconds; the read/write timeout makes a Redis that accepted the connection but stopped answering (`docker pause`, a host that has just resumed from sleep, a congested network) fail within 5 seconds instead of blocking forever. A `redis.TimeoutError` is handled exactly like a lost connection (item 3 below).
   - **Why 5 seconds**: the largest single Redis round trip Lite makes is the one-pipeline write of a long document (§3.8 (B)); with the default `chunk_threshold` a 100,000-character body is about 260 chunks. Measured on the test Redis (Windows 11, Docker Desktop): that pipeline (parent, guard and 260 chunks with 768-dimension vectors) took 0.031 s (median of 5; max 0.044 s), and one KNN plus one BM25 `FT.SEARCH` took 0.007 s (max 0.008 s) — two orders of magnitude below 5 s.
   - When the client is rebuilt (reconnect), `close()` the old client first so its connection pool is released.

   > **⚠️ Why**: with only `socket_connect_timeout` set and the Redis container paused, `ensure_connected()` is still waiting after 20 seconds; the tools run synchronously inside the event loop, so every later tool call hangs as well and the server never recovers by itself.

   **Redis availability on every tool call** — the connection is checked per call, not only at startup:

   1. Before running any tool, the dispatcher calls `Database.ensure_connected()`: if the server is connected it sends `PING`; if it is not connected (or the `PING` fails) it rebuilds the client from `redis_url` and tries `PING` again. When a connection comes back, it re-runs `enforce_ephemeral()` and `ensure_index()` (the index may be missing on a fresh container). `stderr` gets one line when the state changes (lost / restored), not one per call.
   2. If Redis is unreachable, the tool is not run and the response is the **backend error with the recovery hint**: `search_memory` / `list_memories` / `recall_thread` → a `TextContent` starting with `Error: memory backend unreachable. <hint>`; `save_memory` → `{"status": "error", "saved": false, "reason": "<hint>"}`; `delete_memory` / `delete_memories_by_session` → `{"status": "error", "reason": "<hint>"}`; `repair_memory` → `{"status": "error", "message": "<hint>"}`.
   3. If the connection drops **during** a tool (`redis.ConnectionError` / `redis.TimeoutError`), the server marks itself disconnected and returns the same backend error for that tool. The vector / BM25 helpers must **re-raise** these two exceptions instead of swallowing them — swallowing them turns a stopped Redis into `_No memories found._`, which the LLM reads as "nothing was saved". Other `FT.SEARCH` errors (e.g. a query syntax error) are still caught and only that leg is skipped.
   4. **Hint text** (`backend_hint(redis_url)`, English, because this server is used worldwide): `Redis Stack is not reachable at <host>:<port>. If Docker itself is not running, start Docker (Docker Desktop) first. Then run: docker start redis-stack (first time: docker run -d --name redis-stack -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest). The memory server reconnects automatically — no restart needed; just retry.` `<host>:<port>` comes from `redis_url` **without the password or user name**.

   > **⚠️ Why**: a server that checks Redis only at startup keeps answering "Redis Stack is not running" after the user runs `docker start redis-stack` until the MCP client is restarted, and a server whose Redis stops later returns `_No memories found._` from `search_memory` and a raw `Error 10061 connecting to localhost:6379` from `save_memory`, with no hint. When Docker Desktop itself is stopped, `docker start redis-stack` fails with a Docker API error, so the hint names starting Docker first.

3. **Ensure RediSearch index** (`ensure_index()`):
   - `FT.CREATE n3mc_idx ON HASH PREFIX 1 mem: SCHEMA ...` as per [§3.5](#35-data-layout).
   - `ResponseError` containing `"already exists"` is success. Then compare the index's vector dimension (`FT.INFO n3mc_idx`, the `DIM` of the `embedding` attribute) with `embedding_dim`; if they differ, add the notice `index_dim_mismatch` (`index_dim_mismatch: the existing index n3mc_idx was built for <old> dimensions but embedding_dim is <new>; new vectors are not indexed. Drop the index (FT.DROPINDEX n3mc_idx) or flush the test DB, then restart.`). (Accepting the old index silently would leave new vectors out of it.) Then apply the check of §3.7 "An index of the old form".
   - **Any other failure does not stop the process**. The server keeps running in an "index missing" state and `ensure_connected()` tries `ensure_index()` again before every tool call. While the index is missing, every tool returns the backend error of item 2 below with the hint `The Redis at <host>:<port> does not provide RediSearch (FT.CREATE failed: <reason>). N3MC Lite needs Redis Stack, not plain Redis: docker run -d --name redis-stack -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest`. A connection error during `ensure_index()` is handled like any lost connection.
   - Idempotent: safe to call on every boot.

   > **⚠️ Why**: re-raising other `FT.CREATE` errors out of `_main()` would end the process when it is pointed at a plain Redis (`unknown command 'FT.CREATE'`) or loses the connection during start, and the client would show only a server that does not start, with no hint. §4.4 promises the opposite: the server stays connected and the LLM tells the user what to do.

4. **Preload embedding model** (`get_model()`):
   - Load `intfloat/multilingual-e5-base` into memory so the first tool call is not slowed by the one-time model load.
   - **Build from the local cache first**: construct the model with `SentenceTransformer(<model>, local_files_only=True)` while `huggingface_hub.constants.HF_HUB_OFFLINE` is set to `True` (restore the previous value afterwards). Only if that fails (first start, partial cache) construct it again without these settings, which downloads it. **Why**: with the files already cached, the online construction still asks the Hub whether each file changed, and transformers 5.x also asks for the model's info while loading the tokenizer even with `local_files_only`. On Windows 11 the construction took 5.5 s online against 2.0 s cache-only, and the first `search_memory` after `initialize`, which waits for this construction, took 5.7–5.9 s against 1.8–2.0 s — over and under the 3.0 s target of §10-1.
   - **Non-fatal**: if the model fails to load (e.g. offline, HF cache absent), log a warning and continue. The model is retried lazily by later `save_memory` / `search_memory` calls, **but at most once every 60 seconds** (`MODEL_RETRY_SECONDS`): within that window `embed()` returns `None` immediately instead of attempting the download again.
   - **Tool calls during the load wait at most 20 seconds**: a tool call that needs the model while the background load holds the lock waits for the lock for at most `MODEL_WAIT_SECONDS = 20`. If the load has not finished by then, `embed()` returns `None` for this call: `search_memory` runs keyword-only and prepends `> ⚠️ N3MC notice: The embedding model (<embedding_model>) is still loading (the first start downloads ~1.1 GB), so this search used keywords only and new entries are saved without vectors. Retry in a minute.`; `save_memory` saves without a vector and adds `"warning": "embedding_unavailable", "detail": "<the same text>"`. Entries saved without a vector get one later from `repair_memory` (§3.10). **Why 20 seconds**: with the Hugging Face cache present, constructing the model takes about 5 s after the import (measured, note below), so a call that arrives during a normal start still gets vectors with a 4× margin; a first-run download takes minutes and would otherwise block every tool call (and the event loop) past typical client tool timeouts. **The hooks do not wait at all**: the saves and the search the hooks send through the server carry `"no_model_wait": true` (§4.5, §12.3 step 4); within those requests `get_model()` never takes or waits for the lock and never loads the model itself — while the model is not ready it returns at once with the notice text above (the search runs keyword-only with that notice, the save goes on without a vector and `/repair` adds it later), and when the model is not loaded and no load is running (and the 60-s retry pause of a failed load is over) it starts the load in a background thread. **Why**: a hook makes three such calls per message (the previous reply, the search, the prompt), so with the 20-s wait every message waited about 55 s (the hook's child timeout) during the first-run download; this follows the same rule as the hook's server start (the hook never waits for a server start, §12.3). The MCP tools and the CLI commands keep the 20-s wait.
   - **Degraded-mode notice**: while the model is unavailable, the server says so instead of degrading silently. `processor.model_status()` returns the last load error. `search_memory` prepends `> ⚠️ N3MC notice: <model_unavailable_message>` to its output (every call while degraded, not only the first), and `save_memory` adds `"detail": "<model_unavailable_message>"` next to `"warning": "embedding_unavailable"`. The message (English): `The embedding model (<embedding_model>) could not be loaded (<error>), so search is keyword-only (BM25) and new entries are saved without vectors. The first start downloads the model (~1.1 GB) from Hugging Face: check the network or proxy, or pre-download it. The server retries automatically.` `stderr` gets one line per failed attempt (at most once a minute).

     > **⚠️ Why**: with no network and no cached model, retrying the download inside every tool call makes `save_memory` take ~24 s and `search_memory` ~12 s each, and without the notice `search_memory` gives no sign that the vector leg is off; the only log line is `Cannot send a request, as the client has been closed.`

> **⚠️ Implementation note (load the model in the background, *after* the stdio loop starts)**: Initializing `SentenceTransformer` takes **~30–40 seconds** even with the HF cache present, because of PyTorch init (measured 39s). Running it synchronously *before* the stdio loop starts makes the **MCP `initialize` handshake time out, so the client (e.g. Claude Code) fails to connect**. Start step 4 in the background (e.g. via `ThreadPoolExecutor`) **after `stdio_server()` begins listening**. That lets you return the initialize response right after steps 1–3 (measured ~2s), while the model becomes ready before the first tool call arrives.
>
> **⚠️ Split the load in two (Windows deadlock)**: importing `sentence_transformers` (torch, sklearn, …) can spawn child processes. On Windows, once the MCP stdio reader has a synchronous read pending on the stdin pipe, creating a child process blocks on that handle — the background load hangs forever inside the import, and the first tool call waits on the `get_model()` lock, so the whole server freezes. Therefore:
>
> 1. **Before `stdio_server()` starts**, import the library synchronously (`import_backend()`), with fd 1 temporarily pointed at stderr so stray output cannot reach the JSON-RPC channel. Measured ~10 s warm.
> 2. **After stdio starts**, construct the model (`SentenceTransformer(...)`, ~5 s warm; the first-run download also happens here) in the background, guarded by the lock below.
>
> Measured on Windows 11: `initialize` answered at 9.5 s, first `save_memory` at 15 s. Any code that spawns a process after stdio has started has the same hazard.
>
> **Thread safety**: the background load above can race with the "first tool call," so `get_model()` may be invoked from two threads at once. Protect the singleton with **double-checked locking** (`threading.Lock`).


Step 1 must complete before the server accepts tool calls. Steps 2, 3 and 4 are best-effort — an unreachable Redis, or one without RediSearch (step 3), does not stop the process but disables the tools until it is usable again (each tool call retries). **Step 4 must be backgrounded as noted above.**

### 3.10 Repair

The `repair_memory` tool in the Lite build is a **thin idempotent operation**: it calls `ensure_index()` again and **adds missing vectors**. There are no migration markers and no FTS rebuild — Redis records that exist are already indexed by the RediSearch side-channel, and expired records are simply gone.

**Re-embedding**: entries saved while the model was unavailable (§3.9 step 4) have no `embedding` field and are found by BM25 only. When the model is available, `repair_memory` `SCAN`s `mem:*` (skipping `mem:sha:*`), and for up to 200 hashes of the configured `owner_id` without `embedding` computes `embed(content)` (passage prefix) and writes the field with the conditional script `HSET_IF_EXISTS` (§3.3) — without changing the TTL. A record that expired between the `SCAN` and the write is skipped (the script returns 0) and is not counted in `reembedded`; a plain `HSET` would recreate it as a hash holding only `embedding`, with no TTL. If the model is unavailable it re-embeds nothing; the response keeps `"message": "index ensured"` and adds `"warning": "embedding_unavailable"` with the model's `detail` (§3.9 step 4).

**Rebuilding the index after re-embedding**: when at least one entry was re-embedded (`reembedded` of 1 or more), rebuild the index before answering: `FT.DROPINDEX n3mc_idx` (without `DD`: the records stay), then `FT.CREATE` through `ensure_index()`. Then wait until `indexing` in `FT.INFO` is 0, for at most 5 seconds (`REINDEX_WAIT_SECONDS`). When the vector dimension of the existing index differs from `embedding_dim` (`index_dim_mismatch`, §3.9), do not rebuild (records holding vectors of the old dimension are not indexed again; the user decides what to do). Why: writing `embedding` into a hash that the index covers makes RediSearch index the hash again, and the entry it replaces lowers the BM25 of that record's terms (the same mechanism as §3.6). The garbage collector does not run until many such documents have piled up. So records that the hooks saved while the model was loading become hard to find by keywords after the repair (measured: repairing 6 records takes the score from 3.46 to 1.32; it does not come back after 60 seconds, after calling the garbage collector, or after deleting the record and writing it again with one `HSET`; rebuilding the index brings back 3.46). While the index is being rebuilt (usually less than a second), a search may miss records not read yet. The hook searches right after the repair, so the repair waits for the reading to finish before it answers.

Return shape: `{"status": "ok", "message": "index ensured", "reembedded": N, "remaining": M}` (`remaining` = entries still without a vector after this call, counted while scanning; call again if > 0), or `{"status": "error", "message": "<detail>"}` on failure.

This is a deliberate simplification versus the Pro build (which runs FTS punctuation migration, vec model-version migration, and an unindexed-row repair loop). The Lite has nothing to migrate because the oldest record is at most 7 d old.

### 3.11 Verbatim Recall (Parent-Document + Chunks Pattern)

When a `save_memory` body exceeds `chunk_threshold` (default 400 chars), the server automatically:

1. Splits the body into sliding windows of `chunk_threshold` chars with `chunk_overlap` overlap (default 100). **Every window advances by at least one character**: the next window starts after the soft break, or at `end - overlap` after a hard cut, but never at or before the current start (`start = max(start + 1, …)`). §6 also rejects `chunk_overlap >= chunk_threshold`; this rule makes `chunk_text` safe even if called with such values. (Without it, a body without breaks loops forever when `chunk_overlap >= chunk_threshold`.) **Every character of the body is in at least one chunk**: when the last window would be shorter than 20 characters (`_MIN_CHUNK_CHARS`), it is not made a chunk of its own (so short a text gives a poor embedding) — its text is **appended to the previous chunk**, which may then be up to 19 characters longer than `chunk_threshold`. (Dropping such a tail after a soft break would leave the last few characters of a long body — e.g. `PIN: 4471-ZX.` on its own last line — in no chunk, so neither BM25 nor the vector search could find the document by them, although the parent holds them.)
2. Computes the embedding of every chunk, then (§3.8 (B)) takes the `docsha:<sha1(full_text)>` guard and writes `doc:<parent_id>` — the **full verbatim body** (no truncation; byte-for-byte after the two input rules of §3.13 — the outer `strip()` and code blocks → `[code omitted]`) — together with every chunk in **one Lua script** (`SAVE_WITH_GUARD`, together with the guard), setting each `mem:<chunk_id>`'s `parent_id` TAG field to the parent id. Per-chunk sha guards are skipped (the parent-level exact guard `docsha:` handles whole-document duplicates — see [§3.8 (B)](#38-duplicate-rejection-exact-only)).

`search_memory` integration:

- `hybrid_search` scores and ranks against the chunk index as usual and includes each chunk's `parent_id` in its result dicts.
- The dispatcher post-processes hits **before** lexical rerank: for each result whose `parent_id` is non-empty,
  - If the same `parent_id` has already been emitted → drop as duplicate (keep the highest-scoring hit).
  - First occurrence → `HGET doc:<parent_id>` to fetch the full body and substitute it into the result, replacing the id with the parent id.
- The subsequent lexical rerank (token-coverage + phrase bonus) therefore sees the **full verbatim body** for parent hits, not just the matched chunk — a query phrase that appears in a non-matching chunk of the same document still boosts the parent's rank correctly.
- A search writes nothing to the chunk, its parent or its siblings (§3.6), and **no TTL is reset** — not the chunk's, not the parent document's, not the sibling chunks' (§3.3). The parent and all its chunks are written with the same TTL by one script, so they expire together, 7 days after the save.
- Rendered output tags parent hits with `[doc×N]` (N = `chunk_count`) in the markdown.

`list_memories` integration:

- Issues a `*` (match-all) FT.SEARCH query; `owner_id` and `parent_id` are included in the RETURN fields. Python filters the result set to records whose `owner_id` matches and whose `parent_id` is an empty string (standalone memories only). The `-@parent_id:{*}` TAG filter is not used because UUID values in TAG queries cause parse errors in RediSearch (see §3.12).
- These are merged with parent docs fetched by `SCAN doc:*` (owner-filtered in Python) and sorted by timestamp desc.
- Parent rows render with a `[doc×N]` tag where N is `chunk_count`.

`delete_memory` integration:

- **Owner check**: if the record (or parent) belongs to another `owner_id`, return `{"status": "not_found", "id": ...}` and delete nothing — the same scope as `delete_memories_by_session`.
- If the id resolves to a `doc:<uuid>` key, the chunks to delete are the ids in its `chunk_ids` field. Only for a parent saved before `chunk_ids` existed, fall back to `FT.SEARCH @parent_id:{<id>}` and then to `SCAN mem:*` with a Python-side `parent_id` check (UUID hyphen issue — §3.12). The parent, `docsha:`, and all chunks are then deleted in a single pipeline.
- Otherwise the usual single-memory delete applies.

**Design invariants**:
- Parent rows are intentionally excluded from the RediSearch index (kept outside `PREFIX 1 mem:`). Ranking therefore always operates on chunk bodies, so a long parent body never distorts time-decay or BM25 norms.
- `stored_importance` lives on chunks, not parents. A parent is the "verbatim box" and carries no ranking state.
- As long as the parent is alive, a single chunk hit reconstructs the full body. The parent and all its chunks are written by one `SAVE_WITH_GUARD` script with the same TTL and are never refreshed (§3.3), so they expire together. Should the parent disappear before its chunks (for example, deleted by hand in Redis), orphaned chunks surface as their own short-text hits (a graceful degrade, not a regression).

**Use cases**: when the user wants to retrieve an exact original body later ("save this setting/spec/article so I can pull it verbatim"). For the split between this mode and fact-extraction, see [§1 "Large text handling (two modes)"](#1-vision).

### 3.12 UUID TAG Query Constraint & Python-side Owner Filtering

**Background**: RediSearch TAG field queries (`@field:{value}`) treat the hyphen character (`-`) as a special operator inside the `{...}` delimiters. Because every UUID (e.g. `041500aa-4b54-4f49-ab4c-82045865072c`) contains hyphens in every segment, injecting a UUID into a TAG query causes a parse error regardless of whether the hyphen is backslash-escaped (`\-`) or left bare. This behavior was confirmed on Redis Stack 7.x and affects both KNN hybrid queries and BM25 FT.SEARCH queries.

**Design decision**: Remove `owner_id` (and, where relevant, `parent_id`) from all FT.SEARCH query strings. Instead, include them as `RETURN` fields and filter in Python after the query returns.

**Affected methods and how each is handled**:

| Method | FT.SEARCH query | Python filtering |
|---|---|---|
| `_vector_search` | `*=>[KNN N @embedding $vec AS __dist]` — no owner filter; `owner_id` added to RETURN | Keep only records where `owner_id` matches |
| `_bm25_search` | `(@content_fts:(...) \| @content_ngram:(...))` — no owner filter; `owner_id` added to RETURN | Keep only records where `owner_id` matches |
| `list_memories` | `*` (match-all); `owner_id` and `parent_id` added to RETURN | Keep records where `owner_id` matches **and** `parent_id` is empty string |
| `delete_memory` (cascade) | None when the parent has `chunk_ids`. Only for an older parent without it: attempt `@parent_id:{<id>}` via FT.SEARCH; on parse error fall back to `SCAN mem:*` | Owner check on the record first; in the fallback path, compare `parent_id` field value in Python |

**Performance note**: Fetching globally and filtering in Python incurs extra network transfer when multiple owner IDs share the same Redis instance. The Lite build assumes a single-user, single-install deployment, so this is not a practical concern. **It is not only a cost when owners do share a Redis**: the vector and BM25 queries take the top candidates of **all** owners (`min(limit × 5, 100)` per query) before the owner filter, so when other owners' records fill those candidates, this owner's matching records are not returned at all. A larger limit does not remove this. Use one Redis per installation (§3.8). Should multi-tenant use arise, consider storing a separate hyphen-free derived field (e.g. `owner_id_tag = owner_id.replace("-", "")`) alongside the canonical `owner_id` and using that field for TAG queries.

**The TAG index schema is preserved**: The `owner_id` and `parent_id` TAG field declarations in §3.5 remain intact. If a future Redis Stack release resolves the UUID hyphen parse error, the Python-side filtering can be moved back into the FT.SEARCH queries without any schema migration.

> **⚠️ Implementation note (`doc.id` returns the full Redis key — double-prefix bugs are common)**: Under RESP2 (`protocol=2`), the **`doc.id` in `FT.SEARCH` results is always the full Redis key (`"mem:<uuid>"`)**, not the bare UUID stored in the HASH `id` field — even when `id` is listed in `RETURN_FIELDS`. Unaware of this, doing `MEM_PREFIX + doc.id` produces a **double-prefixed ghost key `"mem:mem:<uuid>"`**; `EXPIRE`/`HSET` then act on it and create a **TTL-less orphan key** (breaking the "TTL on every write" contract of §3.4).
>
> Fix: use a `_doc_bare_id(doc)` helper that strips the leading `mem:` exactly once to **normalize to the bare UUID**, and store the bare UUID in the row dict's `id`. Always build `MEM_PREFIX`-prefixed operations (`EXPIRE`, `HSET`, `DELETE`) from this bare UUID. The **impact is broad**, so audit every FT.SEARCH consumer:
> - `hybrid_search` after parent resolution: `row["id"]` is the bare parent UUID; keep the original chunk UUID in a separate field (`_chunk_id`) for the version order (§3.14 step 4).
> - `delete_by_session` **single-memory deletion** (`MEM_PREFIX + bare_id`)
> - `list_memories` **display ID** (unify the user-facing ID to the bare UUID)
> - `delete_memory` cascade (also normalize to bare UUID in the `@parent_id` SCAN fallback)
>
> Also note that **`SCAN mem:*` matches `mem:sha:*` (STRING type)** (`SCAN doc:*` does not match `docsha:*`). Exclude them by prefix before reading HASH fields, or catch the `WRONGTYPE` exception (otherwise `HGET` fails with `WRONGTYPE`).
>
> **Fetching `chunk_count` during parent resolution**: when folding a chunk hit into its parent, fetch not only `content` but also **`chunk_count` (and `chunk_ids` / `turn_id`)** from `doc:<pid>`, otherwise the `[doc×N]` tag in the results is always `[doc×0]` (fetching them in a single pipeline is efficient).

### 3.13 Encoding Safety

Two encoding-safety layers run before any tool body executes. They mirror the
Free build's defenses (`n3mc_hook.py` stream reconfigure + `core/processor.py`
`sanitize_surrogates`) so a Lite deployment offers the same baseline reliability
on Windows-Japanese hosts.

**(1) stdio UTF-8 reconfigure** — at module import time of `n3mc_mcp.server`
(and at module top of `n3mc_mcp.cli`, `n3mc_mcp.lite_hook` and
`n3mc_mcp.lite_stop_hook`, before the first `sys.stdin.read()` — Free's rule)
(before any other import that might touch stdout/stderr), each of `sys.stdin`,
`sys.stdout`, `sys.stderr` is switched to `encoding="utf-8"` if the stream
implements `reconfigure()` (Python 3.7+). On Windows-Japanese hosts the default
console code page is cp932, which would otherwise mangle every non-ASCII byte
on the MCP JSON-RPC channel. POSIX systems are already UTF-8 by default, so the
call is a safe no-op there. The `hasattr(stream, "reconfigure")` guard
additionally protects against environments that have replaced the streams
with bare file objects (test harnesses, embedded interpreters).

```python
for _stream_name in ("stdin", "stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
```

**(2) Lone-surrogate sanitization** — (also the whole hook JSON
right after parsing, the previous reply read from the transcript, and the
`--search` argument, as in Free §4.5) every `save_memory.content`,
`save_memory.agent_name`, `save_memory.session_id`, `save_memory.turn_id`
(a value without surrogates is unchanged) and `search_memory.query` is passed through
`sanitize_surrogates()` before any `.encode("utf-8")` call. Lone UTF-16 surrogate halves (`U+D800`–`U+DFFF`)
appear when Windows subprocess pipes deliver UTF-8 bytes that Python's decoder
maps with `errors="surrogateescape"`. They round-trip through `json.loads` but
raise `UnicodeEncodeError` at SHA1 / Redis HSET / embedding time. Without the
guard the entire write is silently lost (the dispatcher catches the
exception, returns a generic `Error: ...` response, and the caller's content
never reaches Redis).

```python
_LONE_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")

def sanitize_surrogates(text):
    if isinstance(text, str):
        return _LONE_SURROGATE_RE.sub("", text)
    if isinstance(text, list):
        return [sanitize_surrogates(x) for x in text]
    if isinstance(text, dict):
        return {k: sanitize_surrogates(v) for k, v in text.items()}
    return text
```

The function is recursive over `dict` / `list` so JSON payloads with surrogates
buried inside (e.g. multimodal tool-call audit blobs) are cleaned in one pass.
Non-string scalars (`None`, `int`, `bytes`) pass through unchanged.

**Degenerate input contract**: if `save_memory.content` consists *entirely* of
surrogates, sanitization collapses it to the empty string and the regular
empty-content rejection path applies — `{"status":"error","saved":false,
"reason":"empty content"}`. This is a deterministic failure mode; the caller
sees an explicit refusal rather than a silent encoding crash.

**Invisible-only input contract**: `save_memory` also rejects
content that has **no visible character** — every character is whitespace,
a control or format character (Unicode category `Cc` / `Cf`, e.g. `U+0000`,
`U+001B`, `U+200B`, `U+FEFF`), a separator (`Zs` / `Zl` / `Zp`), a
variation selector (`U+FE00`–`U+FE0F`, `U+E0100`–`U+E01EF`), or one
of the blank-looking letters `U+115F`, `U+1160`, `U+3164`, `U+FFA0` (Hangul
fillers) and `U+2800` (braille blank) — they have category `Lo` / `So` but
render as nothing. Combining marks on their own stay
"visible". The reply is
`{"status":"error","saved":false,"reason":"empty content (no visible
characters)"}`. The check is `processor.has_visible_text()`; it only decides
*whether* to save and never changes what is saved — content with at least one
visible character (e.g. `A\x00B`, a lone combining mark `U+309A`) is stored
verbatim as below. Whitespace-only input keeps the plain `empty content`
reason.

> **⚠️ Why**: `str.strip()` removes whitespace but
> not `U+0000` or `U+200B`, so without this check a payload such as `\x00` or a
> lone zero-width space would be saved as a memory that displays as nothing,
> cannot be told apart in `list_memories`, and only adds noise to search.

**What is NOT sanitized (intentionally)** — the following code points
**round-trip verbatim** through save and recall (consistent with the §3.11
parent-document verbatim contract). They are preserved for display fidelity,
graphical reversibility, variation-selector information, and backward
compatibility:

- **C0 control characters including `U+0000` (NUL)** — Redis HSET / RediSearch
  HASH are binary-safe, so strings containing NUL round-trip unchanged. Input
  like `A\x00B` is stored as 3 characters (it does not collapse into the
  empty-content rejection path). Content made **only** of such characters is
  rejected (invisible-only contract above).
- **Zero-width joiners and spacers** (`U+200B`, `U+200C`, `U+200D`, `U+FEFF`,
  …) — they may affect search-time tokenization (RediSearch behavior) but
  are kept in the stored body.
- **Variation selectors** (`U+E0100`–`U+E01EF`, `U+FE00`–`U+FE0F`) — glyph
  hints like `神󠄀` survive **verbatim** (including combinations with CJK
  Extension code points).
- **Combining diacritics** (`U+0300`–`U+036F`, `U+3099`–`U+309A`, …) — when
  input arrives in decomposed form, the stored body stays decomposed. NFKC
  normalization is applied **only** to the embedding input and the dedup
  hash key (§3.7 / §3.8), so search and dedup treat decomposed and
  precomposed forms as equivalent, while `list_memories` / `search_memory`
  responses respect the caller's input form.

In short: "the bytes you pass to `save_memory` come back exactly as written,
with only lone surrogates removed" — apart from one outer `strip()`: like
MCP Pro, `save_memory` strips leading and trailing whitespace (spaces, tabs,
newlines) once at the input boundary, so `' \nAAA\n '` is saved and returned
as `AAA`, and a body that differs from a saved one only in surrounding
whitespace is an exact duplicate of it. Everything inside the body is kept.
The second exception is code blocks (below). This minimal-sanitization contract is a
deliberate design choice that prevents silent transformations from breaking
the verbatim guarantee.

**Code blocks are replaced when saved**: right after the
`skip_code_blocks` check (§6), `save_memory` replaces every fenced code block
with `[code omitted]` — `purify(text)` = `re.sub(r"```[\s\S]*?(?:```|\Z)",
"[code omitted]", text)` (an unclosed fence runs to the end; inline backtick
spans stay). The replaced text is what is hashed for dedup, chunked, embedded,
indexed and stored. `search_memory`, `list_memories` and `recall_thread` still
apply `purify` to what they show, so records saved by 1.11.x or earlier (which
kept the code in Redis until their TTL ran out) look the same.

> **⚠️ Why**: code blocks are always shown as `[code omitted]`, so storing
> them would let no tool return the code; it would only take space, influence
> search, and make the "verbatim" promise read wrongly. N3MemoryCore remembers
> what was said and decided, not source code (the code belongs in the
> project's files). A word that appears only inside a code block does not find
> the record, and two bodies that differ only inside their code blocks are
> exact duplicates.

**Pre-1.2.0 mojibake recovery is intentionally NOT ported** from Free. That
routine retroactively rewrote rows that earlier Free builds had decoded
through cp932; Lite has no historical data to retrofit because every entry
ages out within `ttl_seconds` (default 7 days). Adding a recovery routine
would only run on data that the user already accepted as ephemeral.

### 3.14 Search Result Shaping

Do not simply rank every KNN candidate. With `multilingual-e5`, even unrelated records sit at cosine 0.80 or a little above to almost any query, so `search_memory` would return long lists of loosely related rows, and an updated version of a fact or document could rank below the old one (an older record has had more time to collect matching text around it). `search_memory` therefore shapes its candidates in this order:

1. **Time window (pre-filter)** — `since` / `until` are applied inside the KNN and BM25 queries (see [§4.3.1](#431-retrieval-extension-tools)), not after ranking.
2. **Vector floor** — drop vector candidates whose `cos_sim < vector_min_cos` (default `0.83`). A dropped row can still enter through BM25 (with `cos_sim = 0.0`). **0.83 was measured with `multilingual-e5-base` (at 0.85 the right record of a paraphrased question, at cosine 0.83–0.85, is often dropped; at 0.80 and below, unrelated rows increase sharply); re-measure it when `embedding_model` is changed.**
3. **Fusion score** — §3.6 formula, then parent-document resolution (§3.11), then lexical rerank (§3.6), then the `min_score` floor (§3.6) on `filter_score`. A parent document row keeps, in the internal value `_hit_texts`, the texts of that parent's chunks among this search's candidates, up to 3 in descending `score` (`DOC_HIT_CHUNKS`); the excerpt of §3.17 step 2 is made from them.
4. **Newest version first** (`version_order_enabled`, default `true`) — when the user re-makes a setting or a fact, both the old and the new version are stored (near-duplicates are not rejected, §3.8) and both come back.
   - For each result take a **representative embedding**: a standalone row uses its own `embedding`; a parent document uses the `embedding` of its first chunk (`chunk_ids[0]`). Skip rows whose representative text (the standalone `content`, or the first chunk's `content`) is shorter than `version_min_chars` (default `100`) — short rows are too similar to each other to tell versions from different facts.
   - Two results whose representative cosine is `>= version_sim_threshold` (default `0.98`) are versions of the same content; group them transitively.
   - Inside each group, re-order the rows newest first by `(timestamp_epoch, id)` (`id` is a UUIDv7, so rows saved in the same second are still ordered). **Every position keeps its score** — only the rows move, so the newest version inherits the group's best score. Mark **every row of a group of two or more** with `_version_group` (the group number, starting at 1) — also when the newest version was already on top and nothing moved, so the old versions survive the relative cut below. Nothing is deleted. Parent documents saved before `chunk_ids` existed have no representative and are not grouped.
   - 0.98 was measured with `multilingual-e5-base`: the same setting re-made → 1.0; settings with the same shape but different values → 0.88–0.91; different items inside one long reply → at most 0.95.
5. **Relative cut** — drop results whose **`filter_score`** is below `relative_min_score_ratio` (default `0.6`) × the highest `filter_score`, except rows marked `_version_group` (old versions stay visible next to the new one). `0.0` disables it. Step 4 moves rows while each position keeps its `score`; `filter_score` moves with the position in the same way.
   - **5a. Collapsing identical content** — results with exactly the same content are reduced to a single entry at the highest position. That entry keeps the **ranking values** of its position (`score`, `filter_score`, the raw `cos_sim` and `keyword_relevance`, `_version_group`; a ranking value the row at that position lacks is not carried) and takes **every other value** (`id`, `timestamp`, `timestamp_epoch`, `turn_id`, `session_id`, `agent_name`, `parent_id` and so on) from the **newest record** (the newer `(timestamp_epoch, id)`). Hook records are de-duplicated per exchange (§3.8), so the same message (such as "yes") saved in several exchanges becomes several records with the same text. Why: moving only some values gives a row whose `id` is the newer record while its `session_id` or `turn_id` is the older one's, so the source shown disagrees with the record looked up by `id`.
      - **The same question: an exchange that holds an answer represents it**: when the rows collapsed are user messages (rows starting with `[user`) whose text ends with a question mark, the values other than the ranking values are taken from an exchange that holds an answer, not simply from the newest record. A text ends with a question mark when its last character, after trailing white space, closing brackets and closing quotes, is `?` or `？` (`!?` and `?!` count too). The reply of an exchange is its `[claude` rows of the same `turn_id`, in saved order, role prefixes removed, joined with line breaks; it is cut into parts at runs of `。!！?？`, at line breaks and at an ASCII `.` followed by white space (the `.` of `1.5` does not cut). Each exchange gets a tier: **1** — there is a reply and it does not end with a question mark; **2** — it ends with a question mark, but an earlier part does not (an answer followed by a question, such as "120名です。ほかに確認しますか？"); **3** — there is no reply, or every part ends with a question mark (a counter-question, such as "どの件ですか？" or "本館ですか？\n別館ですか？"). The representative is the newest exchange of the lowest tier present; the ranking values stay those of the position. Other rows (requests, replies, notes) are collapsed to the newest record as before. A newer answer to the same question ("46" after "45") still wins, since both are tier 1. Why: when the newer exchange of the same question is only a counter-question, taking the newest record made the older exchange that holds the answer unreachable, and a short answer such as "45" does not reach the top rows on its own.
      - **A question without an answer is no basis**: when the search query (surrounding white space removed) is the same text as such a question (role prefix and surrounding white space removed), the question's exchanges of tier 3 are not used as a basis for an answer: their rows leave the normal rows (they can still come back as weak matches, step 6). A search for the question history ("what did I ask about …?") has a different text and is not affected. Do not fill the freed place with an unrelated exchange. Tier 2 exchanges stay: a counter-question with a preface or a line break cannot be told from an answer followed by a question by the sentence form alone, and this rule uses no word lists.
      - **Reading the replies**: one query for all the exchanges concerned, only for the candidates' own exchanges, in the same range as the search (its period and its owner). They are read only when two or more rows hold the same question or a row holds the query's own question. Keep the `turn_id` of every candidate before collapsing (after it, the older exchange cannot be found). No model and no word lists are used, only the stored rows; a short answer is never dropped for its length or for having few words in common with the query.
   - Then truncate the normal rows to `limit` — after step 5b, which checks every normal row.
   - **5b. Checking the asked words** (`grounding_check_enabled`, default `true`) — for a short fact question, do not offer as an answer a row that is only about the same topic and lacks what is asked ("猫の名前はモカ" for "猫の誕生日はいつ？"). Before truncating to `limit`, take the **asked words** of the question (`asked_terms`, below). When there are any, every normal row that meets none of the following leaves the normal rows; the normal rows left are then truncated to `limit`, so the next row that holds the answer takes the place of a row taken out. A row taken out that was among the first `limit` rows before this step goes to the front of the weak rows of step 6, in its original order (marked `_weak`; `score` and `filter_score` unchanged); the others are dropped. `false` skips this step (the rows are truncated to `limit` as they are).
     - Every asked word is in the row's text, and the row holds a value of the kind the question asks for (`asked_kind`, below) when it asks for one. The text has one leading role prefix (`[user] `, `[claude 1/2] `, ...) removed, is NFKC-normalized and lower-cased. An ASCII word is looked for as a string starting at a word start (not preceded by a lower-case ASCII letter or digit); a word that ends in `ing`, `ed`, `es` or `s` may also match without that ending (the first of these four that it ends with) when 3 or more characters are left (`nodes` matches `three node`, `node` matches `nodes`, `launching` matches `launch`, `owns` matches `owner`; `ip` does not match `ship`). Other words are looked for as substrings. The word `名前`, `name`, `called` or `named` is found when the text has a naming phrase: `という`, `って名`, `と呼`, `名前`, `名は`, `名を`, or the whole word `named`, `called`, `name` or `names` ("コロという柴犬" answers "犬の名前は？").
     - The row's `cos_sim` is at least `vector_min_cos` + 0.05 (0.88 by default): an answer in other words.
     - The words cannot be compared: the question has no CJK character (`_is_cjk`, §3.7) and CJK characters make up 0.3 or more of the text's letters (characters with `isalpha()` true) — an English question against a record written mostly in Japanese. Also, when the text has no CJK character at all, a word that contains a CJK character is not checked (it counts as present).
   - **Asked words** (`asked_terms(query)`): NFKC-normalize the question and strip it. When it is empty, contains a line break, or has a `。` anywhere but at the end, there are none (an empty list).
     - **A question with a CJK character**: none above 40 characters. In the text without trailing `？?!！。.` and whitespace, the first `とは`, `って` or `は` right after a kanji (`一`–`鿿`, `々`, `〆`, `ヶ`), katakana (`ァ`–`ヺ`, `ー`) or ASCII letter or digit is the **topic marker**. When an interrogative (`何`, `なに`, `なん`, `誰`, `だれ`, `いつ`, `どこ`, `いくら`, `いくつ`, `どう`, `どんな`, `どれ`, `どの`, `どちら`) follows the topic marker, or the question ends with `？` or `?`, take words from the part before the topic marker; otherwise the topic part is not used. Words are runs of kanji, runs of 2 or more katakana, strings that start with an ASCII letter or digit followed by letters, digits and `._+#=/-`, and runs of Hangul (`가`–`힯`). When the question ends with `？`, `?` or `か`, a run of kanji, katakana or ASCII letters after `何` (with at most one space between) is a word too (`泊` of `何泊`, `歳` of `何歳`; these `何…` are removed from the topic part before its words are taken). The topic words come first, then the words after `何`; words that are only `何`, `誰`, `方`, `事`, `物`, `時` or `人` are dropped. A bare noun phrase ("森下さんの電話番号") has no asked words: in a hook it cannot be told from a request such as "README の修正".
     - **Any other question**: none with 15 or more words, or when `.`, `!` or `?` is followed by whitespace and another sentence. When the text without trailing `?!.` starts with `what` or `which` (optionally followed by `is`, `are`, `was` or `were`), the noun phrase runs from there up to the word `do`, `does`, `did`, `is`, `are`, `was`, `were`, `has`, `have`, `can`, `should`, `will` or `would` (or to the end). When it starts with `how many` / `how much`, the noun phrase runs from there up to `do`, `does`, `did`, `is`, `are`, `was`, `were`, `has`, `have`, `can` or `will`. Case is ignored. When the first word of the noun phrase (words start with an ASCII letter or digit followed by letters, digits and `._+#=/-`) is `do`, `does`, `did`, `you`, `we`, `i`, `should`, `can`, `could`, `would`, `will`, `shall`, `if`, `about`, `happens`, `happened` or `else`, there are none ("What do you think about …" does not ask for a stored fact). Otherwise the words are those of the noun phrase without the function words `a`, `an`, `the`, `of`, `on`, `in`, `for`, `at`, `to`, `from`, `by`, `with`, `about`, `is`, `are`, `was`, `were`, `be`, `do`, `does`, `did`, `we`, `our`, `us`, `i`, `my`, `you`, `your`, `it`, `its`, `this`, `that`, `these`, `those`, `and`, `or`. When the text starts with `who`, `whom`, `where`, `when`, `how long`, `how often` or `how old` (case ignored), the words are taken from the rest: when its first word is `is`, `are`, `was`, `were`, `do`, `does`, `did`, `will`, `would`, `can`, `could`, `should`, `has`, `have`, `had`, `shall`, `may`, `might` or `must`, that word is dropped, and then: when the next word is `we`, `you`, `they`, `i`, `he`, `she` or `it`, that word and the one after it are dropped ("when will we upgrade numpy" → `numpy`; the subject and its verb are not what is asked); otherwise, after `do`, `does` or `did` with 2 or more words left, the last word is dropped (the verb, "how long does the CI pipeline take" → `CI`, `pipeline`); after `is`, `are`, `was` or `were` with 3 or more words left, a last word ending in `ed` or `en` is dropped (a participle, "where are the database backups stored" → `database`, `backups`). The words are what is left without the function words above and without `we`, `you`, `they`, `i`, `he`, `she`, `it`. With no auxiliary, the rest is used whole ("Who approved the marketing budget?" → `approved`, `marketing`, `budget`). Why: the noun phrase names the subject, and the verb of `who` names what is asked; a verb or participle in another form is often worded otherwise in the answer ("stored" for "copied"). `why` questions have none (an explanation rarely repeats the words of the question).
     - **A question with a CJK character, again**: when no topic marker is found, the question ends with `？` or `?` and the text without the trailing marks ends with `は`, the part before that `は` is the topic part (a topic marker after hiragana, "好きなおやつは？"). When the topic part ends in hiragana, the last piece of that hiragana run split at `の`, `な`, `を` and `が` is a word too when it has 2 or more characters (the head noun: "好きなおやつ" → `おやつ`); it comes after the other topic words.
     - **The kind of value asked for** (`asked_kind(query)`): on the NFKC-normalized, lower-cased question, the first that applies: `いつまで`, `何日間`, `何年間`, `何か月`, `何ヶ月`, `どのくらいの期間` or a start `how long` → **duration**; `頻度`, `何回` or a start `how often` → **frequency**; `いくつ`, `いくら` or a start `how many`, `how much` or `how old` → **amount**; `いつ`, `何時`, `何日`, `何月`, `何年` or a start `when` → **time**; otherwise none. The row must then hold: for an amount, a numeral (a digit, one of `一二三四五六七八九十百千万億`, or an English number word such as `three`, `dozen`); for a duration, a numeral followed by a unit of time (`秒`, `分`, `時間`, `日`, `週`, `か月`, `ヶ月`, `月`, `年`, `泊`, `second`, `minute`, `hour`, `day`, `week`, `month`, `year`, `night` and their short forms) or `forever`, `永久`, `無期限`, `ずっと`; for a frequency, `毎`, `ごと`, `おき`, `回`, `every`, `daily`, `weekly`, `monthly`, `once`, `twice`, `per`, `times` and the like, or a duration; for a time, a digit followed by `時`, `日`, `月`, `年`, `:` or `am`/`pm`/`st`/`nd`/`rd`/`th`, or a date word (`曜`, `今日`, `明日`, `来週`, `来月`, `来年`, `毎`, `朝`, `夜`, `午前`, `午後`, a season, `today`, `tomorrow`, `next`, `last`, a weekday or month name, `morning`, `evening`, `weekend`, `q1`–`q4` and the like). Why: a record about the subject that holds no such value ("ミカンの箱は玄関の棚にしまった" for "ミカンの箱はいくつ？", "backups are copied to S3" for "How long are backups retained?") does not answer the question even when every word is present.
     - Examples: "猫の誕生日はいつ？" → `猫`, `誕生日`. "北海道で何泊した？" → `泊`. "N3MC Pro のライセンスは？" → `N3MC`, `Pro`, `ライセンス`. "What is the IP address of the staging server?" → `IP`, `address`, `staging`, `server`. "How many nodes does the production API run on?" → `nodes`. "実家の犬の好きなおやつは？" → `実家`, `犬`, `好`, `おやつ`. "Who approved the marketing budget?" → `approved`, `marketing`, `budget`. "How long are database backups retained?" → `database`, `backups` (and a duration is asked for). "コミットお願いします", "README の修正", "何回もテストを流して", "What do you think about the logo?", "Why did the staging release break?" → none.
   - Why: with `multilingual-e5-base`, a question about another property of a subject and a record about that subject have a cosine as high as a question that the record answers (0.83–0.86). The floors and the relative cut cannot tell them apart, so the asked words are looked for in the text. A row taken out stays at the front of the weak rows, so when a record answers in other words, the LLM still reads it under the next heading. Ordinary hook messages (long text, requests) are not affected.
6. **Minimum-results fill with weak matches** — when the normal rows left after step 5b plus the rows step 5b moved to the weak rows are fewer than `min(min_results, limit)` (`limit` is the `search_memory` argument, or `search_result_limit`), add the shortfall from the candidates that **this search fetched but steps 2, 3 or 5 dropped**:
   - Weak candidates are: vector candidates dropped by `vector_min_cos` in step 2, **with their actual `cos_sim`** (not the `0.0` they get as BM25-only rows), and results dropped by `min_score` (step 3) or the relative cut (step 5). A row dropped in step 2 that also hit BM25 is one candidate with its actual `cos_sim` and its `keyword_relevance`. Their `filter_score` and `score` use the §3.6 formula with the same parent-document resolution (§3.11) and lexical rerank as normal rows. Candidates whose `filter_score` is below `1e-6` (no similarity and no keyword signal; the cosine distance of float32 vectors leaves about `1e-7` for orthogonal vectors, so do not compare with exactly `0`) are never added. The `since` / `until` window applies as for normal rows (weak candidates come from the same pre-filtered queries).
   - Take them in **descending `filter_score` plus the related-term bonus below** (a candidate without a bonus uses `filter_score` alone; ties: newer `(timestamp_epoch, id)` first). `score` is the `score=` shown, but it does not decide the order of weak matches. The bonus only orders the candidates: it is not added to `filter_score` or `score`, and the `1e-6` floor is checked on `filter_score` without it.
   - **Related-term bonus** (`weak_related_bonus`, default `0.025`; `0` disables it): among the first 3 of the normal rows after step 5a, take the rows that have a `turn_id`, only the first row per `turn_id` (the seed rows). With fewer than 2 seed exchanges there is no bonus. Contents and the question become sets of terms by these rules (`related_terms`): drop one leading role prefix (`[user] `, `[claude 1/2] `, ...), replace `[code omitted]` with a space and `casefold()`; in each `\w+` run, CJK runs (`[぀-ヿ㐀-鿿豈-﫿가-힯]`) become overlapping 2-character terms (a single CJK character is one term) and the other parts of 2 or more characters are one term each; terms of hiragana (and `ー`) only are dropped. A term that occurs in 2 or more seed exchanges and is not a term of the question is a **related term**. Over the N rows made of the normal rows after step 5a and the weak candidates that can be added (`filter_score` at least `1e-6`, not already a result; duplicates by the resolved `id` counted once), find the related terms each row holds; with df the number of rows holding a term, only terms with df ≤ N / 4 get IDF = log(1 + (N − df + 0.5) / (df + 0.5)). The bonus of a weak candidate is `weak_related_bonus` × the sum of the 2 highest IDFs of the related terms it holds. Only rows this search already fetched are used: no extra SQL, no model call. The earlier results and their order do not change. Why: when a fact was told over several exchanges (multi-session conversations), the exchange with the answer often lacks the question's words and falls below the floors; rare words that distinct top exchanges share point to the other exchanges of the same story.
   - **One row per parent document**, counted together with the rows already in the results: a weak candidate that resolves to a parent document already in the results (or already added as a weak row), or to the same standalone `id`, or whose content is exactly that of a row already shown (including the weak rows already added), is skipped and the next candidate is tried (the idea of step 5a).
   - The rows moved by step 5b come before the rows added here. They count as rows already in the results (also for the parent-document, `id` and content duplicate checks) and are among the seed rows of the related-term bonus (the first 3 of the normal rows after step 5a).
   - Stop when the total reaches `min(min_results, limit)` or the candidates run out. Mark every added row `_weak`. Weak rows always come after every normal row.
   - A search writes nothing to any row, normal or weak, and changes no row's TTL (§3.3 / §3.4 / §3.6).
   - `min_results: 0` disables this step. **An empty or whitespace-only query skips it** (no weak rows): the vector search still returns rows for an empty query (it embeds the empty string), and filling a list for a query with no content would only add noise.
   - Weak rows take no part in steps 4, 5 and 5a (they are not moved by version ordering and do not count toward the relative cut's top score).
7. **Nothing is written** (the normal rows were truncated to `limit` after step 5a): no `access_count` increment (§3.6), no `EXPIRE`, no guard write (a search changes no TTL, §3.3).

> **⚠️ Why `filter_score`**: the final score already contains `time_decay` (3-day half-life) and `b_session` (0.6 for another session). Judged on the final score, with equal relevance, a record about 2.2 days older than the top hit (0.5^(2.2/3) ≈ 0.6) and every record from another session would fall under the cut — and because the default `session_id` is a new UUID per server process, every record saved before the MCP server last restarted counts as another session. Example: with a fresh current-session record at cos 0.86 (score 0.602, cut 0.361), a 3-day-old same-session record at cos 0.95 (0.332) and 1-day-old other-session records at cos 0.99 (0.330) and 0.95 (0.317) would all be dropped. Lite is a 7-day working memory; one recent hit would hide everything older than two days.

> **Note: Why weak matches**: in a measurement with the real model (50 records, 26 questions, searched from another session) every question got **at most one** result (0.9 on average): recall@1 and recall@3 were both 22/26, so when the first hit was wrong the right record was never shown, and 2 of 26 questions got nothing. Filling up to 3 rows gives the LLM the next candidates under their own heading. **Cost**: every search can carry up to 3 more rows, mostly weakly related, and even an unrelated question always gets them. In Free (same corpus) the fill raised recall@3 from 23/26 to 24/26 and added about 2 weak rows per question. The heading, the `min_results` key and the instruction wording are shared with N3MC Free.

**Output format** (`search_memory` markdown):

```markdown
> ⚠️ N3MC notice: <only if a notice is pending, §6, or the embedding model is unavailable, §3.9>

_If several versions of the same content appear, the one with the newest `saved` time is the current one._

### [doc×3] [<id>] turn=<turn_id> score=0.812 saved=2026-11-13 10:34 (UTC+0900)
<content>

#### Possibly related (weak matches — may be unrelated)

### [<id>] turn=<turn_id> score=0.412 saved=2026-11-12 21:15 (UTC+0900)
<content>
```

- `saved=` is the stored UTC timestamp converted to the **server's local time** with its offset (`_fmt_saved`).
- The version sentence is printed once, above the first hit, whenever there is at least one hit.
- `turn=` is omitted when the row has no `turn_id`; `[doc×N]` only for parent documents.
- A parent document row turned into an excerpt by the size limit (§3.17) has the line `_(Excerpt of this …)_` after its heading, followed by lines `[…] <chunk text> […]` (§3.17 step 2).
- **Weak matches**: rows marked `_weak` are printed after every normal row, under `#### Possibly related (weak matches — may be unrelated)`, in the same `### …` form. The heading is printed only when there is at least one weak row.
- **No normal rows but weak rows**: print `_No memories found._` (the text of an empty result), then the weak-matches heading and rows. The version sentence is not printed in this case. With neither normal nor weak rows, the output stays `_No memories found._`.
- The same rendering is used inside the hook's `# Recalled Memory Context` block (§3.17, §12). Lite has **no** separate Q-A exchanges block (Free's `## Previous matching Q-A exchanges`): a hit is a record or a whole parent document, and the conversation around it is read with `recall_thread` / `--recall-thread`.

### 3.15 Resident Server

Everything in this section is taken from N3MC-Free §3 "Resident FastAPI Server", with Lite's names. The server runs Lite's core — the `Database` of §3.3–§3.14, the embedding model of §3.2 / §3.9, and the tool handlers of §4.3 — and nothing else holds the model.

**Why a resident server**: the hooks run as a new process on every message; loading the model there would cost 13–40 s per message (§3.9). If each MCP client started its own server process, each would load the model; one resident server loads it once for the hooks, the CLI and every MCP client.

- **Port**: `server_port` in `config.json`, default **`18524`**. The other N3MC products use 18520 (Free), 18521 (Pro), 18522 (PostgreSQL edition) and 18523 (Ollama edition), so Lite can run on the same PC as any of them (§14).
- **Bind address**: `bind_host` (default `127.0.0.1`). **Keep the default.** The server has no authentication; any other value exposes the memory to the network. If another value is configured, print a warning to stderr at startup.
- **Start**: `python -m n3mc_mcp.cli --run-server` (`run_server()`), started by `ensure_server` (below) from the CLI commands that use the server, the hooks and the MCP thin client. The PID file is created with an exclusive create (`open(path, "x")`) so that two processes checking at the same time do not both start a server.
- **Communication**: HTTP over TCP (`http://127.0.0.1:<server_port>`), JSON bodies, UTF-8. **Never through a proxy**: open every request with `urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=…)`, not `urllib.request.urlopen`. (As in Free: with `HTTP_PROXY` set and no `NO_PROXY` for `127.0.0.1`, every request would go to the proxy and the server would look down.)
- **Host header check**: every endpoint returns 403 unless the `Host` header is `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding from a web page could otherwise read the memory). The CLI and the thin client always send `Host: 127.0.0.1:<port>`; tests set the header explicitly (FastAPI's `TestClient` sends `testserver`).
- **Requests with an `Origin` header are refused (from Free v1.9.1)**: every endpoint returns 403 when the request carries an `Origin` header, whatever its value (`null` included). A browser adds `Origin` to the requests a web page sends to another site (`fetch`, a form POST); the server listens on `127.0.0.1` without authentication, so a page the user opens could send requests to it, and the `Host` check does not stop them (their `Host` is `127.0.0.1:<port>`). The hooks, the CLI and the thin client never send `Origin`, so the check never affects them. Check it in the same place as the `Host` header, before any endpoint runs.
- **Endpoints do not block each other**: every endpoint that touches Redis or the model is a plain `def` (FastAPI runs it in its thread pool), so `/health` keeps answering during a long save or `/repair`. Consequences for Lite's core: one `Database` per server process (redis-py's client and pool are thread-safe); `ensure_connected()` and the reconnect of §3.9 run under one `threading.Lock`; the notice list (`cfg["_notices"]` and the "already shown" set) is changed under a lock; `get_model()` keeps its double-checked lock (§3.9).
- **Timeouts (client side)**: `/health` and `/shutdown` 5 s; `/buffer`, `/search`, `/repair` 30 s (Free); `/tools/<name>` 300 s (a `save_memory` of a long document embeds hundreds of chunks on the CPU, and an MCP client waits for the tool result anyway). After asking a server to stop, wait until its port is free for at most 15 s, polling every 0.3 s; a process that must be ended is `terminate()`d, waited for 5 s, then `kill()`ed. `/shutdown` answers first and ends the process 0.3 s later. uvicorn runs with `log_level='error'`.

#### Server identity (`/health`)

`GET /health` returns `{"status": "ok", "root": "<absolute path of the data folder>", "code_version": "<16 hex chars>", "pid": 12345, "redis": "<host>:<port>/<db>"}`.

- `root`: the absolute data folder (`N3MC_DATA_DIR` or `~/.n3mc-workingmemory`), compared with `os.path.normcase(os.path.abspath(...))`.
- `code_version`: the first 16 hex characters of a SHA-256 over the contents of `app.py`, `tools.py`, `tooldefs.py`, `instructions.py`, `context.py`, `database.py`, `processor.py`, `config.py`, `paths.py` and `cli.py`, followed by the contents of `config.json` (the key-sorted `json.dumps(..., sort_keys=True)` when it parses as a JSON object, otherwise the raw bytes; nothing when the file is missing). Whitespace or key order alone does not change it. **Editing `config.json` therefore restarts the server on the next call**, which is how a changed setting takes effect. The server computes this value **once, when it starts, from the same `config.json` content that `load_config()` used — the bytes it parsed, or after its fill-in write the bytes it wrote — never from a second read of the file; this happens before it connects to Redis or loads the model, and `run_server` passes it to `create_app(..., code_version=...)`** (reading the file a second time, or computing the value later, would leave a window in which a change of `config.json` while the server starts gives a server that runs with the first contents but reports the hash of the second, so it is not replaced until the next change) — and `/health` keeps returning that value; recomputing it on every `/health` request would make a running server always match the files on disk, so it would never be replaced.
- `pid`: the server's process id.
- `redis`: the Redis the server uses (`redis_url` after the `N3MC_REDIS_URL` override of the **server's** environment, §3.3), without user name or password. **When `redis_url` cannot be parsed** (for example a port that is not a number), `redis_display` returns the fixed text `<unparseable redis_url>` and never any part of the input (returning the input would let a password reach `/health`, stderr, `notices.json` and `audit.log` through the `redis_url_mismatch` notice). Every message that names the Redis address uses `redis_display` or `_hostport`. The server inherits the environment of the process that started it (a hook, the CLI or an MCP entry), so `ensure_server` compares it with its own effective `redis_url`: when they differ, it uses the server anyway (the data folder is the same) and emits the notice `redis_url_mismatch` (`The N3MC Lite server uses Redis at <server's>, but this process is set to <own>. Put redis_url into <config.json path> instead of setting N3MC_REDIS_URL per application, then restart the server (it restarts after config.json changes).`). It never replaces the server for this alone: two applications with different settings would stop each other's server on every call. **Clearing it**: when our own server answers and its `redis` equals this process's effective `redis_url`, `ensure_server` clears `redis_url_mismatch` (`_clear_notice`). (Otherwise, after the setting is fixed, the notice would still be shown once a day for good.)

#### Server check and replacement (`ensure_server`)

`_health_decision(health)` returns one of `'ok'`, `'stale'`, `'foreign'`, `'legacy'`, `'none'`:

| Response | Verdict | Action |
|---|---|---|
| Same `root`, same `code_version` | Healthy | Use it |
| Same `root`, different `code_version` | Our own stale server | Stop it and start a new one |
| Different `root` | Another folder's server | **Do not stop it. Do not use it.** See "When the port belongs to another folder's server" |
| No `root` | Needs verification | Stop it only if psutil confirms it is our own server; otherwise treat it as another folder's server (`root` shown as `(unknown: the server did not report its folder)`) |
| No response | No server | See "PID file handling" |

- Run by: `--hook-submit`, `--save-claude-turn`, `--search`, `--buffer`, `--list`, `--recall-thread`, `--delete`, `--delete-session`, `--repair`, and the MCP thin client (§4.6). Not by `--init`, `--stop` or `--run-server`.
- **How to stop (`_stop_stale_server`)**: `POST /shutdown` with `{"root": "<our data folder>"}`. Only a server that does not know `/shutdown` is terminated, after psutil verification. **Never stop a process by the number in the PID file** (the number may have been reused).
- **psutil verification (`_is_own_server_process`)**: take the PID from `/health`'s `pid`, or from the process listening on the port (`psutil.net_connections`). It is "our own server" only if its command line contains both `n3mc_mcp.cli` and `--run-server`, and the data folder resolved from its `N3MC_DATA_DIR` environment variable (default `~/.n3mc-workingmemory`) equals ours. psutil missing, permission denied or anything not matching → "cannot verify": do not stop it; emit the notice `stale_server` ("Cannot stop the old N3MC Lite server. Another program may be using server_port <port>. Check server_port in config.json and restart manually."). If our own stale server (same `root`, different `code_version`) cannot be stopped, **check `/health` once more**: `ok` → use it (another process finished the replacement; when two processes replace the server at the same time, the later one's `/shutdown` fails); no answer → treat it as stopped and go on to "Starting the server". If the old server still answers, **do not use it**: this call goes on without a server (saves are direct saves, §3.16; search prints `_(memory search unavailable: an old N3MC Lite memory server could not be stopped)_`; the other tools return the backend error of §4.6). `code_version` includes the content of `config.json`, so the old server may use another `redis_url`; using it would keep writing records to the old Redis after `redis_url` was changed.
- **PID file handling**: when `/health` does not answer and the process of the PID-file number is verified to be this folder's server (it is starting), keep the PID file and poll `/health` for up to 60 s (every 0.5 s). Still starting after 60 s (the first start downloads the model): do not start another server, do not delete the PID file; this call goes on without the server (below). Otherwise (dead process, reused number) delete the PID file and start the server. If `import psutil` fails anyway, treat a PID-file process as "still starting" for 60 s after the file's modification time and as dead afterwards.
  - **The server moved to another port**: before waiting for a verified PID-file process, check whether it is listening on a port other than the current `server_port` (psutil, `LISTEN` connections of that PID). This happens when the user changed `server_port` while the server ran: `/health` on the new port never answers, so without this check the server would never restart (the CLI would wait 60 s on every call, the hooks would save without vectors for good). For each such port whose `/health` reports this folder's `root`, send `POST /shutdown` (`{"root": "<own data folder>"}`) to that port, wait until that port is free (15 s, as above), delete the PID file if it still holds that PID, and go on to "Starting the server" without waiting. A port whose `/health` does not answer or reports another `root` is left alone; the process is never ended by its PID-file number. A server that is still starting listens on no port, so the wait above applies. The check needs the server's own PID in the PID file, which the server writes itself (§13 "PID file"). The server's `Host` check uses the port it was started with (§4.5), so the old server still answers on its own port.
- Once a server we started answers, clear the notices `stale_server`, `port_conflict` and `server_start_failed`.

#### Starting the server (`_start_server`)

1. `subprocess.Popen([*python_cmd(), "-m", "n3mc_mcp.cli", "--run-server"], stdin=DEVNULL, stdout=DEVNULL, stderr=<server.log opened for append>, …)`; truncate `server.log` first when it is larger than 1 MB. Detached: on Windows `creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`, elsewhere `start_new_session=True`, so the server outlives the hook or MCP entry that started it. Except with an MCP client that puts its child in a Job Object that ends the whole process tree when closed (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` without breakaway): there the server may end together with the entry. Depending on the client and its `mcp` version, the server ends with the entry or keeps running after the entry closed (with `mcp` 1.27.0 on Windows 11 it keeps running). Both outcomes are correct. No memory is lost: the next call starts the server again, and saves in between are direct saves without vectors (§4.6). The `-m` form is required (package-relative imports); never start it by file path. Its stdout never reaches a hook's or the MCP entry's stdout. **The working folder is the data folder** (`cwd=<data folder>`: `N3MC_DATA_DIR` or `~/.n3mc-workingmemory`). The server runs for days, and on Windows a process's working folder can be neither deleted nor renamed, so do not use the folder of the hook or MCP entry that happened to start it (a user's work tree, for example). The exception is a source checkout run in place (this package's parent folder is the current folder, so `python_cmd()` leaves out `-P`; "Safe import path" below): the child can find the package only there, so use that folder. Nothing in the server depends on its working folder. Give the child the data folder as an absolute path in `N3MC_DATA_DIR` (a relative value set by the user would point to another folder from the new working folder).
2. Poll `/health` every 0.5 s for up to 60 s. If the child exits meanwhile (`proc.poll() is not None`), stop waiting at once.
3. On that early exit: emit `server_start_failed` ("The N3MC Lite memory server could not start (exit code <n>). See <server.log path> for the reason."), write the time to the marker file `server_start_failed` in the data folder, delete the PID file if it holds the child's PID, and go on without the server. If `Popen` itself raises, go on without the server (one stderr line).
   - **The server process records its own start failure too**: when `run_server` ends with an exception, or with `SystemExit` whose code is not 0 / `None` (uvicorn exits this way when it cannot bind the port), it emits `server_start_failed` ("The N3MC Lite memory server could not start (<exit code n \| ErrorType: message>). See <server.log path> for the reason.") and writes the marker itself before exiting; the exception is not swallowed. **Why**: the hooks call `ensure_server(cfg, max_wait=0)` and never see the child exit, so without this a server that cannot start would be started again on every hook, with no notice and no 5-minute pause, and the hook's answer would stay "still starting".
4. While the marker is younger than 5 minutes, do not try to start the server again; go straight to the no-server path. Delete the marker and clear the notice once a server answers.
5. A child still alive after 60 s is still starting: leave it running ("still starting" rule above).

#### Safe import path

`python -m <module>` puts the current folder first on `sys.path`. The hooks and the commands the rules file gives to Claude run in the folder the user has open in Claude Code. Without the two rules below, a file in that folder with the name of any module N3MC imports (for example `shlex.py` or `fastapi.py` in a repository the user has just cloned) is imported, and runs, inside N3MC.

**Rule 1 — entry modules drop the current folder.** Every module of the package that can be the program's entry — the ones that end with `if __name__ == "__main__":`; here `cli.py`, `lite_hook.py`, `lite_stop_hook.py`, `server.py` and `__main__.py` — has the following block as its **first statements**, right after the docstring and before any other import (in the hook modules, the UTF-8 block comes after it):

```python
import os as _os
import sys as _sys

if __name__ == "__main__":
    # Safe import path. Started as `python -m <package>.<module>`, Python has put the current folder
    # first on sys.path, so a file there named like a module imported below would run inside this
    # program. Drop that entry, unless this package itself lives in the current folder (a source
    # checkout run in place). Nothing else may be imported before this block.
    try:
        _cwd = _os.path.normcase(_os.path.abspath(_os.getcwd()))
        _pkg_parent = _os.path.normcase(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
        if _sys.path and _os.path.normcase(_os.path.abspath(_sys.path[0])) == _cwd and _pkg_parent != _cwd:
            del _sys.path[0]
    except Exception:  # noqa: BLE001
        pass
```

- It acts only when the module is the program (`python -m …`). Imported by a console script or by a test, it does nothing: a library must not change the `sys.path` of the program that imports it.
- `os` and `sys` are already loaded when the block runs, so importing them reads no file.
- The entry is kept when the package itself lives in the current folder (a source checkout run in place, not installed): without it the package could not be found.

**Rule 2 — children are started with `python_cmd()`.** `paths.py` has:

```python
def python_cmd():
    """The command that starts a child Python: [sys.executable], plus -P on Python 3.11 and later so
    that the child does not put the current folder on sys.path (see the safe-path block at the top of
    the entry modules). -P is left out when this package itself lives in the current folder (a source
    checkout run in place), because the child could then not find the package."""
    import sys
    cmd = [sys.executable]
    try:
        cwd = os.path.normcase(os.path.abspath(os.getcwd()))
        pkg_parent = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if sys.version_info >= (3, 11) and pkg_parent != cwd:
            cmd.append("-P")
    except Exception:  # noqa: BLE001
        pass
    return cmd
```

Every child Python process — the server of "Starting the server" above and the calls of the hook modules — is started as `[*python_cmd(), "-m", …]`, never as `[sys.executable, "-m", …]`. `-P` (Python 3.11) keeps Python from adding the current folder at all, which also covers a folder there that has the name of this package.

**What the rules do not cover**: a folder or file in the current folder with the name of this package itself (`n3mc_mcp`), when the program is entered by `python -m …` typed in that folder (the commands the rules file gives to Claude, and a hook registered in the `python -m` form). The block is never reached, because the other package is the one that is imported. On Python 3.10 the same holds for the children (there is no `-P`), and a `runpy.py` in that folder runs as well. Entering through the console scripts, or with `python -P -m …` on Python 3.11 and later, avoids it. (With `shlex.py` in the current folder, `python -m n3mc_mcp.cli` does not run that file with these rules; a folder `n3mc_mcp/` there still runs.)

#### `/shutdown`

`POST /shutdown` with `{"root": str}`: only when `root` equals the server's own data folder does it answer `{"status": "ok"}` and exit 0.3 s later (deleting the PID file if it holds its own PID: read it and close it first, then delete it, because Windows refuses to delete a file that is still open); otherwise 403. Tests replace `_request_shutdown` and the HTTP senders so nothing reaches a real server.

#### When the port belongs to another folder's server

`ensure_server` returns False, keeps that server's `root` in `_FOREIGN_SERVER_ROOT` and emits `port_conflict` ("Another N3MC server (<root>) is using port <port>. Give N3MC Lite its own server_port in <config.json path>."). Then, so that no record goes into another product's memory:

- Hook saves go to Redis directly without a vector (§3.16 "Direct save"); the MCP `save_memory` does the same (§4.6).
- Searches are not made: the hook and `--search` print `# Recalled Memory Context\nSource: N3MC Lite (7-day working memory)\n\n_(memory search unavailable: another N3MC folder's server is using port <port>)_\n`.
- `--repair`, `--list`, `--recall-thread`, `--delete`, `--delete-session` and the other MCP tools print or return the backend error of §4.6 "When the server is not available" with that reason.

#### Notices (`_notify`)

Notices that need human action and come from outside the server — `stale_server`, `port_conflict`, `server_start_failed`, `redis_unreachable` (§12), `save_failed` (§12), `rules_md_edited:<hash>` (§12), `redis_url_mismatch` ("Server identity" above) — go through Free's `_notify(key, message)`:

1. Print to stderr.
2. Append `{"ts", "hook": "notice", "key", "message"}` to `audit.log` (only once for the same key and message).
3. Keep it in `notices.json` in the data folder — one JSON object `{<key>: {"message": <text>, "last_shown": <epoch seconds or null>}}`, written through a temporary file and `os.replace` — and show it **once a day** per key (when `last_shown` is null or at least 86,400 s old; showing sets `last_shown`). When `last_shown` cannot be read as a number (a string, a broken value), treat it as not shown yet (null) and write the current time after showing it. Raising an exception would stop the search and the save of that message.
4. `_clear_notice(key)` removes it when the cause is gone.

**Where notices are shown** (`_take_notices()` of the server): the first successful search of either kind — the hook's or CLI's `/search`, or the MCP `search_memory` — shows Lite's in-process notices of §6 (`config_unreadable`, `config_type`, `shared_redis`, `config_refused`, `index_dim_mismatch`; once per server process, as in §6) followed by the `notices.json` notices that are due (once a day), as `> ⚠️ N3MC notice: <message>` lines. The degraded-model notice of §3.9 is added on every degraded search as before. The degraded-state placeholders of the hook and the CLI (§12) also print the due `notices.json` notices, right after the heading, because the server may be the thing that is broken.

In tests, `notices.json`, `audit.log`, the PID file, `server.log` and the marker always live in a temporary data folder.

### 3.16 Hook records: role prefixes and direct save

Hook saves go through `POST /buffer` (§4.5), which calls Lite's `save_memory` of §3.8 / §3.11 / §3.13 with two extra arguments, `role` (`"user"` or `"claude"`) and `written_at` (§12.6). **Every rule of `save_memory` applies unchanged** — lone-surrogate removal, the outer `strip()`, the empty and invisible-content checks, `skip_code_blocks`, `[code omitted]`, the chunk threshold, Lite's chunking (`chunk_threshold` 400 / `chunk_overlap` 100, §5 (7)), the parent document, exact-duplicate rejection with `mem:sha:` / `docsha:`, the guard taken with `SET NX`, one pipeline, and the TTL. `importance` is 1.0. The role prefix is added **after** `purify` and before the length decision, as follows (Free's `add_chunk_prefixes` format):

| Body after `strip()` and `purify` (`B`) | What is stored |
|---|---|
| `len(B) <= chunk_threshold` | One standalone record `mem:<id>` whose `content` is `[<role>] ` + `B`. |
| `len(B) > chunk_threshold` | `chunks = chunk_text(B, chunk_threshold, chunk_overlap)` (Lite's chunking on `B`, without the prefix). The parent document `doc:<id>` has `content` = `[<role>] ` + `B`. Chunk *i* of *N* has `content` = `[<role> i/N] ` + chunk *i*; when `chunk_text` returns one chunk (a body whose rest after the cut at a soft break is shorter than 20 characters; a body without soft breaks gives two chunks even when it is only slightly over the threshold, §3.11), it is `[<role>] ` + that chunk. |

- The length decision uses `B`, not the prefixed text, so a text takes the same path whether it comes from a hook or from MCP.
- The guards hash what is stored, **within the exchange** (below): `mem:sha:<turn_id>:<sha1(NFKC([<role>] B))>` for a standalone record, `docsha:<turn_id>:<sha1(NFKC([<role>] B))>` for a parent. They are taken with `SET NX` and carry the record's TTL, like Lite's guards. A hook save without a `turn_id` does not happen (§12 always has one). **Deleting these guards**: the deletes of §3.5 / `delete_memories_by_session` recompute the **candidate** guards from the stored record: `mem:sha:<sha1(NFKC(content))>` and, when the record has a `turn_id`, `mem:sha:<turn_id>:<sha1(NFKC(content))>` (a parent: the two `docsha:` keys). The `content` of a hook record is exactly `[<role>] B`. Each candidate is deleted, by one Lua script, only when `GET` of it equals the id of the deleted record (§3.5). Why: the stored `content` does not tell which guard its save used. A save without a role (the MCP `save_memory`) can also store a text that starts with `[user] ` and have a `turn_id`, and its guard is `mem:sha:<sha1>`. Guessing from the prefix, a delete misses that guard, and the same text is then `duplicate` until the guard expires. When MCP and a hook both save the same text with the same `turn_id`, each guard holds the id of its own record, so deleting one record keeps the other's guard and its TTL. The chunk embeddings are made from the prefixed chunk text (`"passage: " + content`), like any stored `content`.
- One space follows the closing bracket. The parent document is "verbatim" apart from this prefix.
- `agent_name` = `"claude-code"`, `session_id` = Claude Code's `session_id` from the hook input (empty → the server's default: `N3MC_SESSION_ID` of the server process, else a UUIDv4 the server makes when it starts), `turn_id` = the exchange's `turn_id` (§12).
- **The index text has no prefix**: `content_fts` and `content_ngram` of each record are built from `B` before the prefix (for a chunk, chunk *i*) (§3.7 "Index text").
- **The MCP `save_memory` has no `role`** and stores its text without a prefix (§3.8).
- **Hook saves: exact duplicates only within the same exchange.** For a hook save, the exact-duplicate check (§3.8) compares only with records of the same `turn_id`, as Free does, so **every message and reply is stored**: `ok` sent in two exchanges is stored twice, once in each. Inside one exchange the check still works: when the Stop hook and the transcript recovery of §12 both save the same reply under the same `turn_id`, the second save is answered `duplicate`. **The MCP `save_memory` keeps Lite's rule** (§3.8: exact duplicates across all records), because it has no `role` and stores its text without a prefix.
- **`skip_code_blocks: true` also applies to hook saves**: a message or reply containing a fence is answered `skipped_code` and not stored. The default is `false`, which stores it with `[code omitted]`.

**`/buffer` response**: the `save_memory` result dict of §4.3 as JSON (`saved`, `duplicate`, `skipped_code`, `expired` (§12.6), or `error` with its `reason`), HTTP 200; when Redis is unreachable, HTTP 503 with `{"status": "error", "saved": false, "reason": "<backend_hint>"}`.

**Direct save (without the server)**: when the server is not available (no answer, still starting, failed to start, another folder's server on the port, a timeout, or an HTTP error other than 503), the hook — and the MCP `save_memory` (§4.6) — saves directly to Redis from its own process: `Database(cfg).save_memory(..., role=…, embed=False)`. This is the same function with `embed=False`: it never imports `sentence_transformers` and never computes an embedding, so every record (standalone record or chunk) is written **without the `embedding` field**, exactly like a save while the model is unavailable (§3.9 step 4). Such records are found by BM25 at once and get their vector from Lite's repair (`repair_memory` / `/repair`, §3.10), which the hook calls on every message (§12). Before the direct save the process connects and runs `ensure_index()` as in §3.9 (it does not run `enforce_ephemeral()`; the server does that when it connects). When Redis is unreachable too, nothing is saved: `audit.log` already holds the text (§12), and the notice `redis_unreachable` is emitted. **Nothing is queued for resending.**

### 3.17 Context size limit

Lite's own rule (N3MC Free has no such limit). It has the same shape as the context size limit of N3MC Pro, fitted to Lite's result shape (Lite has no Q-A exchanges block, §3.14).

**Why**: Claude Code caps a hook's plain stdout at 10,000 characters; longer output is moved to a file and Claude sees only a 2,000-character preview (measured with N3MC Pro: with 20 results the block was over 10,000 characters for 45 % of 138 questions). Lite's hits can be whole parent documents, so a single hit can exceed the cap.

- **Where it applies**: the hook's `# Recalled Memory Context` block (`--hook-submit`) and the MCP `search_memory` result (it goes into the model's context too, and the limit of a tool result differs between clients). Both use `max_chars = context_max_chars` (§6, default 9,500, allowed 2,000–10,000). A manual `--search` is **not** limited. The degraded-state placeholders (§12) are not limited.
- **Rendering only**: the search itself runs on the full result before rendering; the limit removes text from the output only.
- **Size** (`context_size(text)`): the number of UTF-16 code units of the text (a character outside the BMP counts as 2), plus the number of line breaks (each line break counts as 2: a Windows pipe may deliver it as CR LF). The output fits when `context_size(output) + 2 <= max_chars`.
- **Parts** of the output, in order: the **head** (hook: `# Recalled Memory Context`, `Source: N3MC Lite (7-day working memory)`, `Search query: <query>` and an empty line; MCP: nothing), the **notices**, the **version sentence**, the **normal rows** (joined with `\n\n---\n\n`), the **weak part** (heading and weak rows), and the **trail** (MCP: `_NUDGE_AFTER_SEARCH`; hook: nothing). The parts other than the head and the trail are joined with `\n\n` exactly as in §3.14 / §5 (4).
- **Shortening**: render the full output first; when it fits, use it unchanged. Otherwise, in order, stopping as soon as it fits:
  1. Remove normal rows from the lowest-ranked one, one at a time, while more than 3 remain. After the last kept normal row add the part `_(N lower-ranked match(es) omitted to keep this block within the context limit.)_` (N = removed rows), joined with `\n\n` (not with `---`).
  2. **Excerpts of long parent documents**: put back every removed normal row, and replace each parent document row (normal and weak) by its excerpt where the excerpt is shorter. The excerpt is the heading line (`### [doc×N] [<parent_id>] …`, as in §3.14), then the line `_(Excerpt of this <n>-character document: the part(s) that matched this search, best first. The rest is left out to keep this block within the context limit. Full text: <how>.)_` (`<n>` is the number of characters of the parent's text, with `,` every three digits; `<how>` is `recall_thread / --recall-thread <turn_id>` when the row has a `turn_id`, else `the CLI --search with the same keywords (not limited)`), then one line `[…] <chunk text> […]` per chunk. The chunks are `_hit_texts` (§3.14 step 3: that parent's chunks among this search's candidates, up to 3 in descending `score`), in that order. The chunk text is the chunk without the role prefix the save put on it (`[user] `, `[claude 3/28] ` and so on, removed once from the start); the same text is shown once. The stored parent text is not changed. When it still does not fit, remove normal rows from the lowest-ranked one as in step 1 (while more than 3 remain). Why: one parent document can exceed the limit by itself; step 3 cuts from the start, so an answer near the end of the document would vanish from the output although the search ranked it first.
  3. Cut the text: take the output without the trail, and keep its longest prefix (trailing whitespace removed) for which prefix + `\n\n` + `_(cut here to keep this block within the context limit.)_` + trail fits. This is also how a long parent document among the kept rows is shortened.
- Notices and weak rows are never removed by step 1 (weak rows exist only when fewer than `min_results` rows passed, so the output is short then). The head and the trail are never removed.
- The rules file (§12) tells Claude that a manual `--search` with the same keywords shows what was left out; the MCP instructions are not changed for this.

---

## 4. MCP Protocol Surface

### 4.1 Transport

stdio. The server reads JSON-RPC lines from `stdin` and writes responses to `stdout`. Logs go to `stderr`. On Windows, `stdin`/`stdout`/`stderr` are reconfigured to UTF-8 at startup (see [§3.13](#313-encoding-safety) for the full encoding-safety contract, including lone-surrogate sanitization on every tool input).

"The server" in §4.1 and §4.2 is the MCP thin client `n3mc-workingmemory` (§4.6). It answers `initialize` and `tools/list` itself and forwards every `tools/call` to the resident server (§3.15, §4.5), which runs the tool handlers of §4.3. No new network port is opened: the MCP side is stdio only, and the resident server listens on `127.0.0.1` only.

### 4.2 `initialize` response

The server advertises:
- `protocolVersion` — **negotiated by the MCP SDK**: the version the client sent in `initialize` when the SDK supports it (`mcp` 1.27: `2024-11-05`, `2025-03-26`, `2025-06-18`, `2025-11-25`), otherwise the SDK's latest. Do not pin it in code. (A client that asks for `2025-06-18` gets `2025-06-18`.)
- `serverInfo: { name: "n3mc-workingmemory", version: <package __version__> }`
- `capabilities.tools` with `listChanged: false`
- `instructions:` — a multi-line string delivering behavioral guidance (see [§5](#5-behavioral-instructions-auto-save-strategy)). **The Lite instruction text explicitly tells the LLM that memory expires after 7 days.** (Rules 1 and 2 also say what a client that has the hooks' `# Recalled Memory Context` block does, §5 (1).)
- The thin client answers `initialize` within 2 seconds: it loads no model and does not wait for the resident server (§4.6).

> **⚠️ Implementation note (don't forget to set version / instructions)**: `serverInfo.version` and `instructions` can be **passed as `Server()` constructor arguments** (`Server(name, version=__version__, instructions=INSTRUCTIONS)`). Forget this and the version is easily empty and the instructions never advertised. Passing them to the constructor lets `create_initialization_options()` pick them up automatically. Depending on the MCP SDK version, also assigning `init_options.instructions` afterward makes it reliable.

### 4.3 Tools

Seven tools are exposed via `tools/list` (6 base tools + `recall_thread` from §4.3.1). N3MC MCP Pro 1.0.0 has five tools with partly the same names (`search_memory`, `save_memory`, `list_memories`, `delete_memory`, and `show_turn` instead of `recall_thread`); `delete_memories_by_session` and `repair_memory` are Lite-only (Pro keeps only the per-record `delete_memory` to minimize accidental-deletion risk on a persistent store):

| Name            | Inputs                                    | Behavior                                                              |
| --------------- | ----------------------------------------- | --------------------------------------------------------------------- |
| `search_memory` | `query: string, limit?: int, session_id?: string, since?: string, until?: string` (§4.3.1) | Hybrid (vector + BM25) search, time-decayed ranking with the stored importance and `b_session` match boost, lexical rerank. Chunk hits collapse to their parent document and render verbatim (see [§3.11](#311-verbatim-recall-parent-document--chunks-pattern)). Results are shaped and rendered as in [§3.14](#314-search-result-shaping) (vector floor, newest version first, relative cut, `saved=` times). **When fewer than `min_results` (default 3) rows pass the floors, the closest dropped rows are added under `#### Possibly related (weak matches — may be unrelated)`; the tool description tells the LLM: weak matches did not pass the relevance floors and are often unrelated — use one only when it is actually relevant to the question; if it is not, ignore it and do not mention it.** The `session_id` argument feeds the **same `b_session` ranking as Pro** (match=1.0 / mismatch=0.6 by default), surfacing memories saved with the same `session_id` above unrelated rows. When omitted, the server default (`N3MC_SESSION_ID` env var → per-process UUIDv4) is used as the effective session. Returns markdown. |
| `save_memory`   | `content: string, agent_name?: string, owner_id?: string, importance?: number, session_id?: string, turn_id?: string` (§4.3.1) | Body ≤ `chunk_threshold`: exact dedup only (§3.8), then HSET + EXPIRE. Returns `{"status": "saved", "saved": true, "id": "...", "ttl_seconds": ...}`. Body > `chunk_threshold`: persists a **parent document** (`doc:<id>`) verbatim and writes sliding-window chunks to `mem:<id>`; returns `{"status": "saved", "saved": true, "parent_id": "...", "chunks": N, "saved_count": N, "ids": [...], "ttl_seconds": ...}`. If `owner_id` is provided and does not match the server config, returns `{"status":"error","saved":false,"reason":"owner_id mismatch"}`. `importance` is clamped to 0.5–2.0 and feeds `stored_importance` in ranking; a value that is not a number — including `NaN` (e.g. the string `"nan"`) — returns `{"saved": false, "status": "error", "reason": "importance must be numeric (got <value>)"}` and nothing is saved (a `NaN` would otherwise pass the clamp and be stored as `2.0`, the highest importance). When `session_id` is omitted, the server default (`N3MC_SESSION_ID` env var, or a per-process UUIDv4) is stored as a write-time tag — used as the filter key for `delete_memories_by_session` AND as the match key for subsequent `search_memory` `b_session` boosting. |
| `list_memories` | `limit?: int (default 20)`                | Markdown listing that interleaves parent documents and standalone memories, newest first. A missing, empty or 0 `limit` is 20, and any other `limit` below 1 is treated as 1 (a negative value must not cut rows from the end of the list; §5 (4)). Parents are tagged `[doc×N]`; chunks are hidden (FT.SEARCH `*` fetch then Python filter on empty `parent_id` — see §3.12). **Pages through the index**: fetch newest first in pages of 200 (`LIMIT <offset> 200`, sorted by `timestamp_epoch` desc) and keep paging until `limit` standalone memories of this owner are collected or the index is exhausted. (One block of `max(limit × 5, 200)` rows is not enough: after a 260-chunk document the block holds only chunks, and a standalone memory saved just before it would not be listed.) |
| `delete_memory` | `id: string`                              | Only records of the configured `owner_id` (another owner's id → `{"status":"not_found","id":...}`). **The id may be given bare (`<uuid>`, as `search_memory` / `list_memories` print it) or with one leading `doc:` or `mem:` prefix; one such prefix is removed first (§3.12 bare-UUID rule), and the response's `id` is the bare UUID.** If the id is a parent (`doc:<uuid>` exists), cascade-deletes the parent, `docsha:`, and every chunk listed in its `chunk_ids` (§3.11). Otherwise `DEL mem:<uuid>`, and for a standalone record (no `parent_id`) also each candidate guard (`mem:sha:<sha1>` and, with a `turn_id`, `mem:sha:<turn_id>:<sha1>`, §3.16) whose value is this id, atomically (§3.5 "Delete semantics"). The success answer is `{"status": "deleted", "id": "<uuid>", "chunks_deleted": N}` for a parent and `{"status": "deleted", "id": "<uuid>"}` otherwise (as in 1.x). |
| `delete_memories_by_session` | `session_id: string`         | Bulk-delete every standalone memory, parent document, child chunk, and sha guard tied to the given `session_id`, scoped to the configured `owner_id`. Response: `{"status":"deleted", "session_id": ..., "documents_deleted": D, "chunks_deleted": C, "singles_deleted": S, "deleted": D+C+S}`. When nothing matches: `{"status":"not_found", "session_id": ..., "deleted": 0}` (a re-call is a safe no-op). **Irreversible — confirm `session_id` with the user before calling.** Lite-only (see [§10 Test 6](#10-self-evaluation-evidence-report)). |
| `repair_memory` | —                                         | `ensure_index()` and adding missing vectors (up to 200 per call); see [§3.10](#310-repair). |

**Where the tools run**: the handlers below run inside the resident server (`tools.py`, called by `POST /tools/<name>`, §4.5); the thin client returns their text unchanged (§4.6). Their arguments, behaviour and output texts are the same as in the 1.x versions (MCP server only), with one addition: the `search_memory` text is kept within `context_max_chars` (§3.17). The CLI of §13 calls the same handlers and prints the same text without the reminder.

All tool responses are a single `TextContent` element. `save_memory` / `delete_memory` / `delete_memories_by_session` / `repair_memory` return JSON strings; `search_memory` / `list_memories` return human-readable markdown. **Every response also ends with a short auto-save reminder** (separated by `\n\n---\n`) — the [§11](#11-save-guarantees-and-the-limit-of-the-mcp-protocol) nudge channel. **This includes every error response**: the `Error: …` text of §4.4 (an unreadable `since` / `until`, an unexpected exception, the backend error of `search_memory` / `list_memories` / `recall_thread`) and the JSON with `"status": "error"` (e.g. a non-numeric `importance`). The error text stays first, so the `Error: ` prefix of §4.4 is unchanged. Callers that machine-parse the JSON should use a streaming decoder (e.g. `json.JSONDecoder().raw_decode()`) that returns the first JSON document and ignores the trailing markdown nudge.

### 4.3.1 Retrieval Extension Tools

> Behavior of existing tools is unchanged. The following are **additive tools and additive arguments**. The Pro build adds further tools for entity indexing and lazy summarization (NOT shipped in this Lite build).

#### Additional arguments on `search_memory`

| Argument | Type | Behavior |
| --- | --- | --- |
| `since` | `string` (ISO 8601 date or datetime) | Restrict to entries saved at or after this timestamp. Date-only inputs are interpreted as `00:00:00`. |
| `until` | `string` (ISO 8601 date or datetime) | Restrict to entries saved at or before this timestamp. Date-only inputs are interpreted as `23:59:59.999999`. |

**Time zone**: a date-only value or a datetime without an offset is read in the **server's local time zone** — the same clock as `saved=` in the output ([§3.14](#314-search-result-shaping)) — and converted to epoch seconds. A value with an offset (`2026-11-13T09:00:00+09:00`, `…Z`) is used as given. `T` or a space may separate date and time.

**Unreadable values**: if `since` or `until` is given but cannot be parsed (`yesterday`, `2026/11/13`, `2026-13-01`) or cannot be converted to epoch seconds on this platform (`9999-12-31`, `1970-01-01`, `1969-12-31` in the local time zone on Windows: the conversion raises `OSError` or `OverflowError`, which count as unreadable), the search is not run and the response is a `TextContent` `Error: since must be an ISO 8601 date or datetime, e.g. 2026-11-13 or 2026-11-13T09:00:00+09:00 (got '<value>')` (`until` likewise). If `since` is later than `until`: `Error: since is later than until`. The §4.3 reminder follows either text. An empty string means "no bound".

> **⚠️ Why**: treating an unparsable value as "no filter" would make `since="yesterday"` return results from the whole store while the LLM answers as if they were filtered. Reading offset-less values as UTC while `saved=` shows local time would, on a UTC+9 host, make `since="2026-11-13"` drop what `saved=` shows as saved between 00:00 and 08:59 that day. Free follows the same rule.

Either bound may be specified alone. These do not alter the ranking formula. They are applied as **pre-filters inside both queries** — KNN: `@timestamp_epoch:[<since> <until>]=>[KNN N @embedding $vec AS __dist]`; BM25: `(<text query>) @timestamp_epoch:[<since> <until>]` (use `-inf` / `+inf` for an open bound). NUMERIC filters do not hit the UUID TAG problem of §3.12.

> **⚠️ Why a pre-filter**: KNN returns the globally nearest N rows first. Filtering by time *after* ranking would, when many rows outside the window are closer to the query, keep the in-range rows out of the candidate set, and `search_memory(since=...)` would return nothing.

#### New tool `recall_thread`

| Name | Inputs | Behavior |
| --- | --- | --- |
| `recall_thread` | `turn_id: string, session_id?: string, before?: int (default 2), after?: int (default 2)` | Returns markdown that interleaves the entry with the given `turn_id` plus the `before` preceding and `after` following entries **of the same session**, sorted ascending by save timestamp. **Only entries whose `session_id` equals the session of the turn are listed**: several sessions (two Claude Code windows, the desktop app) save into one Redis at the same time, and their entries interleave in time; a conversation of another session must not appear in the thread. **The session of the turn**: the `session_id` of the entries with this `turn_id` (when `session_id` is given, only entries of that session count). When they belong to more than one session and no `session_id` was given (an MCP client may reuse a `turn_id` such as `turn-1`), nothing is merged: return the JSON string `{"status": "ambiguous", "turn_id": ..., "session_ids": [<sorted>], "reason": "this turn_id is in several sessions; call recall_thread again with one of session_ids as session_id"}`. A `turn_id` of one session (the hooks always make a new UUID) behaves as without `session_id`. The Lite implementation scans all stored entries (parent documents, standalone memories, and chunks) sharing the same `turn_id` and returns them in chronological order. **A chunk whose parent document still exists is skipped** (the parent carries the full verbatim body, tagged `[doc×N]`); **a chunk whose parent is gone (an orphan, §3.11) is listed as its own entry with its chunk text** — the same graceful degrade as `search_memory` (skipping every chunk would make a turn whose parent has expired come back `not_found` while `search_memory` still shows its chunks). When nothing matches, returns the JSON string `{"status":"not_found","turn_id":...}`. |

**Operational rule**: The connected LLM SHOULD pass a hit's `turn_id` to `recall_thread` when the snippet returned by `search_memory` is insufficient to answer. End users do not need to invoke this tool directly.

> **⚠️ Implementation note (emit `turn_id` in the `search_memory` response)**: For the operational rule above to work, the LLM must be able to read the `turn_id` to pass to `recall_thread` from the `search_memory` results. Therefore **include each hit's `turn_id` in the `search_memory` markdown output** (omit when empty). In practice, add `turn_id` to the `RETURN_FIELDS` of `_vector_search` / `_bm25_search`; on parent resolution, fetch `turn_id` from `doc:<pid>` and put it on the row dict; and emit it in the final markdown as `turn=<turn_id>` in each hit's heading line ([§3.14](#314-search-result-shaping)). Without this, `recall_thread` is effectively uncallable (the spec's operational workflow does not close).

### 4.4 Error Handling

Tool exceptions are caught in the dispatch layer and returned as `TextContent` with a leading `"Error: "` prefix. The server never crashes the stdio loop due to a tool-level exception. Redis availability is checked on every call and lost connections are re-established automatically; while Redis is unreachable the dispatcher returns the backend error with the recovery hint instead of invoking the tool (see [§3.9](#39-startup-sequence--self-recovery) "Redis availability on every tool call"). An MCP client therefore shows the server as **connected** even while Redis is down — by design: the instructions and tools stay available, so the LLM can tell the user what to do (§5 rule 4).

The same holds while the resident server is not available: the thin client stays connected and answers each tool with the texts of §4.6 "When the server is not available". `isError` is never set; every error is the text of a normal result.

### 4.5 Resident Server Endpoints

All on `http://127.0.0.1:<server_port>`. Every endpoint returns 403 when the `Host` header is not local or the request carries an `Origin` header (§3.15). The `Host` check uses the `server_port` the server was started with, not the value `config.json` holds later (§3.15 "PID file handling"). Every endpoint except `/health` and `/shutdown` is a plain `def`.

| Method | Path | Used by | Body | Answer |
|---|---|---|---|---|
| `GET` | `/health` | `ensure_server` | — | `{"status": "ok", "root", "code_version", "pid", "redis"}` (§3.15) |
| `POST` | `/shutdown` | `_stop_stale_server` | `{"root": str}` | `{"status": "ok"}`, or 403 when `root` is not the server's (§3.15) |
| `POST` | `/buffer` | the hooks (`--hook-submit`, `--save-claude-turn`) | `{"content": str, "role": "user" \| "claude", "agent_name": str?, "session_id": str?, "turn_id": str?, "no_model_wait": bool?, "written_at": number?}` | The `save_memory` result dict (§3.16), HTTP 200. `no_model_wait: true` (the hooks always send it): do not wait for the model (§3.9); `written_at`: the time the TTL counts from (UNIX seconds, §12.6); Redis unreachable → 503 with `{"status": "error", "saved": false, "reason": "<hint>"}` |
| `POST` | `/search` | `--hook-submit`, `--search` | `{"query": str, "session_id": str?, "since": str?, "until": str?, "limit": int?, "max_chars": int?, "no_model_wait": bool?}` | `{"text": "<# Recalled Memory Context block>"}` (§12 "Search output"). `no_model_wait: true` (sent by `--hook-submit` only, never by `--search`): do not wait for the model (§3.9). The server tells the hook from `--search` by this field only, not by `max_chars`. `max_chars` given → the limit of §3.17; absent → no limit. Unreadable `since` / `until`, or `since` later than `until` → 400 with `{"detail": "<the Error: text of §4.3.1>"}`. Redis unreachable → 503 with `{"detail": "<hint>"}` |
| `POST` | `/repair` | `--hook-submit` | `{}` | The `repair_memory` result dict of §3.10 (one call: `ensure_index()` and up to 200 vectors; after any re-embedding, the index is rebuilt and the reading is awaited for at most 5 seconds). One repair at a time per server process: while one runs, another call answers at once with `{"status": "ok", "message": "repair already running", "reembedded": 0, "remaining": 0}`. Redis unreachable → 503 with `{"status": "error", "message": "<hint>"}` |
| `POST` | `/tools/{name}` | the MCP thin client (`nudge=1`), the CLI (`nudge=0`) | the tool's arguments as one JSON object (anything else is read as `{}`) | `{"text": "<the tool's result text>"}`, always HTTP 200 (errors are in the text, as in §4.3 / §4.4). The handler is the handler of §4.3, including the per-call `ensure_connected()` and the backend errors of §3.9, plus the size limit of §3.17 for `search_memory`. Query parameter `nudge` (default `1`): `0` leaves out the reminder of §5 (2) |

- **No other endpoints.** Free's `/list` is not needed (listing is the `list_memories` tool), and Free's Pro-only `/delete`, `/gc` and `/import` do not exist (deleting is the `delete_memory` / `delete_memories_by_session` tools; Redis expires records itself).
- An unknown `{name}` returns `{"text": "Error: unknown tool '<name>'" + _NUDGE_GENERIC}` (without the reminder when `nudge=0`).
- `nudge=0` exists because the reminders tell the model to call `save_memory`; in Claude Code the hooks save, so the CLI prints the tool's text without them.
- `/search` and `/tools/search_memory` both run Lite's `search_memory` (§3.14). `/search` wraps the rendered text in the hook's heading (§12); `/tools/search_memory` returns the tool's own text (§3.14).

### 4.6 MCP Thin Client

Its mechanics are those of the MCP entry of N3MC MCP Pro v1.0.0 §4.6; its tools, outputs and `isError` behaviour are Lite's own (§4.3, §4.4).

| Item | Value |
|---|---|
| Module | `n3mc_mcp/server.py` (`run()`; `__main__.py` calls it) |
| Commands | `n3mc-workingmemory`, aliases `n3mc-mcp-lite` and `n3memorycore-mcp-lite` |
| Transport | stdio only |
| Library | `mcp` 1.x (`>=1.0.0,<2.0.0`), the low-level `mcp.server.lowlevel.Server` and `mcp.server.stdio.stdio_server` |
| `serverInfo` | `name` = `n3mc-workingmemory`, `version` = `__version__` |
| Configuration | the same `config.json` and data folder as the server (`load_config()`, `N3MC_DATA_DIR`; §6, §7) — it needs `server_port`. **Read again at the start of every tool call**, and that reading is used for both `ensure_server` and the HTTP request: the entry runs for a whole client session, and with the settings read once at start a changed `server_port` would send every call to the old port. When the file cannot be read at that moment, the last readable settings stay in use (the settings the entry started with, if none was readable since): an unreadable read would bring a new temporary `owner_id` on every call |

1. **stdout belongs to MCP.** `run()` first reconfigures stdin / stdout / stderr to UTF-8 (§3.13 (1)). Nothing but MCP messages is written to stdout; warnings, `_notify` output and library messages go to stderr.
2. **No model, no Redis.** The module imports neither `sentence_transformers` nor `torch` (directly or through `processor.py`'s model code), and opens no Redis connection, except for the direct save below. `import_backend()` and the background model load of §3.9 are not run here. The compiled modules that the direct save loads (`psutil`, and `hiredis` when it is installed, which `redis` loads) are imported before `stdio_server()` starts: on Windows, importing a compiled module in a worker thread while stdio reads the stdin pipe can hang the entry (the same hazard as in §3.9). `redis` and `database.py` are pure Python and are imported at the direct save, not at the start: importing them takes about half a second, and `initialize` must come within 2 seconds. So the modules the thin client imports at the start (`tools.py` for the tool names and the reminders, `cli.py`) do not import `redis` at module level; `tools.py` imports it inside `ToolRunner.call`.
3. **Starting the server.** Right after start, `run()` calls `ensure_server(cfg)` once **in a background thread**, so `initialize` is answered at once (a server start can take up to 60 s, §3.15). `_start_server` sends the child's stdout to `DEVNULL` and stderr to `server.log`, so the child never writes into the MCP stream.
4. **`initialize` / `tools/list`** are answered locally: the instructions of §5 (1) and the seven Tool definitions of §5 (3) (`tooldefs.py`, shared with the server). They work without the server.
5. **Input check off**: register the handler with `server.call_tool(validate_input=False)`; when the installed `mcp` refuses that argument (`TypeError`), register it with `server.call_tool()`. Newer `mcp` 1.x versions check the arguments against the schema before the handler runs, which would replace Lite's own texts (for example the `importance must be numeric` JSON of §4.3) with the SDK's.
6. **Each `tools/call`**:
   1. Arguments that are not a JSON object are read as `{}`. An unknown tool name is answered locally with `Error: unknown tool '<name>'` + `_NUDGE_GENERIC` (no request).
   2. `search_memory` and `save_memory`: when `session_id` is missing or blank, set it to the entry's session — `N3MC_SESSION_ID` of this process, else one UUIDv4 made when this process started. **Why**: the default session is per MCP client process (as in the 1.x versions, where each client ran its own server); the resident server is shared by every client and outlives them, so the thin client sends its own default to keep that meaning (`b_session`, `delete_memories_by_session`).
   3. `save_memory`: when `agent_name` is missing or blank, set it to (1) the environment variable `N3MC_AGENT_NAME`, (2) otherwise the `clientInfo.name` the client sent in `initialize`, (3) otherwise leave it empty. Each value after `strip()`, used only when not empty.
   4. Run `ensure_server(cfg)` in a worker thread (`asyncio.to_thread`), so the stdio loop keeps reading. A server that stopped while the entry was running is started again here.
   5. `POST /tools/<name>?nudge=1` with the arguments; return `TextContent(type="text", text=<the answer's "text">)` **unchanged**.
   6. Any exception inside the handler gives `Error: <message>` + `_NUDGE_GENERIC` (the rule of §4.4) and one stderr line; the entry never exits because of a tool call.
7. **Ending.** When the application closes stdin, the entry exits. It never sends `/shutdown`: the server was started detached and the hooks use it too.

#### When the server is not available

"Not available" = `ensure_server` returned without a usable server (still starting after 60 s, the start failed or was skipped within 5 minutes of a failure, another folder's server holds the port, our own old server could not be stopped), or the `/tools` request failed (connection error, timeout, non-2xx answer). `<reason>` is one of `the memory server is still starting (the first start downloads the embedding model, ~1.1 GB)`, `the memory server could not start; see <server.log path>`, `another N3MC folder's server is using port <port>`, `an old N3MC Lite memory server could not be stopped`, or the request error.

| Tool | Answer |
|---|---|
| `save_memory` | **Direct save** of §3.16 (`role` none, `embed=False`), with the argument checks of §4.3 (`importance`, `owner_id`) done locally first. The result JSON is the `save_memory` result with `"warning": "embedding_unavailable"` and `"detail": "The N3MC Lite memory server was not available (<reason>), so this entry was saved without a vector. It is found by keywords now and gets its vector from repair_memory once the server runs."`, then `_NUDGE_AFTER_SAVE`. When Redis is unreachable too: the backend error JSON of §3.9 item 2 (`{"status": "error", "saved": false, "reason": "<backend_hint>"}`) + `_NUDGE_GENERIC` |
| `search_memory`, `list_memories`, `recall_thread` | `Error: memory backend unreachable. The N3MC Lite memory server is not available (<reason>). It is started automatically; retry in a minute.` + `_NUDGE_GENERIC` (the prefix of §3.9 item 2, so rule 4 of the instructions applies) |
| `delete_memory`, `delete_memories_by_session` | `{"status": "error", "reason": "The N3MC Lite memory server is not available (<reason>). Nothing was deleted; retry in a minute."}` + `_NUDGE_GENERIC` — **only when no request was sent** (no usable server after `ensure_server`, or the connection was refused). When the request was sent and no answer came back (timeout, connection reset after sending, non-2xx): `{"status": "unknown", "reason": "The request reached the N3MC Lite memory server but no answer came back (<reason>). The delete may have completed; check with list_memories or search_memory before deleting again."}` + `_NUDGE_GENERIC` ("Nothing was deleted" would be wrong when the delete has completed, and retrying `delete_memories_by_session` would also delete records added to that session meanwhile) |
| `repair_memory` | `{"status": "error", "message": "The N3MC Lite memory server is not available (<reason>). Retry in a minute."}` + `_NUDGE_GENERIC` |

**Why save directly**: a fact the model decided to save would otherwise be lost; the hooks do the same (§3.16), and Lite saves without vectors whenever the model is unavailable (§3.9). A direct save that races with a server save of the same text after a timeout is resolved by the `SET NX` guard (§3.8): one record.

#### Registering in other applications

See §8 "Claude Desktop". In Claude Code it is registered by the plugin `n3mc-workingmemory` or `claude mcp add` (§8 "Claude Code").

#### Limits of this design

- **In applications without hooks, saving is up to the model** (§11). The instructions and reminders ask it to save; full conversations are kept only in Claude Code.
- **The resident server must be able to run** (Python with the dependencies of §2). When it cannot start, searches return the error above and saves go in without vectors.
- **One installation for all clients.** The hooks, the CLI and the thin client must run the same code: a copy of another version has another `code_version`, and each would replace the other's server on every call (§3.15). Register the desktop app with the absolute path of the same scripts folder the hooks use, or — for plugin users — with the same `uvx --from n3memorycore-mcp-lite==2.3.4 …` form (§8). The plugin's `uvx` commands are pinned to the package version (§2), so the plugin and the desktop app run the same version as long as both use this release.

---

## 5. Behavioral Instructions (Auto-Save Strategy)

Because MCP has no equivalent of Claude Code's `UserPromptSubmit` / `Stop` hooks, the auto-save behavior is expressed as **natural-language instructions** returned in the `initialize` response. The connected LLM reads them as system guidance.

These instructions are for applications that use MCP (the Claude desktop app and others). Claude Code uses the hooks, MCP, or both (§8); with the hooks it gets its guidance from the rules file `.claude/rules/n3mc-lite-behavior.md` (§12). One text is sent to every client; it does not know whether the client has hooks, so rules 1 and 2 say what to do when the context already holds the block with the line `Source: N3MC Lite (7-day working memory)` (the Lite hooks put it there; the blocks of the N3MC Free and Pro hooks have no such line): search only when the block is not enough, and save only when the user asks. A client without the block follows the MCP behaviour (search every turn, save automatically). This matters when Claude Code uses the MCP entry and the hooks together (§8).

The instructions require the LLM to:

0. **Pro coexistence policy** — When `n3mc-longtermmemory` (N3MemoryCore Pro, persistent SQLite+sqlite-vec) is also registered in the same session, treat Lite as working memory (in-session progress notes, temporary debug state, disposable intermediate results) and Pro as the canonical long-term store (user profile / preferences, project specs, architecture decisions, world-building, API contracts, research summaries — anything worth keeping across sessions). When in doubt, prefer Pro. With Pro connected, the TTL warning (rule 7) is generally unnecessary — simply route long-lived content to Pro instead. Without Pro, this server is the sole store: accept all content and activate rule 7 when the user signals permanence. Do NOT double-save the same fact to both servers.

1. **Search first, then acknowledge when you recall** — (when the context already holds the block with the line `Source: N3MC Lite (7-day working memory)`, call `search_memory` only when that block is not enough; otherwise as follows) call `search_memory` at the start of every user turn with a concise query reflecting the user's intent. When the retrieved snippets actually shape the reply (i.e. you are recalling information saved in an earlier turn), open the reply with a short acknowledgment **in the user's language**, e.g. Japanese 「前回の回答がメモリに保存されています。」 or English "Pulling this from earlier memory in this session." **If no relevant memory was found, or if retrieval did not influence the answer, do not announce anything.** Never announce the mere act of searching — only the act of recalling.
2. **Save every substantive exchange — automatic, no permission asked** — (when the context holds the block with the line `Source: N3MC Lite (7-day working memory)`, every message and reply is already saved by the hooks: do not call `save_memory` on every turn, only when the user asks to remember something; otherwise as follows) saving is silent and automatic. The user should NEVER have to say "save this" or "remember that"; the LLM saves by default and does NOT ask for confirmation. After each meaningful turn, call `save_memory` to persist (a) the user's paraphrased intent, (b) **the LLM's own substantive output** — decisions, plans, and especially any creative or generated content the user may refer back to later: world-building, character settings, design sketches, code architecture, research summaries, outlines (if more than a sentence or two of work went into producing it, save it), and (c) key facts, preferences, and unresolved questions. One `save_memory` call per distinct fact, 50–200 chars each (long content → rule 3). Exact duplicates are auto-rejected server-side, so err on the side of saving more. Near-duplicates are **not** rejected: an updated fact or a re-made document is saved as a new entry, and `search_memory` shows the newest version first. **Note**: the Lite text explicitly reminds the LLM that entries vanish after 7 d — it is a rolling scratchpad, not a permanent archive.
3. **Long content — save the full body in one call (verbatim recall)** — when the turn produces OR receives a long body the user may want back verbatim — a user-pasted spec / article / log (code blocks are stored as `[code omitted]`, §3.13), **OR a long creative setting / world / character sheet / design doc the LLM just generated** — pass the FULL text to a single `save_memory` call. The server automatically creates a parent document + chunks, indexes chunks for search, and returns the full parent body on recall (see [§3.11](#311-verbatim-recall-parent-document--chunks-pattern)). Rough threshold: **> ~400 chars → save as one full-body call**. Shorter summarizable content → rule 2 (multiple short facts). Do NOT split a long verbatim-worthy body into many short summaries — that destroys recall fidelity.
4. **Handle tool errors visibly — never generate long content blind** — if `search_memory` / `save_memory` returns a server error (Redis unreachable, connection refused, timeout, "start Redis Stack" hint, etc.), **STOP and surface the failure to the user in their language BEFORE generating any long creative or spec content**. Rationale: with the backend down, every subsequent `save_memory` also fails silently, so a long setting / design doc / code architecture produced during the outage is lost the moment the session closes — and the user will not realize the memory layer was broken until recall fails. Required behavior: (a) announce the failure succinctly (e.g. "Memory backend is unreachable — save/search are offline right now"), (b) relay the recovery hint the tool returned (e.g. `docker run -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest`), (c) ask whether to proceed without memory (so the user knows this session will not persist) or to pause until the backend is restored. Short factual replies may proceed, but must still mention the error once so the user knows saves are failing.
5. **Skip noise** — do not save greetings, clarifying questions, or mechanical acknowledgements.
6. **Respect explicit requests** — honor "don't save this" and "forget that" (use `delete_memory`).
7. **Inform the user about the 7-day TTL when they expect permanence** — the TTL is visible to the LLM (this INSTRUCTIONS block, the `search_memory` tool description, and the `ttl_seconds` field on every `save_memory` response) but is **invisible to the human user**. Default behavior remains silent auto-save (rule 2) — do NOT mention TTL on every save. However, when the user's message signals an expectation of long-term retention — explicit permanence phrases ("remember this forever", "don't forget", "save permanently", 「ずっと覚えておいて」「永続的に保存して」), a long setting / spec / code dump / world-building / character sheet the user obviously invested in, or a reference back to content saved more than ~5 days ago — add ONE short sentence in the user's language reminding them that Lite memories auto-expire 7 days after save, noting that the **Pro build (sqlite-vec backed)** offers persistence, and suggesting external backup otherwise. Save anyway; do not ask permission. Emit the reminder ONCE per distinct long-term signal, not once per turn and not once per save. Rationale: without this rule, the LLM silently persists content that the user believes is permanent, and the user only discovers the loss when recall fails mid-project.
8. **Respect the `skip_code_blocks` server policy** — when `save_memory` returns `{"status": "skipped_code", "saved": false}`, the server is configured to reject any payload containing a triple-backtick fence (see [§6](#6-configuration)). This mirrors the FastAPI-era N3MemoryCore's code-exclusion behavior for users who intentionally keep code out of memory. With the default `false` the body is saved with its code blocks as `[code omitted]` (§3.13), and the INSTRUCTIONS text says so. Do NOT retry the same payload; either save a prose description of what the code does, or skip saving for that turn. Do not announce the skip unless the user explicitly asks why a previous save did not stick.

9. **Bulk cleanup via `delete_memories_by_session`** — Use this to wind down a finished project or remove test-run noise before TTL expiry, keeping search results clean. The operation is **irreversible** — confirm the `session_id` with the user before calling.

10. **Thread context retrieval — `recall_thread` (§4.3.1)** — When a `search_memory` hit snippet lacks enough context to be actionable, pass the hit's `turn_id` to `recall_thread` to retrieve the surrounding conversation thread in chronological order. When saving memories, tag all `save_memory` calls within a turn with the same `turn_id` argument to enable future thread recall (any stable string works: short UUID, timestamp, `"turn-N"`, etc.). End users do not need to invoke this tool directly — it is an internal enrichment tool the LLM uses proactively.

11. **Versions and notices** — when several versions of the same content appear in `search_memory` results, the one with the newest `saved=` time is the current one; answer from it (mention the change if it matters). If a result starts with `> ⚠️ N3MC notice:`, tell the user what it says in their language (e.g. an unreadable `config.json`).

12. **Weak matches** — records under `#### Possibly related (weak matches — may be unrelated)` did not pass the relevance floors and are added only so that a search is never empty. Use one only when it is actually relevant to the question; if it is not, ignore it and do not mention it (do not say that unrelated memories were found).

The full text is in [`n3mc_mcp/instructions.py`](./n3mc_mcp/instructions.py).

### Exact texts and rules

Everything below is part of the specification. **Where a summary above differs from a text below, the text below is the one to implement** (for example, rule 8 of the delivered instructions is the `session_id` rule; `skip_code_blocks` is a note inside rule 2).

**(1) The instructions returned at `initialize` — `INSTRUCTIONS` in `n3mc_mcp/instructions.py`.** Exactly this text, followed by one line feed. Do not rephrase, reorder or translate it.

`````text
N3MemoryCore — Lite (Ephemeral Memory)

This MCP server gives you hybrid-search memory (vector + BM25) backed by
Redis Stack. It is the free *Lite* build of N3MemoryCore: every entry
expires 7 days after it was saved. Treat it as a short-lived scratchpad,
not a long-term store.

BEHAVIORAL RULES
================

0. ROLE WHEN PRO IS ALSO CONNECTED (coexistence policy)
   If a persistent N3MemoryCore memory is also registered as an MCP server
   in the same session — `n3mc-pro` (N3MC MCP Pro), `n3mc-pg` (its
   PostgreSQL edition) or `n3mc-longtermmemory` (the earlier MCP Pro) —
   treat the two servers as complementary, not redundant:

   - THIS SERVER (Lite, ephemeral) is the working-memory / scratchpad.
     Route here: in-session progress notes, temporary debugging state,
     throwaway intermediate results, transient task context — anything
     that will be irrelevant next week.

   - PRO is the canonical long-term store. Route THERE (not here):
     user profile / preferences, project specs and architecture decisions,
     world-building / character settings / design artifacts, API contracts,
     research summaries, outlines, and anything the user wants retained
     across sessions.

   - When in doubt, prefer Pro. "Painful if lost" > "fine if it vanishes".
   - Search order at the start of a turn: Pro first, then Lite.
   - Do NOT double-save the same fact to both servers.
   - When Pro is connected, the TTL warning (rule 7 below) is generally
     unnecessary — just route long-term content to Pro instead.

   If Pro is NOT connected, this server is the sole memory store. Accept
   all content, and emit the TTL warning (rule 7) when the user signals
   an expectation of permanence.

1. SEARCH FIRST, THEN ACKNOWLEDGE WHEN YOU USE MEMORY
   HOOK CLIENTS: if your context already contains a block with the line
   "Source: N3MC Lite (7-day working memory)" (the N3MC Lite hooks of
   Claude Code put it there), the memory was already searched for this
   message. Call `search_memory` only when that block is not enough. A
   "# Recalled Memory Context" block without that line comes from
   another product and does not count.

   Otherwise, at the start of every user turn, call `search_memory` with a
   concise representation of the user's intent (key nouns + verbs). Use the
   returned snippets as context when formulating your answer.

   When your answer actually draws on retrieved memories (i.e. you are
   recalling or reusing information that was saved in an earlier turn),
   OPEN the reply with a short acknowledgment IN THE USER'S LANGUAGE.
   Examples:
   - Japanese: 「前回の回答がメモリに保存されています。」
                「以前の会話から該当情報を取り出しました。」
   - English:  "Pulling this from earlier memory in this session."
                "Recalling the setting you saved earlier."

   If `search_memory` returned nothing relevant, or you did not actually
   use the retrieved content, proceed normally with no announcement.
   Do not announce the mere act of searching — only the act of recalling.

2. SAVE AFTER EVERY SUBSTANTIVE EXCHANGE — AUTOMATIC, NO PERMISSION ASKED
   HOOK CLIENTS: if your context contains the block with the line
   "Source: N3MC Lite (7-day working memory)", every message and reply
   is already saved by the hooks. Do NOT call `save_memory` on every
   turn; call it only when the user asks you to remember something.

   Without that block, saving is silent and automatic. The user should
   NEVER have to say "save this" or "remember that" — you save by default.
   Do NOT ask the user whether to save. Do NOT wait for the user to
   confirm. Just save.

   After every meaningful turn, call `save_memory` to persist:
   (a) The user's intent / question (short paraphrase, not verbatim).
   (b) YOUR OWN substantive output — decisions, plans, answers, and
       especially any creative or generated content the user may refer
       back to later: world-building, character settings, design sketches,
       code architecture, research summaries, outlines, etc. If you
       invested more than a sentence or two producing it, save it.
   (c) Key facts, preferences, and unresolved questions.
   Use one `save_memory` call per distinct fact (~50-200 chars each).
   Long content goes to rule 3.
   Exact duplicates are auto-rejected server-side, so err on the side of
   saving more. Near-duplicates are NOT rejected: an updated fact or a
   re-made document is saved as a new entry, and `search_memory` shows the
   newest version first.
   NOTE: Lite memories expire 7 days after they are saved — this is a
   rolling scratchpad, not a permanent archive.

   Routing reminder: if Pro is also connected, long-lived content goes to
   Pro, not here. See rule 0.

   NOTE ON CODE BLOCKS: If the server config has `skip_code_blocks: true`,
   any content containing a triple-backtick fence (```) is rejected with
   `status: "skipped_code"`. The default is `false`: the content is saved
   with each code block replaced by [code omitted] — the code itself is
   never kept or returned (it belongs in the project files). If
   you see `skipped_code` come back, do NOT retry with the same payload —
   the user has opted out of code saving on purpose; save a prose
   description of what the code does instead. Do not announce the skip
   unless the user explicitly asks why a previous save did not stick.

3. LONG CONTENT — SAVE VERBATIM IN ONE CALL
   When the turn produces OR receives a long body (> ~400 chars) the user
   may want back verbatim — a pasted spec / article / log, or a long
   creative setting you just generated — pass the FULL text to a SINGLE
   `save_memory` call. The server creates a parent-document + chunks
   automatically and returns the full body on recall. Do NOT split long
   verbatim-worthy content into many short summaries.

   If Pro is connected, long verbatim content that the user may want
   months later belongs in Pro, not here.

4. TOOL-ERROR HANDLING — NEVER GENERATE LONG CONTENT BLIND
   If `search_memory` or `save_memory` returns a server error (Redis
   unreachable, timeout, "start Redis Stack" hint, etc.), STOP and
   announce the failure to the user in their language BEFORE generating
   any long creative or spec content. Otherwise every subsequent
   `save_memory` fails silently and the user loses their work when the
   session closes.

   Required on error:
   - Surface the error succinctly.
   - Relay the recovery hint the tool returned (e.g. the docker run command).
   - Ask whether to proceed WITHOUT memory or pause until backend is restored.

   Short factual replies may proceed, but still mention the error once.

5. SKIP NOISE
   Do not save greetings, confirmations, or purely mechanical acknowledgments.

6. RESPECT EXPLICIT REQUESTS
   If the user says "don't save this" or "forget that", call `delete_memory`
   and do not persist that content.

7. INFORM THE USER ABOUT THE 7-DAY TTL WHEN THEY EXPECT PERMANENCE
   The Lite build's 7-day TTL is visible to you (this instructions block,
   the `search_memory` description, and the `ttl_seconds` field in every
   `save_memory` response) but the USER does not see any of that. By
   default, silent auto-save (rule 2) is correct — do NOT mention TTL on
   every save. However, when the user's message signals an expectation of
   long-term retention, add ONE short sentence reminding them that Lite
   memories expire 7 days after they were saved, and suggest backing up
   externally if they want permanence. Do NOT ask permission to save;
   save anyway, then mention the TTL.

   IF PRO IS CONNECTED: prefer routing the long-term content to Pro
   (see rule 0) rather than emitting this warning. The warning is
   primarily for sessions where Lite is the only memory backend.

   Signals that warrant the reminder (examples, non-exhaustive):
   - Explicit permanence words: "remember this forever", "don't forget",
     "save this permanently", "keep this for next time", "次回も覚えていて",
     「ずっと覚えておいて」「永続的に保存して」「絶対忘れないで」
   - Pasting or generating a long setting / spec / world-
     building / character sheet that the user obviously invested time in.
   - The user referring back to content they saved more than ~5 days ago,
     where there is a real risk of imminent TTL expiry.

   Phrase the reminder in the USER'S LANGUAGE. Examples:
   - Japanese: 「なお、Lite 版のメモリは保存から7日で自動削除されます。
               永続保存が必要な場合は Pro 版（sqlite-vec バックエンド）を、
               もしくは外部バックアップをご検討ください。」
   - English:  "Note: Lite memories auto-expire 7 days after they're saved.
                For permanent storage, use the Pro build (sqlite-vec backed)
                or back it up externally."

   Emit the reminder ONCE per distinct long-term signal — not once per
   turn, not once per save. Do not repeat it if the same user has already
   been warned in the current conversation.

8. SESSION_ID AS PROJECT / TASK GROUPING KEY
   Both save_memory and search_memory accept an optional `session_id`
   argument. When multiple AI agents collaborate on the same project or
   task, they SHOULD pass the same `session_id` string (e.g.
   `"proj-alpha"`, `"task-refactor-auth"`) on every call.

   Effect in Lite (same contract as Pro): rows whose stored session_id
   matches the request's effective session get a ranking boost
   (b_session_match=1.0); non-matching rows are dampened
   (b_session_mismatch=0.6). Passing a consistent session_id therefore
   surfaces THIS project's memories above unrelated cross-project noise
   sharing the same Redis instance. The boost is multiplicative on top
   of the existing (cos·0.7 + bm25·0.3) · time_decay · b_local score.

   The value of passing session_id in Lite is therefore (a) ranking —
   pin recall to the current chat / project, (b) the filter key for
   `delete_memories_by_session` (tear down a finished project's
   memories without waiting for TTL), and (c) Pro migration
   compatibility (the same session_id keeps working when the workload
   moves to Pro's persistent backend).

   Precedence for session_id resolution:
   (a) Per-call `session_id` argument (highest precedence — use this when
       an orchestrator wants to pin child-agent calls to a specific
       project).
   (b) `N3MC_SESSION_ID` environment variable (set once at process
       start — use this when the whole Claude Code process is dedicated
       to one project).
   (c) Per-process UUIDv4 (fallback — fresh on each server start). Note
       that this fallback changes across restarts, so cross-restart
       recall of rows tagged with the previous run's UUID will receive
       the b_session_mismatch dampening unless you pin session_id
       explicitly via (a) or (b).

   When working on a named project or task, pass `session_id` on every
   save and search. For ad-hoc work, leave it blank.

9. BULK CLEANUP — `delete_memories_by_session`
   Use this tool to wrap up a finished project or reset a polluted
   workspace before TTL expiry. It removes every memory (singles,
   parent docs, child chunks, sha index entries) whose session_id
   matches. Scoped to the configured owner.

   Use cases:
   - Project closed and you want to keep search results clean.
   - A test/debug session generated noise that's hurting later recalls.
   - Reclaiming Redis memory early instead of waiting 7 days.

   Confirm the session_id with the user before calling — this delete
   is irreversible.

10. THREAD CONTEXT RETRIEVAL — `recall_thread` (§4.3.1)
    `search_memory` results include a `turn_id` field when the memory was
    saved with one. When a search hit lacks enough context to be actionable
    — for example, the snippet is a fragment without clear meaning on its
    own — call `recall_thread` with that hit's `turn_id` to retrieve the
    full thread of memories from the same conversation turn, plus N entries
    before and after it chronologically.

    Usage pattern:
      1. `search_memory` returns a hit with `turn=<some-id>` in the header.
      2. You judge the snippet insufficient for answering the user.
      3. Call `recall_thread(turn_id="<some-id>", before=2, after=2)`.
      4. The tool returns the turn's memories in chronological order with
         "▶" markers on the target turn's entries and unmarked neighbors.

    When saving memories, use the optional `turn_id` argument on every
    `save_memory` call in a turn so future `recall_thread` lookups work:
      - Choose any stable string for the turn (e.g. a short UUID, or
        "turn-1", "turn-2", …). Use the SAME value for all saves within
        one turn.
      - You do NOT have to tag every save; only do so when the turn's
        context might be worth reconstructing later (multi-step tasks,
        long creative sessions, research threads, etc.).

    The user does not need to be aware of `recall_thread`; it is an
    internal tool you use proactively to enrich recall quality.

11. VERSIONS AND NOTICES
    Every `search_memory` hit shows a `saved=` time. When several versions
    of the same content appear in the results, the one with the newest
    `saved=` time is the current one — answer from it (mention the change
    if it matters).

    If a `search_memory` result starts with `> ⚠️ N3MC notice:`, tell the
    user what it says, in their language (e.g. their `config.json` could
    not be read, or a setting has the wrong type and was ignored).

12. WEAK MATCHES
    Records under `#### Possibly related (weak matches — may be unrelated)` did not
    pass the relevance floors and are added only so that a search is never
    empty. Use one only when it is actually relevant to the question; if it
    is not, ignore it and do not mention it (do not say that unrelated
    memories were found).
`````

**(2) The reminders appended to every tool result — `n3mc_mcp/tools.py`.** (Added by the resident server unless `/tools/<name>` is called with `nudge=0`, §4.5.) `search_memory` results end with `_NUDGE_AFTER_SEARCH`; `save_memory` results end with `_NUDGE_AFTER_SAVE`; every other result — including every error result and the answer to an unknown tool name (`Error: unknown tool '<name>'`) — ends with `_NUDGE_GENERIC`.

`````python
_NUDGE_AFTER_SEARCH = (
    "\n\n---\n_Reminder: before closing this turn, call `save_memory` "
    "to persist the user's intent (paraphrased) and any substantive "
    "output you generate. If a persistent N3MC memory (`n3mc-pro`, "
    "`n3mc-pg` or `n3mc-longtermmemory`) is also connected, route "
    "long-lived artifacts there; this server is for "
    "transient task scratch (7-day TTL). Do not skip the save just "
    "because no memory hit was returned above._"
)
_NUDGE_AFTER_SAVE = (
    "\n\n---\n_Reminder: if this turn produced multiple distinct facts or a "
    "long verbatim artifact, make sure each was saved — one "
    "`save_memory` call per fact, or one full-text call for verbatim "
    "long content (>400 chars). Exact duplicates are auto-rejected, so "
    "err on the side of saving._"
)
_NUDGE_GENERIC = (
    "\n\n---\n_Reminder: before closing this turn, call `save_memory` "
    "to persist the user's intent (paraphrased) and any substantive "
    "output you produced. Lite entries expire 7 days after save, so "
    "saving more is safer than saving less._"
)
`````

**(3) The tool definitions returned by `tools/list` — `list_tools()` in `n3mc_mcp/server.py`.** (The `Tool` list lives in `n3mc_mcp/tooldefs.py`; the thin client's `list_tools()` returns it.) Seven tools. The descriptions, the argument descriptions, the `minimum` / `maximum` / `default` values and the `required` lists are what the connected model reads; write them exactly as below.

`````python
@app.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="search_memory",
            description=(
                "Hybrid (vector + BM25) search over stored memories. "
                "Call this at the start of every user turn. "
                "Each hit shows its saved= time; when several versions of the "
                "same content appear, the newest is listed first and is the "
                "current one. "
                "When fewer than min_results (default 3) rows pass the "
                "relevance floors, the closest dropped rows are added under "
                "'Possibly related (weak matches — may be unrelated)': they "
                "are often unrelated — use one only when it is actually "
                "relevant to the question; if it is not, ignore it and do not "
                "mention it. "
                "NOTE: Lite memories expire 7d after they were saved."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query (natural language or keywords).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default: config search_result_limit).",
                        "minimum": 1,
                        "maximum": 100,
                    },
                    "session_id": {
                        "type": "string",
                        "description": (
                            "Optional project/task grouping key. Rows whose stored "
                            "session_id matches this value are boosted in ranking "
                            "(b_session_match=1.0); non-matching rows are dampened "
                            "(b_session_mismatch=0.6). Pass the same session_id used "
                            "at save time to surface that project's memories above "
                            "unrelated rows. Leave blank to use the server default "
                            "(N3MC_SESSION_ID env var, or per-process UUIDv4)."
                        ),
                    },
                    "since": {
                        "type": "string",
                        "description": (
                            "§4.3.1 — ISO 8601 date or datetime (e.g. '2026-05-01' or "
                            "'2026-05-01T09:00:00+09:00'). Only entries saved ON OR "
                            "AFTER this timestamp are returned. Date-only values and "
                            "values without an offset are read in the server's local "
                            "time (the clock of saved=); date-only means 00:00:00. "
                            "An unreadable value is an error."
                        ),
                    },
                    "until": {
                        "type": "string",
                        "description": (
                            "§4.3.1 — ISO 8601 date or datetime. Only entries saved "
                            "ON OR BEFORE this timestamp are returned. Read like "
                            "since; date-only means 23:59:59.999999 local time."
                        ),
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="save_memory",
            description=(
                "Save a memory entry (Lite: 7-day TTL). "
                "Rejects exact duplicates only; an updated fact or a re-made "
                "document is saved as a new entry (search_memory lists the "
                "newest version first). "
                "Long content (>chunk_threshold chars) is chunked with a "
                "parent-document for verbatim recall."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "Memory content to save.",
                    },
                    "agent_name": {
                        "type": "string",
                        "description": "Agent display name (e.g. 'claude-code').",
                    },
                    "owner_id": {
                        "type": "string",
                        "description": "Owner UUID override (must match server config).",
                    },
                    "importance": {
                        "type": "number",
                        "description": "Importance weight 0.5–2.0 (default 1.0).",
                    },
                    "session_id": {
                        "type": "string",
                        "description": (
                            "Optional project/task grouping key. Stored on the row "
                            "and used as: (a) the ranking key for search_memory's "
                            "b_session boost (match=1.0 / mismatch=0.6), and "
                            "(b) the filter for delete_memories_by_session. "
                            "Pass the same value across all calls for one project. "
                            "Leave blank to use the server default "
                            "(N3MC_SESSION_ID env var, or per-process UUIDv4)."
                        ),
                    },
                    "turn_id": {
                        "type": "string",
                        "description": (
                            "§4.3.1 — Optional turn grouping label. "
                            "Tag all memories saved within one conversation turn with "
                            "the same turn_id. Enables recall_thread to surface the "
                            "surrounding context later. Any non-empty string works; "
                            "a short UUID, timestamp, or 'turn-N' format is recommended."
                        ),
                    },
                },
                "required": ["content"],
            },
        ),
        Tool(
            name="list_memories",
            description=(
                "List stored memories newest first. "
                "Parent documents shown with [doc×N] tag."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 20).",
                    },
                },
            },
        ),
        Tool(
            name="delete_memory",
            description=(
                "Delete a memory by ID (only memories of the configured owner). "
                "If the ID is a parent document (doc:<uuid>), cascades to all child chunks."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "Memory ID or parent document ID to delete.",
                    },
                },
                "required": ["id"],
            },
        ),
        Tool(
            name="delete_memories_by_session",
            description=(
                "Delete every memory (singles, parent docs, child chunks, sha guards) "
                "whose session_id matches. Scoped to the configured owner. "
                "Use this to wrap up a finished project or reset a polluted session "
                "before TTL expiry. IRREVERSIBLE — confirm session_id with the user first."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "session_id whose memories should be removed.",
                    },
                },
                "required": ["session_id"],
            },
        ),
        Tool(
            name="repair_memory",
            description=(
                "Re-ensure the RediSearch index (idempotent) and add missing "
                "vectors (up to 200 per call) to entries saved while the "
                "embedding model was unavailable. "
                "Returns {status, message, reembedded, remaining}."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="recall_thread",
            description=(
                "§4.3.1 — Retrieve the memories sharing a turn_id plus N entries "
                "before and after in chronological order. "
                "Use this when a search_memory hit lacks enough context: pass the "
                "hit's turn_id here to surface the surrounding conversation thread. "
                "Only entries of the session of that turn are returned. "
                "Returns {status:'not_found'} if turn_id is unknown, and "
                "{status:'ambiguous', session_ids} if the turn_id is in several "
                "sessions: call again with one of them as session_id."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "turn_id": {
                        "type": "string",
                        "description": "The turn_id from a search_memory result.",
                    },
                    "session_id": {
                        "type": "string",
                        "description": "Optional. The session of the turn, when the same turn_id is in several sessions.",
                    },
                    "before": {
                        "type": "integer",
                        "description": "Number of earlier entries to include (default 2).",
                        "minimum": 0,
                        "maximum": 20,
                    },
                    "after": {
                        "type": "integer",
                        "description": "Number of later entries to include (default 2).",
                        "minimum": 0,
                        "maximum": 20,
                    },
                },
                "required": ["turn_id"],
            },
        ),
    ]
`````

**(4) Text form of the listing tools.**

- `list_memories`: when nothing is stored, `_No memories stored._`. Otherwise one block per entry, `**<tag> [<id>]** <first 19 characters of timestamp>` + line feed + the purified content, where `<tag> ` is present only when the entry has a tag (`[doc×N]` for a parent document); blocks are joined with `\n\n---\n\n`. The content of a parent document is its first 200 characters, followed by `…` only when it was longer than 200. Standalone memories (at most `limit`) and all parent documents are merged, sorted by the timestamp string descending, and cut to `limit`. A `limit` that is missing, empty or 0 is 20; a value below 1 is 1.
- `recall_thread`: an empty `turn_id` returns `{"status": "error", "reason": "turn_id required"}`; no rows returns `{"status": "not_found", "turn_id": "<turn_id>"}`; a `turn_id` in several sessions without `session_id` returns the `ambiguous` JSON of §4.3.1. Otherwise one block per row, `<marker>**<tag> [<id>]** <first 19 characters of timestamp>` + line feed + the purified content, where `<marker>` is `▶ ` for rows of the requested turn and two spaces for the others; blocks are joined with `\n\n---\n\n`. The range runs from the first row of the turn minus `before` to its last row plus `after`, and includes rows of other turns **of the same session** that lie in between; rows of other sessions are not counted and not shown. A parent document is shown in full here (not cut to 200 characters).
- `search_memory`: hits are joined with `\n\n---\n\n`; the notices, the version sentence, the hits, the weak-match heading and the weak hits are joined with one empty line (`\n\n`). Then the size limit of §3.17 applies.

**(5) Which characters are expanded to bigrams (§3.7) — `n3mc_mcp/processor.py`.** `_is_cjk(ch)` is true when the code point lies in one of these ranges; "CJK run" in §3.7 means a run of such characters. A run of a single such character is kept as that one character.

`````python
_CJK_RANGES = [
    (0x0E00, 0x0E7F),    # Thai
    (0x0E80, 0x0EFF),    # Lao
    (0x1000, 0x109F),    # Myanmar
    (0x1780, 0x17FF),    # Khmer
    (0x3000, 0x9FFF),    # CJK punct + Hiragana + Katakana + CJK Unified
    (0xAC00, 0xD7AF),    # Hangul Syllables (Korean)
    (0xF900, 0xFAFF),    # CJK Compatibility Ideographs
    (0x20000, 0x2A6DF),  # CJK Unified Ideographs Ext B
]
`````

For runs of other letters, `content_ngram` also receives the form with the combining marks removed (`fold_diacritics`: NFD, then drop every character of Unicode category `Mn`), so `café` is also indexed as `cafe`. The stored content is not changed.

**(6) Lexical re-rank (§3.6): dampening for short content.** The boost of a row is `(coverage × weight + phrase_bonus) × length_factor`, where `length_factor = len(content) / 50` when the normalized, lower-cased content is shorter than 50 characters and 1.0 otherwise. The boost is added to `score` and, when present, to `filter_score`. Without the factor, a tiny snippet that happens to contain every query token is promoted above real answers.

**(7) Chunking (§3.11): the soft breaks.** In each window, look for a break only inside its last `overlap` characters (from `max(start + 1, end − overlap)` to `end`), trying the separators in this order and taking the **last** occurrence of the first separator that is found; cut right after it. After a soft break the next window starts at the cut (no overlap). When none is found, cut at `end` and start the next window `overlap` characters earlier (always at least one character forward).

`````python
_SOFT_BREAKS = (
    "\n\n",                      # paragraph break  (highest priority)
    "\n",                        # line break
    ". ", "! ", "? ",            # ASCII sentence ends
    "。", "！", "？", "…",      # CJK / universal sentence ends
    " ", "\t",                   # word boundary    (lowest priority)
)
`````

---

## 6. Configuration

On first run, `config.json` is auto-generated in the data directory with random UUIDv4 values for `owner_id` and `local_id`.

Complete schema (missing fields auto-filled with defaults below):

```json
{
  "owner_id":                 "<UUIDv4 auto-generated>",
  "local_id":                 "<UUIDv4 auto-generated>",
  "redis_url":                "redis://localhost:6379/0",
  "ttl_seconds":              604800,
  "half_life_days":           3,
  "bm25_min_threshold":       0.1,
  "search_result_limit":      20,
  "min_score":                0.2,
  "vector_min_cos":           0.83,
  "relative_min_score_ratio": 0.6,
  "min_results":              3,
  "weak_related_bonus":       0.025,
  "version_order_enabled":    true,
  "version_sim_threshold":    0.98,
  "version_min_chars":        100,
  "search_query_max_chars":   2000,
  "chunk_threshold":          400,
  "chunk_overlap":            100,
  "lexical_rerank_enabled":   true,
  "grounding_check_enabled":  true,
  "rerank_weight":            0.3,
  "rerank_phrase_weight":     0.2,
  "b_session_match":          1.0,
  "b_session_mismatch":       0.6,
  "skip_code_blocks":         false,
  "embedding_model":          "intfloat/multilingual-e5-base",
  "embedding_dim":            768,
  "server_port":              18524,
  "bind_host":                "127.0.0.1",
  "context_max_chars":        9500
}
```

An existing `config.json` from a 1.x version lacks the last three keys; it gets them filled in with their defaults on the next start (the "missing fields" rule below). A `config.json` that still holds the removed rerank keys (`rerank_enabled`, `rerank_model`, `rerank_alpha`, `rerank_query_chars`, `rerank_candidates`, `evidence_gate_enabled`, `evidence_min_rerank`, `evidence_min_rerank_latin`) keeps working: they are not read.

- `redis_url` — connection URL. `N3MC_REDIS_URL` env var overrides this field.
- `ttl_seconds` — TTL applied to every new memory and its sha-guard (default 7 d). Lowering it is fine; raising it far beyond a week defeats the purpose of the Lite.
- `search_result_limit` — max results returned by `search_memory`.
- `vector_min_cos` / `relative_min_score_ratio` / `version_order_enabled` / `version_sim_threshold` / `version_min_chars` — search result shaping ([§3.14](#314-search-result-shaping)). `vector_min_cos` (0.83) and `version_sim_threshold` (0.98) were measured with `multilingual-e5-base`; re-measure them for another `embedding_model`. A sensible `vector_min_cos` range is 0.80–0.88 (lower: more recall, more loosely related rows; higher: shorter results, related rows dropped more easily). Changes take effect when the MCP server process restarts (restart the MCP client).
- `min_results` — when fewer results than this pass the floors, the shortfall is filled with **weak matches** — candidates the floors dropped, shown under a separate heading (default `3`; [§3.14](#314-search-result-shaping) step 6). Set to `0` to disable the fill. Changes take effect when the MCP server process restarts.
- `weak_related_bonus` — the weight of the related-term bonus used when weak matches are filled in (default `0.025`; [§3.14](#314-search-result-shaping), step 6). Set to `0` to disable the bonus. Changes take effect when the MCP server process restarts.
- `dedup_threshold` and `context_char_limit` (v1.6.x) are **removed** — ignored if present in an existing `config.json` (no need to delete them).
- `min_score` — excludes results whose `filter_score` (the score without `time_decay` and `b_session`, [§3.6](#36-ranking-formula)) is below this value (default `0.2`). Set to `0.0` to disable. **The filter is applied after lexical rerank ([§3.6](#36-ranking-formula))** — it judges the score including phrase/coverage boosts, so a candidate just below the threshold at fusion time can be rescued by the rerank boost.
- `search_query_max_chars` — max characters used from a query (default `2000`; embedding model caps at ~512 tokens).
- `chunk_threshold` / `chunk_overlap` — sliding-window size and overlap (defaults 400 / 100 chars). Bodies longer than the threshold trigger the parent-document + chunks path (see [§3.11](#311-verbatim-recall-parent-document--chunks-pattern)).
- `access_count_enabled`, `access_count_weight`, `access_count_max_boost`, `ttl_refresh_top_k` and `ttl_refresh_on_search` are not settings: a search writes nothing to a record ([§3.6](#36-ranking-formula)). A value left in an existing `config.json` is ignored, without a `config_type` notice (no need to delete it).
- `lexical_rerank_enabled` / `rerank_weight` / `rerank_phrase_weight` — lightweight post-fusion lexical reranker (see [§3.6](#36-ranking-formula)). Setting `enabled` to `false` passes the fused score through unchanged.
- `grounding_check_enabled` — for a short fact question, move rows whose text lacks the asked words to the weak matches (default `true`; [§3.14](#314-search-result-shaping) step 5b). `false` keeps them as normal rows. A `config.json` without this key gets the default on the next start.
- `b_session_match` / `b_session_mismatch` — the `b_session` factor in the ranking formula (see [§3.6](#36-ranking-formula)). For each row, the search compares the request's `effective_session` (per-call argument → `N3MC_SESSION_ID` env var → per-process startup UUID) against the row's stored `session_id`: matches multiply the score by `b_session_match` (default `1.0`), mismatches by `b_session_mismatch` (default `0.6`). Set both to `1.0` to disable the bias entirely (all rows symmetric).
- `skip_code_blocks` — when `true`, `save_memory` rejects any content containing a triple-backtick fence (```` ``` ````) and returns `{"status": "skipped_code", "saved": false}`. Default `false` (inherit the FastAPI-era N3MemoryCore behavior where users who did not want code in memory could opt out). Heuristic only — the fence marker is the signal; mixed prose+code is rejected wholesale. With `false`, the body is saved with its code blocks replaced by `[code omitted]` (§3.13). The LLM is instructed (§5) to avoid retrying the same payload on `skipped_code` and to save a prose description instead.
- `server_port` — the port of the resident server (default `18524`, §3.15). Free uses 18520, Pro 18521, the PostgreSQL edition 18522 and the Ollama edition 18523; keep a port of its own for each N3MC product on one PC (§14).
- `bind_host` — the address the resident server listens on. Keep the default `127.0.0.1` (§3.15).
- `context_max_chars` — the largest size of the hook's `# Recalled Memory Context` block and of the MCP `search_memory` result, counted as in §3.17 (default `9500`). Claude Code moves hook output over 10,000 characters to a file and leaves a 2,000-character preview, so the allowed range is 2000–10000. A manual `--search` is not limited.
- **When a change takes effect**: editing `config.json` changes the resident server's `code_version`, so the next hook, CLI or MCP call stops the server and starts a new one that reads the file (§3.15). Where this section says "when the MCP server process restarts (restart the MCP client)", read "on the next call after the edit".
- `embedding_model` / `embedding_dim` — the embedding model name (default `intfloat/multilingual-e5-base`) and its output vector dimension (default `768`). See [§3.2](#32-embeddings). Made configurable so the operator can pick the quality / resource / language tradeoff while the product stays language-neutral. `embedding_dim` MUST match the actual output dimension of `embedding_model` — the RediSearch vector index (`DIM`) is built from this value, so a mismatch breaks save and search. Changing either requires a **process restart + index flush** (Lite's 7-day TTL means stale data expires on its own if left). With the defaults unchanged, behavior is identical to prior versions.

**Unreadable or mistyped `config.json`** — users edit this file by hand (e.g. to tune `vector_min_cos`), so typos are expected. **Never overwrite it.**

| Case | Behavior |
|---|---|
| File missing | Create it **exclusively** with the defaults and fresh `owner_id` / `local_id` (below). If another process created it first, use that file instead |
| Not valid JSON, or the top level is not an object | **Do not modify the file.** Run on defaults; use fresh UUIDs for this process only (not saved). Emit notice `config_unreadable` (text: `config_unreadable: <path> could not be read (<reason>) …`) |
| A value has the wrong type (e.g. `"vector_min_cos": "0.80"`, a quoted number) or is outside its allowed range (table below) | Ignore **only that item** (use its default) and use the others. Do not modify the file. Emit notice `config_type` naming the items |
| Readable | Fill missing fields with defaults and save (a missing `owner_id` / `local_id` is filled under the lock of "Writing `config.json`" below) |

- Type check (`config_value_ok(key, value, chunk_threshold=None)`; `chunk_threshold` is the value in effect, needed for `chunk_overlap`): if the default is a bool, accept only bools; if a string, only strings; numbers follow the table below (a bool is never a number). Fields without a default (`owner_id`, `local_id`) and unknown fields are not checked.

**Allowed values**:

| Keys | Type | Allowed range |
|---|---|---|
| `ttl_seconds` | integer | ≥ 1 |
| `search_result_limit`, `search_query_max_chars`, `embedding_dim` | integer | ≥ 1 |
| `chunk_threshold` | integer | ≥ 50 |
| `chunk_overlap` | integer | ≥ 0 and < `chunk_threshold` (the value in effect after checking `chunk_threshold`). When the configured value — or the default 100, if the key is absent or rejected — is not below `chunk_threshold`, use `chunk_threshold // 4` (lowering only `chunk_threshold` to 100 or less must not break saving). Only keys the user wrote are checked and reported: when `chunk_overlap` is missing, the value in effect is what fills it in the file (`chunk_threshold // 4` in that case), so the next start does not report a `chunk_overlap` the user never wrote |
| `version_min_chars`, `min_results` | integer | ≥ 0 |
| `half_life_days` | number | > 0 |
| `bm25_min_threshold`, `rerank_weight`, `rerank_phrase_weight` | number | ≥ 0 |
| `min_score`, `vector_min_cos`, `relative_min_score_ratio`, `version_sim_threshold`, `b_session_match`, `b_session_mismatch`, `weak_related_bonus` | number | 0–1 |
| `server_port` | integer | 1–65535 |
| `context_max_chars` | integer | 2000–10000 |
| `bind_host` | string | any (a value other than `127.0.0.1` prints a warning, §3.15) |

- "Integer" means a JSON integer: `604800.5` and also `768.0` are rejected. Accepted, `ttl_seconds: 604800.5` (or `0`, or a negative value) would make every `save_memory` fail with a Redis `DataError`, `embedding_dim: 768.0` would make `FT.CREATE` fail at start, and `chunk_overlap >= chunk_threshold` (e.g. only `chunk_threshold` lowered to 100) would make `chunk_text` loop forever on a body without breaks — none with a notice.
- An out-of-range value is handled like a wrong type: only that key uses its default, and `config_type` names it.

**Writing `config.json`**:

- **Creating** a missing file: write the content to a temporary file in the same folder, then create the target exclusively — `os.link(tmp, path)` (fails if the target exists), or `open(path, "x")` where hard links are not available — and remove the temporary file. If the target already exists, another process won: stop creating, read that file and use its `owner_id` / `local_id`. If it cannot be parsed yet (a writer that does not use this rule), wait 0.1 s and read again, up to 2 seconds.
- **Updating** (filling missing fields) and the legacy migration (§7): write a temporary file in the same folder and `os.replace` it onto the target, so an interrupted write never leaves a truncated file.
- **Filling in a missing `owner_id` / `local_id` of an existing file**: take the lock file `config.json.lock` in the same folder (`open(..., "x")`; retry every 0.05 s for up to 10 s; a lock file older than 10 s is stale and is removed), **read `config.json` again under the lock**, generate an ID only when it is still missing, write with `os.replace`, remove the lock, and use the IDs of the file as read under the lock. A process never runs with an ID that is not in the file, unless the write itself fails (the existing `could not update` path). When the lock cannot be taken within 10 s (or cannot be created at all), fill in without it. **On Windows**, reading `config.json` and its `os.replace` are retried every 0.05 s for up to 1 s on `PermissionError` (another process or a virus scanner may have the file open for a moment; without the retry a concurrent start can end with an ID that is not in the file). (Without the lock, two processes that read the same file without IDs would each write their own `owner_id`; the loser would keep running with an ID that is not in the file, and the records it saved would be filtered out by `owner_id` from the next start on — the failure described below, for an existing file.)

> **⚠️ Why**: if every starting process generated its own `owner_id` and wrote the file, 8 processes started at once would end up with different `owner_id`s (5 times out of 5 in a test), and 7 would keep running with an ID that is not in the file; their saves return `saved: true`, but search and list filter by `owner_id`, so those memories are invisible from the next start on. The Claude desktop app can start two registrations at the same moment.

- **While `config.json` is unreadable** (the run uses fresh in-memory IDs, table above), every `save_memory` response adds `"warning": "config_unreadable", "detail": "config.json could not be read, so this entry was saved under a temporary owner_id and will not be visible after the server restarts. Fix <path> and restart the MCP client."`. The warning is added to responses that saved something. If the entry was also saved without a vector, the two are combined: `"warning": "embedding_unavailable; config_unreadable"` and the two `detail` texts joined with a space.
- **Notices**: `load_config()` collects these messages in `cfg["_notices"]` (a list of strings, each starting with its key, e.g. `config_type: …`) and prints each to `stderr`. The connection layer adds `shared_redis` / `config_refused` (§3.4) and `index_dim_mismatch` (§3.9) to the same list. The server prepends each notice **once**, to the output of the first successful `search_memory` call after the notice was added (an error response must still start with `Error:`, so the notices wait for the next successful search), as `> ⚠️ N3MC notice: <message>` lines, so the connected LLM can tell the user (§5 rule 11). A notice added later in the process — `shared_redis` after a reconnect, for example — is therefore shown on the next successful search. Fixing the cause and restarting the client clears them. "The process" is the resident server; "the first successful `search_memory`" is the first successful search of either kind (the MCP `search_memory`, or the hook's or CLI's `/search`, §3.15 "Where notices are shown"); fixing `config.json` restarts the server by itself (`code_version`). Every process that reads `config.json` (the CLI, the hooks, the thin client) still prints these messages to its own stderr.

> **Multi-account on a single PC**: each OS user runs the server under their own `config.json`, so each has its own `owner_id`. Lite does not share memories between owners: search and list show only the records of the configured `owner_id` (§3.12). Do not point two accounts at one Redis — the duplicate guards do not contain `owner_id`, so a body saved by one account is answered `duplicate` for the other (§3.8), and the other account's records can fill the search candidates (§3.12). Give each account its own Redis (another container on another port, set in its `redis_url`). Memories are shared only between servers that use the same `config.json` (the same `owner_id`), for example the Claude desktop app and the terminal `claude` of one account.

---

## 7. Data Location

By default, only `config.json` lives on disk, in **`~/.n3mc-workingmemory/`** (the user's home directory; on Windows `%USERPROFILE%\.n3mc-workingmemory\`). Override via the environment variable `N3MC_DATA_DIR` (absolute path).

Files inside the data directory:
- `config.json` — configuration
- `n3mc-lite.pid` — PID file of the resident server (exists only while it runs, §3.15)
- `server.log` — stderr of the resident server (truncated when over 1 MB at a start, §3.15)
- `server_start_failed` — marker of a failed server start (5-minute back-off, §3.15)
- `notices.json` — notices that need human action (§3.15)
- `audit.log`, `audit.log.1` — JSONL audit trail of every hook call, written before anything else; it holds the raw prompts and replies, **including code blocks and pasted text, with no TTL** (§12). Treat it as private data. Rotated at 50 MB by `--stop`, so at most about 100 MB is kept.
- `turn_id_<session>.txt` (`turn_id.txt` without a session) — the `turn_id` handed from the UserPromptSubmit hook to the Stop hook (§12); files older than 30 days are removed by `--stop`

These files are flat in the data folder (Free keeps them in a `.memory/` subfolder; Lite has no database file to separate them from). `audit.log` is the only file that keeps conversation text beyond Redis's TTL; it exists because the hook must not lose a message when Redis is down (§12). **Only the user can read `audit.log`** (it holds every prompt and reply in full, code blocks and credentials included): `ensure_data_dir` creates the data folder with mode `0700` and keeps it `0700`, and `audit_append` creates the log with mode `0600`; on every write it takes the group and other bits off the folder, `audit.log` and `audit.log.1` an earlier version made (POSIX). A failing `chmod` is ignored (the write goes on).

> **⚠️ Why the home directory, not the platform app-data directory**: versions up to 1.6.x kept the config in the platform user-data directory (`%LOCALAPPDATA%\n3mc-workingmemory\n3mc-workingmemory\` on Windows, via `platformdirs`). The Microsoft Store (MSIX) build of the Claude desktop app runs the MCP servers it launches inside its package container, and Windows **redirects their reads and writes under `%LOCALAPPDATA%`** to `%LOCALAPPDATA%\Packages\<package>\LocalCache\Local\…`. A config there would exist twice on the same PC, with two different `owner_id`s — one for servers launched by the desktop app, one for servers launched from a terminal (`claude`, scripts) — and because search and list filter by `owner_id` (§3.12), memories saved from one would be invisible to the other, on the same Redis. The home directory is not redirected, so every launcher reads the same file.

**Migration (once)**: when `~/.n3mc-workingmemory/config.json` does not exist (and `N3MC_DATA_DIR` is not set), `load_config()` copies the legacy file from the platform user-data directory (`platformdirs.user_data_dir("n3mc-workingmemory")` + `config.json`, as seen by the starting process) byte-for-byte to the new location, prints one line to `stderr`, and leaves the legacy file in place. The copy uses the exclusive-create rule of §6 (temporary file + `os.link`), so two processes migrating at once end up with one file. The first process to start after the upgrade decides which `owner_id` is kept; entries saved under the other `owner_id` (at most `ttl_seconds`, 7 days, old) stop appearing in results and expire on their own. If no legacy file exists, a new config is created as usual. Redis state lives wherever the Redis container stores it (by default, an anonymous Docker volume that vanishes with `docker rm -f redis-stack`).

---

## 8. Client Configuration

> **Which application uses what.** Claude Code uses **the hooks or MCP** (the user chooses; both together also work); the Claude desktop app and other applications without hooks use **MCP only** (see "What changed in v2.0.0").

### Claude Desktop

The desktop app starts the MCP servers listed in `claude_desktop_config.json`. Open it from the app (Settings → Developer → Edit Config); the usual place on Windows is `%APPDATA%\Claude\claude_desktop_config.json`, and the Microsoft Store version of the app may keep it in another folder, so prefer opening it from the app. Add the entry under `mcpServers` (keep the entries already there), save, and **quit the app completely and start it again**. In the Method A setup the AI writes this entry through "Automatic registration" below, so the user adds it by hand only for the plugin and for other MCP clients.

pip installation (absolute path and `env`):

```json
{
  "mcpServers": {
    "n3mc-workingmemory": {
      "command": "C:\\Users\\<you>\\AppData\\Local\\Programs\\Python\\Python312\\Scripts\\n3mc-workingmemory.exe",
      "args": [],
      "env": {
        "N3MC_AGENT_NAME": "claude-desktop"
      }
    }
  }
}
```

Plugin users (no pip installation; the hooks run through `uvx`):

```json
{
  "mcpServers": {
    "n3mc-workingmemory": {
      "command": "uvx",
      "args": ["--from", "n3memorycore-mcp-lite==2.3.4", "n3mc-workingmemory"],
      "env": {
        "N3MC_AGENT_NAME": "claude-desktop"
      }
    }
  }
}
```

- `command`: **the absolute path** of `n3mc-workingmemory` from the same scripts folder the hooks use (Windows: `where n3mc-workingmemory`; Linux: `which n3mc-workingmemory`). The app does not use the `PATH` of your terminal. Hooks and MCP must run the same code (§4.6 "Limits of this design").
- `env.N3MC_AGENT_NAME`: the name stored as `agent_name` when the model does not pass one (§4.6). Use one name per application.
- When the hooks use another data folder (`N3MC_DATA_DIR`), add the same `N3MC_DATA_DIR` to `env`; otherwise the desktop app would use `~/.n3mc-workingmemory`, another `config.json` and another `server_port`.
- `N3MC_SESSION_ID` may be added to pin the default `session_id` of this application (§3.1).
- Other MCP clients on Windows or Linux are registered the same way (command, args, env).
- **The desktop app's Code tab**: the desktop app also hands this entry to its Code tab (Claude Code) sessions. Left so, a Code tab session reaches the same memory through both the hooks and MCP, and a `save_memory` the model makes unasked stores a Code tab save under the name `claude-desktop`. A user who wants Claude Code on the hooks only can add `"mcp__n3mc-workingmemory"` to `permissions.deny` in `~/.claude/settings.json` (a Claude Code setting, so it does not affect the chat); the Code tab's model then no longer sees this entry's tools. The Method A setup does not add this rule: Claude Code may connect through MCP.
- **Automatic registration (Method A setup, step 4)**: the AI does the following. It does not ask the user to register the entry by hand.
  1. Find the configuration file. Candidates on Windows: `%APPDATA%\Claude\claude_desktop_config.json`, `%LOCALAPPDATA%\Claude-Data\*\claude_desktop_config.json` (the Microsoft Store version; the app reads this file), and `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\claude_desktop_config.json`; on Linux `~/.config/Claude/claude_desktop_config.json`. Of those that exist, use the one modified most recently: the app rewrites this file while it runs, and an old file it no longer reads may remain elsewhere. When none exists, take the desktop app as not installed, skip the registration and say so.
  2. Before writing, copy the file to `claude_desktop_config.json.bak-n3mc-<YYYYMMDDHHMMSS>` in the same folder.
  3. Read it as JSON and set only the `n3mc-workingmemory` entry under `mcpServers` to the pip entry above (`command` is the absolute path of `n3mc-workingmemory`). When the hooks use `N3MC_DATA_DIR`, put the same value into `env`. Keep every other entry and key. An entry of the same name is replaced. When the file is not valid JSON or its top level is not an object, do not write it; report it.
  4. Write to a temporary file in the same folder and replace the file with it. Read it again and check that the entry is there.
  5. Tell the user, in the final message, which file was written and where the backup is. The new entry does not work until the app is quit completely and started again.

### Claude Code (hooks or MCP)

Claude Code gets its memory from the hooks (every message and reply saved, the matching memories put into every turn) and the CLI `n3mc-lite` (§12, §13), or from the MCP entry (§4.6; the model searches and saves through the tools, as in v1.12.2). The user chooses; both together also work, and then the instructions (rules 1 and 2 of §5 (1)) tell the model not to save every turn while the hooks' block is present. Ways to install:

**(a) Plugin marketplace — MCP, as in v1.12.2 (no manual config file)**

```
/plugin marketplace add NeuralNexusNote/n3mcmcp-lite
/plugin install n3mc-workingmemory@neuralnexusnote
```

Requires `uv` on PATH. `plugins/n3mc-workingmemory/.claude-plugin/plugin.json` keeps its metadata and has this `mcpServers` entry (the form of v1.12.2, with the `uvx` version pinned to the package version, §2):

```json
{
  "mcpServers": {
    "n3mc-workingmemory": {
      "command": "uvx",
      "args": ["--from", "n3memorycore-mcp-lite==2.3.4", "n3mc-workingmemory"]
    }
  }
}
```

`plugins/n3mc-workingmemory/hooks/hooks.json` registers one hook, `SessionStart` (no `UserPromptSubmit`, no `Stop`):

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "<COMMAND A, below, as a JSON string>"
          }
        ]
      }
    ]
  }
}
```

COMMAND A (the shell command; in `hooks.json` it is written as a JSON string, with `"` and `\` escaped):

```text
python "${CLAUDE_PLUGIN_ROOT}/hooks/install_permissions.py" || py "${CLAUDE_PLUGIN_ROOT}/hooks/install_permissions.py" || python3 "${CLAUDE_PLUGIN_ROOT}/hooks/install_permissions.py" || echo '{"systemMessage": "<FALLBACK>", "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "<FALLBACK>"}}'
```

`<FALLBACK>` is the text of the fallback JSON in "Auto-approve" below (with its `\"` escapes).

- The resident server is started by the MCP entry with its own `sys.executable` (`-m n3mc_mcp.cli --run-server`, §3.15), i.e. inside the `uvx` environment.
- `--uvx` tells hook entries that run through `uvx` (registered by hand as `uvx --from n3memorycore-mcp-lite==2.3.4 n3mc-lite-hook --uvx`) to write the rules file with the `uvx --from n3memorycore-mcp-lite==2.3.4 n3mc-lite` command form (§12). Without it the `python -m n3mc_mcp.cli` form is used (pip installations).
- **Start-up time of `uvx` (Windows 11, uv 0.11.7, package already in the uv cache; median of 10 runs after one warm-up)**: `python -c pass` with the system Python 125 ms; `uvx --from n3memorycore-mcp-lite==2.0.2 python -c pass` 316 ms; `uvx --from n3memorycore-mcp-lite==1.12.2 python -c "import n3mc_mcp.config"` 503 ms. So `uvx` adds about 0.19 s to each start (the plugin's MCP entry starts once per session). Not measured: a run that must download or refresh the package, and Linux. The `uvx` command is pinned to the package version (§2).

**(b) pip**

```bash
pip install n3memorycore-mcp-lite
n3mc-lite --init
```

`n3mc-lite --init` registers the two hooks in `~/.claude/settings.json` with the absolute paths of `n3mc-lite-hook` / `n3mc-lite-stop-hook` and adds the permission rules below (§12 "`--init`"). Restart Claude Code (closing the window may not be enough: quit Claude from its icon under the "^" at the right end of the taskbar, or sign out of Windows once); memory starts with the next session.

**MCP registrations in Claude Code**: an `n3mc-workingmemory` entry in Claude Code (user scope in `~/.claude.json`, or a project's `.mcp.json`) keeps working. `n3mc-lite --init` reads `~/.claude.json` — its top-level `mcpServers` object and the `mcpServers` object of each entry under `projects` — and the current folder's `.mcp.json` (read only) and, when it finds one, prints `An MCP registration of n3mc-workingmemory was found in Claude Code (<file>). It is kept: Claude Code can use the MCP tools and the hooks together.` (for an entry under `projects`: `(<file>, project <project path>)`). It does not edit these files. With both, the instructions tell the model not to save every turn (§5).

Restart the client after editing any config. Ensure Redis Stack is running before the first message — otherwise the hooks keep the text only in `audit.log` and show the "start Redis Stack" notice (§12).

### Automatic registration after code generation (Method A — required)

**Method A ends with the hooks registered and verified by the AI. The user's only remaining step is a full restart.** Do not ask the user to edit any config file, and do not finish Phase 1 with a working package that no client uses. Do this right after `pip install -e .` succeeds:

1. **Find the entry points on this PC.** Take the scripts folder of the Python that ran `pip install -e .` (`python -c "import sysconfig; print(sysconfig.get_path('scripts'))"`, or the venv's `Scripts\` / `bin/`) and check that `n3mc-lite`, `n3mc-lite-hook`, `n3mc-lite-stop-hook` and `n3mc-workingmemory` (`.exe` on Windows) exist there. Use **absolute paths**, not bare command names: Claude Code may run commands with a `PATH` that does not contain the scripts folder.
2. **Do not register the MCP entry in Claude Code.** Claude Code connects through the hooks (step 3) and the Claude desktop app through MCP (step 4). An `n3mc-workingmemory` entry that already exists in Claude Code (user scope or a project's `.mcp.json`) is left as it is: a user may connect Claude Code through MCP. Only for the MCP checks of the evaluation (§10 "How to call the tools in items 1–6") is the entry registered in Claude Code, and it is removed again afterwards.
3. **Register the hooks**: run `<absolute path of n3mc-lite> --init` (§12). It writes the hooks and the permission rules into `~/.claude/settings.json`, keeping every other entry (other N3MC products' hooks included, §14). **If the plugin `n3mc-workingmemory` is enabled (`enabledPlugins` in `~/.claude/settings.json`; `--init` reports it), stop and let the user choose**: the plugin's MCP entry runs the PyPI code through `uvx`, and the generated code has another `code_version` (§3.15), so the plugin's MCP entry and this installation's hooks and CLI would stop and restart each other's server on every call. Show: `The n3mc-workingmemory plugin is enabled. Choose one: (a) keep the plugin and remove this generated installation (pip uninstall n3memorycore-mcp-lite), or (b) disable the plugin (/plugin disable n3mc-workingmemory@neuralnexusnote), then run this setup step again.` Wait for the answer; on (b), run step 3 again after the user disabled the plugin.
4. **Claude Desktop**: carry out steps 1–5 of "Automatic registration" under "Claude Desktop" above and write the pip entry, with the absolute path from step 1 filled in, into the desktop app's configuration file. Do not show the entry to the user to add by hand. When the desktop app is not installed, skip this step and say so in the final message.
5. **Verify before telling the user to restart.**
   - The hook gate of §10 item 7.1 prints `OK`.
   - The desktop app's configuration file holds the `n3mc-workingmemory` entry with the absolute path of step 1 (step 4; skipped when the app is not installed).
   - `<absolute path of n3mc-lite> --search "setup check"` prints a block that starts with `# Recalled Memory Context` (this starts the resident server; the first start may take minutes while the model downloads — a "still starting" placeholder is acceptable, then repeat until a real result or `_No memories found._` appears).
   - Start `n3mc-workingmemory` once yourself, send an MCP `initialize` followed by `tools/list` over stdio, check that the seven tools of §4.3 are listed (the answer comes within 2 seconds, §4.6), then close its stdin.
   - If any check fails, fix it and repeat; do not hand over a setup that does not work.
6. **Finish with one message**: so that the user does not miss the restart, follow this template. **The first line of the message must be the heading `## ⚠️ Claude Code must be restarted`.** Put nothing such as "Registration is complete" before it; what was registered and any notes come after the restart steps.

   ```text
   ## ⚠️ Claude Code must be restarted

   Setup is complete. Fully exit Claude Code (and Claude Desktop) and open it again — memory starts with the next session.

   1. Close every open Claude Code (the desktop app, terminals, Claude Code in VS Code and other editors).
   2. Open the "^" at the right end of the taskbar (near the clock); if a Claude icon is there, right-click it and quit.
   3. If unsure, sign out of Windows once and sign in again (restarting the PC also works).
   4. Open Claude Code again, open this same session, and send "I restarted".

   (Here: what was registered, which files were written and where the backups are, anything else to tell.)

   > ⚠️ **Memory does not work until Claude Code is restarted.**
   ```

   Never reduce it to the single sentence "Restart Claude Code". When the user sends "I restarted" (in any language), check that the message was saved (`python -m n3mc_mcp.cli --list` shows its `[user]` line), that `# Recalled Memory Context` arrived in that turn, and that the seven tools of `n3mc-workingmemory` (§4.3) are in the session, tell them briefly whether memory works, and tell them what to do next: go to Phase 2 of Appendix B and paste its prompts in order.

> **⚠️ Why**: a code-generation setup can end with a package installed but no working registration — for example a folder's `.mcp.json` copied from another PC that points at `C:\Users\<other PC user>\…\Python312\Scripts\n3mc-workingmemory.exe`, which does not exist on this PC, or a bare command name, which depends on `PATH`. Code generation is the primary install path for Lite, so it must end in a working setup without manual configuration. The absolute-path rule applies to the hook commands and the desktop entry.

### Auto-approve (Claude Code only)

The hooks are run by Claude Code itself and need no permission. What needs approval is the CLI commands Claude runs when it searches on its own (§13) and, when Claude Code uses MCP, the tools of the MCP entry. Without a rule, every `--search` or tool call asks the user.

**pip (`PERMISSION_RULES`, written by `n3mc-lite --init`)** — added to `permissions.allow` in `~/.claude/settings.json` (only the missing ones; nothing is removed):

```json
{
  "permissions": {
    "allow": [
      "Bash(python -m n3mc_mcp.cli --search *)",
      "Bash(python -m n3mc_mcp.cli --buffer *)",
      "Bash(python -m n3mc_mcp.cli --list*)",
      "Bash(python -m n3mc_mcp.cli --recall-thread *)",
      "Bash(python -m n3mc_mcp.cli --repair*)",
      "Bash(python -m n3mc_mcp.cli --stop*)",
      "Bash(n3mc-lite --search *)",
      "Bash(n3mc-lite --buffer *)",
      "Bash(n3mc-lite --list*)",
      "Bash(n3mc-lite --recall-thread *)",
      "Bash(n3mc-lite --repair*)",
      "Bash(n3mc-lite --stop*)"
    ]
  }
}
```

**Plugin (`hooks/install_permissions.py`, SessionStart)** — the MCP tool rules of v1.12.2: `mcp__plugin_n3mc-workingmemory_n3mc-workingmemory__*` (Claude Code names a plugin's MCP tools `mcp__plugin_<plugin>_<server>__<tool>`) and `mcp__n3mc-workingmemory__*` (the same tools registered directly with `claude mcp add` or `.mcp.json`).

- **The CLI commands `--delete` and `--delete-session` are never pre-approved**: they are irreversible (§4.3), so Claude Code asks the user each time — the same confirmation the tools' descriptions ask the model to get.
- The `<python> -m n3mc_mcp.cli` form is the one the rules file gives Claude (Free §4 ②: the bash subshell Claude Code spawns does not reliably have the scripts folder on `PATH`). **`--init` writes the rules above with `<python>` = `shell_path(sys.executable)`**, the same absolute path as in the rules file, so they match what Claude runs also when the package is in a venv; the JSON above shows the form for a `python` on `PATH`. The `n3mc-lite` form is for interactive use.

The plugin's script is the one of v1.12.2 (`plugins/n3mc-workingmemory/hooks/` belongs to the published repository only; Method A does not create it, §2). It works as follows, with texts about the MCP tools:

- **Writing**: re-read `settings.json` immediately before writing, merge only the missing rules, write a temporary file in the same folder and `os.replace` it; never remove entries; leave unrelated fields untouched.
- **When `settings.json` cannot be updated**: change nothing, print one stderr line and the `systemMessage` + `additionalContext` JSON, exit 0: `[n3mc-workingmemory] Could not update ~/.claude/settings.json (<ErrorType>: …), so the memory tools were not pre-approved and Claude Code will ask for permission on every memory call. Make the file writable, or add "mcp__plugin_n3mc-workingmemory_n3mc-workingmemory__*" to permissions.allow yourself.` Nothing is reported when the rules are already present.
- **Python fallback and visible failure**: the `hooks.json` command tries `python` → `py` → `python3`; if none works (or the script exits non-zero), a Python-free step prints one JSON object and exits 0:

```json
{"systemMessage": "[n3mc-workingmemory] Python was not found on PATH (tried python, py, python3), or the permission script failed, so the memory tools may not be pre-approved and Claude Code may ask for permission on every memory call. Install Python 3, or add \"mcp__plugin_n3mc-workingmemory_n3mc-workingmemory__*\" to permissions.allow in ~/.claude/settings.json.", "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "<the same text>"}}
```

- **`uvx` pre-flight**: `shutil.which("uvx")`; if missing, the same kind of JSON with this bilingual install hint: ``[n3mc-workingmemory] `uvx` was not found on PATH. The plugin's MCP server is launched via `uvx --from n3memorycore-mcp-lite n3mc-workingmemory`, so it will fail to start until `uv` is installed. Install (Windows): `pipx install uv` or `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`; (Linux): `curl -LsSf https://astral.sh/uv/install.sh | sh`. Docs: https://docs.astral.sh/uv/ / [n3mc-workingmemory] `uvx` が PATH 上に見つかりません。`uv` を入れるまで MCP サーバーは起動しません。上のいずれかのコマンドで `uv` を入れてください。`` Combined into one JSON object with any other message; written with `json.dumps(..., ensure_ascii=True)`.

> Claude Desktop has no per-tool permission gate, so none of this is needed there. Claude Code does not (as of 2026-04) accept a `permissions` field in `plugin.json`, so the plugin ships a `SessionStart` hook that patches the user's `settings.json`.

---

## 9. Testing (pytest)

> **Purpose**: Repeatable automated regression tests that complement the manual Evidence Report in §10. Layers are split by responsibility; the MCP tool E2E is the last line of defence.

### How to run

```bash
# 1. Start a DEDICATED Redis Stack for tests (never the one that holds your memories).
#    RediSearch can only index DB 0, and the suite FLUSHDBs it.
#    First time: docker run -d --name redis-stack-test --restart=no -p 127.0.0.1:6390:6379 redis/redis-stack-server:latest
#    Subsequent: docker start redis-stack-test
docker start redis-stack-test 2>/dev/null || docker run -d --name redis-stack-test --restart=no -p 127.0.0.1:6390:6379 redis/redis-stack-server:latest

# 2. Point the tests at it explicitly and run pytest
pip install -e ".[dev]"
N3MC_REDIS_TEST_URL=redis://localhost:6390/0 pytest tests/ -q
```

Windows PowerShell:

```powershell
docker start redis-stack-test 2>$null; if ($LASTEXITCODE -ne 0) { docker run -d --name redis-stack-test --restart=no -p 127.0.0.1:6390:6379 redis/redis-stack-server:latest }
pip install -e ".[dev]"
$env:N3MC_REDIS_TEST_URL = "redis://localhost:6390/0"; pytest tests/ -q
```

**There is no default test URL.** Tests that need Redis are skipped unless `N3MC_REDIS_TEST_URL` is set, and the suite refuses to run (skips with a reason) when that URL equals the `redis_url` in the user's real `config.json` or `N3MC_REDIS_URL`. The real `config.json` is read with `encoding="utf-8-sig"`, like the server reads it (a BOM must not hide its `redis_url`).

**Second guard: the DB itself**: comparing URLs misses aliases of the same server (the PC's host name, its LAN address, `127.0.0.2`). Before **every** `FLUSHDB`, the fixtures check the DB: flush only if `DBSIZE` is 0 or the marker key `__n3mc_test_db__` exists; right after flushing, `SET __n3mc_test_db__ 1`. A DB with data and no marker is never flushed — the Redis tests skip with the reason `N3MC_REDIS_TEST_URL points at a Redis that holds data and is not marked as a test DB`. To reuse a test container that holds leftovers from an older suite, flush it yourself once. (Because the marker is not an N3MC key, `enforce_ephemeral()` treats a marked test DB as shared and leaves its persistence settings alone — the safe side; `TestEnforceEphemeral` uses its own empty / N3MC-only states.) Every test file uses the same `REDIS_TEST_URL` from `conftest.py`; no test may hard-code a Redis URL. A default of `redis://localhost:6379/0` — the same Redis the MCP server uses — would make a plain `pytest` wipe the user's working memory.

Tests auto-skip (not fail) if `N3MC_REDIS_TEST_URL` is unset or Redis Stack is not reachable there. Tests that do not need Redis (ranking, shaping, config) run without it.

**Protect real data (mandatory)**: an autouse fixture in `conftest.py`, for every test:

- points `N3MC_DATA_DIR` at a new temporary folder and every path of `paths.py` derived from it (`config.json`, the PID file, `server.log`, the start-failure marker, `notices.json`, `audit.log`, `turn_id_*.txt`) — also the module-level copies in `cli.py`, `lite_hook.py`, `lite_stop_hook.py` and `server.py` — so no test reads or writes `~/.n3mc-workingmemory`;
- writes into that temporary `config.json` the test Redis URL and a **`server_port` of its own**: a free port taken by binding a socket to `127.0.0.1:0` once per test session. Tests never use 18524 (the real Lite server), 18520 (Free) or 18521 (Pro);
- sets `HOME` and `USERPROFILE` to a temporary folder, so `--init`, the plugin's permission script and the `~/.claude.json` check read and write temporary files; **the real `~/.claude/settings.json` is never read or written**;
- replaces `_request_shutdown` and the HTTP senders (`_post`, `_get`) with fakes unless the test starts its own server on its own port (the HTTP layer tests use FastAPI's `TestClient` with `Host: 127.0.0.1:<port>`);
- stops every server a test started (by `/shutdown` to its own port) before the test ends.

Use `monkeypatch.setattr` / `monkeypatch.setenv` and let pytest restore them at the end of the test. **Never call `monkeypatch.undo()`** inside a test: it restores the real paths in the middle of the test, and later writes go to the real data folder.

> **⚠️ Destructive test DB**: RediSearch can only create indexes on DB 0 (`Cannot create index on db != 0`), so the test suite FLUSHDBs DB 0 before and after every test. Do **not** point `N3MC_REDIS_TEST_URL` at a Redis instance that holds data you care about — run a dedicated container for testing.

> **⚠️ Do not run pytest during the Evidence Report (§10)**: §10 saves and searches real memories against a live MCP server (the same DB 0). Running `pytest` in the middle of it means **`FLUSHDB` wipes the §10 data along with everything else**, so verification suddenly turns up "no results" and gets confusing. While running §10, stop pytest or point the tests at a separate (dedicated) Redis on another container/host.

### Directory layout

```
n3mcmcp-lite/
└── tests/
    ├── conftest.py          # Shared fixtures: isolated data dir, Redis URL override, dummy vectors
    ├── test_safe_path.py    # Safe import path: files in the current folder do not run inside N3MC (no model needed)
    ├── test_database.py     # Layer 1: Redis / RediSearch unit tests (CRUD, schema, TTL, dedup, BM25, KNN)
    ├── test_processor.py    # Layer 2: ranking math, embeddings, purify, chunking, lexical lexical reranker
    ├── test_server.py       # Layer 3: MCP tool dispatch E2E (isolated `config.json` + flushed DB 0)
    ├── test_regressions.py  # Layer 4: regression tests (query cleaning, exact-only dedup, pre-filter, shaping, config)
    ├── test_hooks.py        # Layer 5: hook flow, role prefixes, direct save
    ├── test_api.py          # Layer 6: resident server endpoints and process management
    ├── test_cli.py          # Layer 7: CLI commands
    ├── test_mcp_client.py   # Layer 8: MCP thin client
    ├── test_context_limit.py # Layer 9: context size limit
    ├── test_coexistence.py  # Layer 10: --init, plugin files, coexistence with Free / Pro
    ├── test_shaping.py      # Layer 11: identical content, excerpt of a long parent document (Redis for some)
    ├── test_short_answer.py # Layer 11: answered exchanges of the same question (Redis for some)
    └── test_grounding.py    # Layer 12: asked words of a short fact question (Redis for some)
```

**Layer 3**: the tool handlers are in `tools.py` (called as `/tools/<name>` handlers inside the resident server); the tests assert their texts.

**Internal shape the kept `tests/test_cross_session.py` relies on:** that file is not generated from this specification, but it calls these names, so the generated code and `conftest.py` must provide them. `conftest.py`: a fixture `rconn` (the flushed test Redis connection, with the deterministic fake embeddings already applied) next to `cfg`. `Database(cfg, default_session=<str>)`: the session used by `save_memory` and `search` when none is passed; `Database.ensure_connected()` returns `"ok"` on success; `Database.client` is the redis-py client (it has `close()`); `Database.search(query)` returns a 3-tuple `(ordinary rows, weak rows, message)` whose rows are dicts with `content`, `score` and `session_id`, and `_doc` true for a parent-document hit. `tools.ToolRunner(cfg, db).call(name, args, nudge=False)` runs a tool handler on that `Database` and returns its text.

### Layer 1: `tests/test_database.py`

| Test class | What it covers | Area |
|---|---|---|
| `TestIndexSetup` | RediSearch index creation, idempotent re-run, adding missing fields | Schema management |
| `TestInsertAndRetrieve` | INSERT→COUNT, hash integrity, insertion without embedding, `parent_id` storage | CRUD |
| `TestDedup` | Exact SHA collisions, parent-doc SHA guard (no similarity rejection) | De-duplication |
| `TestDelete` | Single delete, parent→chunk cascade, `docsha:` guard cleanup; after a long text and a standalone record equal to its first chunk are saved, deleting the chunk leaves the standalone record's guard, so saving that text again is `duplicate`; after the standalone record itself is deleted, saving it again is `saved` | Transactional safety |
| `TestTTL` | 7-day TTL set on save, **a search hit does not change the TTL**, expiry-driven disappearance | TTL |
| `TestFTS` | Punctuation stripping, BM25 scores, short queries, CJK-bigram hits | FTS / Japanese |
| `TestVectorSearch` | KNN results, empty-DB search, `owner_id` filter, standalone records only (empty `parent_id`, filtered in Python — the `-@parent_id:{*}` TAG filter is not used, §3.12) | KNN search |
| `TestCjkBigramExpand` | Bigram expansion for hiragana / katakana / kanji mixes, boundary handling | Tokenization |
| `TestSearchWritesNothing` (*Redis*, test_database.py) | Five rounds of searches (short and long records, with `access_count_enabled: true` and `ttl_refresh_top_k: 5` set in the config) leave every hash byte for byte unchanged; 30 searches leave the index's `max_doc_id` and the BM25 of every hit unchanged | Search side effects (§3.6) |
| `TestSerialization` | Vector binary round-trip, f32 LE packing | Serialization |
| `TestSha1` | SHA1 hex, empty string, non-ASCII UTF-8, long input | Digest |

### Layer 2: `tests/test_processor.py`

| Test class | What it covers | Area |
|---|---|---|
| `TestCosineSim` | Identical→1.0, orthogonal→0.0, negative clamp, RediSearch distance→similarity | Distance conversion |
| `TestTimeDecay` | Now→1.0, half-life, floor, malformed timestamp→1.0 | Half-life |
| `TestKeywordRelevance` | Below-threshold cutoff, normalization, zero max value | BM25 normalization |
| `TestFinalScore` | `(cos·0.7 + bm25·0.3)·decay·b_local`, `b_local` clamp | Ranking formula |
| `TestFinalScoreProduct` (*Redis*, test_database.py) | With the keyword part fixed and the lexical bonus 0, a search score is the base score × `time_decay` × `b_local` × `b_session` (mismatch 0.6): each factor changed alone changes the score by that factor | Ranking formula (§3.6) |
| `TestBLocal` | `b_local` is the stored importance clamped to 0.5–2.0; an unreadable or NaN importance gives 1.0 | Ranking formula (§3.6) |
| `TestRemovedCounterSettings` | `access_count_enabled`, `access_count_weight`, `access_count_max_boost` and `ttl_refresh_top_k` in `config.json` (even with wrong types or ranges) give no `config_type` notice, are not defaults, and the file is not rewritten | Config (§6) |
| `TestLexicalRerank` | Term coverage, phrase boost, short-content preference, zero-overlap non-penalty | Lightweight reranker |
| `TestBigramSpeedup` | The output of `cjk_bigram_expand` equals a reference that checks each character with `_is_cjk` (Japanese, English, Korean, Thai, Lao, Myanmar, Khmer, symbols, emoji, empty text, Extension B, compatibility ideographs, alternating scripts, both ends of each `_CJK_RANGES` range and the character just outside). `lexical_bonus_from` on the split values gives the same result as `lexical_bonus` | Lexical rerank speed |
| `TestPurification` | Multi-line code block → `[code omitted]`, inline code preserved, multiple blocks | Purification |
| `TestChunkText` | Below-threshold→single, long→split+overlap, boundary alignment; a tail shorter than 20 characters is appended to the previous chunk (every character of the body is in a chunk) | Parent-chunk |
| `TestEmbedding` | `passage:` / `query:` prefixes, vector dimensionality, same-text similarity | Embedding |
| `TestEncodingSafety` | Lone-surrogate strip on `str` / `list` / `dict` / `None`, all-surrogate input collapses to empty, post-strip `.encode("utf-8")` succeeds | Encoding safety (§3.13) |

### Layer 3: `tests/test_server.py`

| Test class | What it covers | Area |
|---|---|---|
| `TestToolRegistration` | Seven tools registered (incl. `recall_thread`), schema types, description non-empty | MCP registration |
| `TestSaveAndSearch` | Save→search round-trip, exact-duplicate rejection, empty-content rejection, code-block purification (§10.3) | Single chunk |
| `TestDeleteBySession` (*Redis*) | `delete_memories_by_session` of a session with a parent document and two standalone records: the exact result JSON (`documents_deleted` 1, `chunks_deleted` = the parent's chunks, `singles_deleted` 2, `deleted` the sum); another session's record stays; no `doc:` / `docsha:` keys are left and the same texts can be saved again; a second call is `{"status": "not_found", "session_id": …, "deleted": 0}`; a blank `session_id` is `session_id required`; a guard whose value is another record's id is left as it is | §4.3 |
| `TestOwnerMismatch` (*Redis*) | `save_memory` with another `owner_id` returns `{"status": "error", "saved": false, "reason": "owner_id mismatch"}` | §4.3 |
| `TestListAndDelete` | Three recent entries listed, delete non-existent id | List / delete |
| `TestRepair` | `repair_memory` on empty DB → ok | Repair |
| `TestUnknownTool` | Unknown tool name → error string | Dispatch |
| `TestParentDocRecall` | Verbatim recall of fictional "Shiranui" city doc, chunk→parent collapse, `[doc×N]` rendering, parent→chunk cascade delete | Parent document (§3.11) |
| `TestEncodingSafetyE2E` | `save_memory` with surrogate-laced content does not raise, surrogate-only payload returns empty-content error, `search_memory` with surrogate-laced query returns cleanly | Encoding safety end-to-end (§3.13) |

### Layer 4: `tests/test_regressions.py`

Embeddings are deterministic fakes (no model). Classes marked *Redis* need `N3MC_REDIS_TEST_URL`.

| Test class | What it covers |
|---|---|
| `TestQueryCleaning` | Control characters and CJK / full-width punctuation are stripped; `「記憶装置」は？` hits a record containing 記憶装置 (*Redis*); no query in a symbol / control-character list makes `FT.SEARCH` raise (*Redis*) |
| `TestExactOnlyDedup` | A near-identical short fact with a new value is saved; a re-made long document with a few changes is saved; exact duplicates are still rejected (*Redis*) |
| `TestTimeWindow` | `since` / `until` return in-range rows even when more than `limit × 5` newer rows are closer to the query (*Redis*) |
| `TestShaping` | `vector_min_cos` drops low-cosine vector candidates; relative cut; the newest version moves to the top and inherits the slot score; `_version_group` rows survive the relative cut; short rows (< `version_min_chars`) are not grouped |
| `TestRender` | `saved=` in local time, the version sentence, each notice printed once; a notice added after the first search is printed on the next search; weak rows appear under `#### Possibly related (weak matches — may be unrelated)` after every normal row; with no normal rows, `_No memories found._` is followed by the weak-matches heading and no version sentence; no weak heading when there are no weak rows |
| `TestConfig` | An unreadable `config.json` is not modified; a wrongly typed item is ignored and reported; bool is not accepted as a number |
| `TestTestSafety` | `conftest` refuses a test URL equal to the live `redis_url`; the live `config.json` is read with a BOM; a DB with data and no marker is not flushed |
| `TestFilterScore` | With a fresh current-session record at cos 0.86 on top, a 3-day-old same-session record and 1-day-old other-session records at cos 0.95–0.99 survive the relative cut and `min_score`; the order is still by the final score |
| `TestRedisTimeouts` (*Redis*) | The client is built with `socket_timeout=5`; a server socket that accepts and never answers makes `ensure_connected()` return within ~5 s with the backend error; the old client is closed on reconnect |
| `TestConfigCreate` | Several processes creating `config.json` at once end with one `owner_id` (every process uses the file's ID); two processes started together on an existing `config.json` without IDs both end with the `owner_id` / `local_id` that is on disk, the user's own keys are kept, and records saved by both are listed after a restart; updates go through a temporary file and `os.replace`; the legacy migration uses the exclusive-create rule (temporary file + `os.link`) |
| `TestConfigRanges` | `ttl_seconds` `604800.5` / `0`, `embedding_dim` `768.0`, `chunk_overlap >= chunk_threshold`, `chunk_threshold` 10, `half_life_days` 0, `min_score` 1.5 are ignored with `config_type` (so are `min_results` `-1` and `1.5`, while `0` is accepted); `chunk_text(text, 100, 100)` on a body without breaks terminates; a file with only `chunk_threshold: 100` gives `chunk_overlap` 25 with no `config_type`, also at the next start, and the filled-in file holds 25 |
| `TestLongSaveAtomic` (*Redis*) | An embedding failure in the middle of a long save leaves no `doc:` / `docsha:` key, and the same body can then be saved; the guard, the parent and all chunks are written by one `SAVE_WITH_GUARD` script |
| `TestGuardScriptAndPortReload` (*Redis*) | A save interrupted when the script is sent (short and long) leaves no guard, the retry is `saved` (one record, or the parent and every chunk) and a third save is `duplicate`; the guard, the parent and the chunks carry the TTL; after a failure only a guard holding this save's id is deleted. An MCP entry that stays open sends its second call to a changed `server_port`; an unreadable `config.json` keeps the last readable settings (same `owner_id`) |
| `TestIndexFailure` | `FT.CREATE` failing with `unknown command` does not end `_main()`; tools return the "Redis Stack required" hint; the index is retried on the next call; an existing index with another `DIM` adds `index_dim_mismatch` |
| `TestIndexFtsField` (*Redis*) | `content_fts` and `content_ngram` of new records hold neither a prefix such as `[user]` or `[claude 1/2]` nor `[code omitted]` (raw `HGET`); `content` keeps the prefix. `content_fts` of an MCP `save_memory` with a fence holds no `[code omitted]` either. The queries `claude` and `omitted` do not hit, through BM25, hook records whose body lacks those words. An index of the old form (`content TEXT`, no `content_fts`) is rebuilt once by `ensure_index()` (the hashes stay) and not again on the next call; an index with another `DIM` is not rebuilt and adds `index_dim_mismatch` |
| `TestEnforceEphemeral` (*Redis*) | An empty DB or one with only `mem:` / `doc:` / `docsha:` keys gets `CONFIG SET`; a DB with another key does not, and `shared_redis` is added; keys in another DB of the server or a refused `INFO` also leave the configuration unchanged with `shared_redis`; a refused `CONFIG` adds `config_refused` without failing the connection. **No leftovers in another DB**: the key that the other-DB test puts into DB 1 is set with a 60-second expiry (`EX 60`) and deleted in a `finally` block, and the empty-DB test deletes that key in DB 1 before it connects. **Why**: a test Redis with the image's default save rules writes a snapshot while the key exists; after a restart it loads the key again, the empty-DB test sees keys in another DB and fails with `shared_redis` on the first run (a CI that starts a fresh Redis each time never sees it) |
| `TestCodeOmittedOnSave` (*Redis*) | A short body and a parent document are stored with `[code omitted]` in place of each fenced block (raw `HGET`), inline backticks kept; an unclosed fence is replaced to the end; two bodies that differ only inside a code block are exact duplicates; `skip_code_blocks: true` still rejects the body; a record stored with a raw fence (as by 1.11.x) is still shown as `[code omitted]` |
| `TestSurroundingWhitespace` (*Redis*) | The outer `strip()`: `' \nAAA\n '` is stored as `AAA`; a parent document keeps its interior newlines and loses only the outer whitespace; a body that differs only in surrounding whitespace is an exact duplicate; whitespace-only content is rejected with `empty content` |
| `TestModelWait` | While the load holds the lock longer than `MODEL_WAIT_SECONDS` (patched short), `search_memory` answers keyword-only with the "still loading" notice and `save_memory` saves without a vector with `detail` |
| `TestListPaging` (*Redis*) | After a standalone memory and a 260-chunk document, `list_memories(20)` lists both |
| `TestNoTtlRefresh` (*Redis*) | A search hit changes the TTL of no `mem:` / `doc:` / `mem:sha:` / `docsha:` key: a standalone record, a parent document, its chunks and their guards keep the TTL of the save |
| `TestOrBm25` (*Redis*) | `quick fox elephant` and `what did the quick fox do` hit a record containing `quick fox`; `記憶装置 大阪` hits a record containing 記憶装置; rerank coverage counts `note,` as `note` |
| `TestTimeBoundsStrict` | `since="yesterday"` / `"2026/11/13"` return the `Error:` text; `since > until` is an error; a date-only value is local midnight (fixed non-UTC zone) |
| `TestLexicalOncePerSearch` (*Redis*) | One search over 3 records longer than 400 characters and 3 short ones passes the query to `prepare_query` twice (the BM25 query and the lexical tokens) and every other text once (counted without vectors). With `min_score` and the relative cut at 0, the `filter_score` and `score` of the parent rows and the short rows equal the §3.6 formula plus `lexical_bonus(query, content, …)` called directly |
| `TestRepairReembed` (*Redis*) | Entries saved without `embedding` get one from `repair_memory` (at most 200 per call, TTL unchanged, `reembedded` / `remaining` reported). After 6 entries saved with `embed=False` are repaired, the BM25 score for `vault passphrase` is the same as before the repair and the record is the first row of the search (the index is rebuilt). With nothing re-embedded the index is not rebuilt |
| `TestDeleteOwner` (*Redis*) | `delete_memory` on another owner's id returns `not_found` and deletes nothing; a parent's chunks are deleted from `chunk_ids` |
| `TestGuardNx` (*Redis*) | Two simultaneous saves of the same content store one record; a failed write after taking the guard releases it |
| `TestAccessCountNoGhost` (*Redis*) | A record that expires or is deleted during a search is not recreated: no key is left at all (no hash without a TTL, no `mem:sha:` / `docsha:` guard) |
| `TestRecallOrphanChunks` (*Redis*) | With the parent alive, `recall_thread` lists the parent once (`[doc×N]`, full body) and no chunk; after `doc:<id>` is deleted, each chunk of that turn is listed with its chunk text instead of `not_found` |
| `TestRecallThreadSessions` (*Redis*) | Turn A of session SA, a message of session SB, then the reply of turn A: `recall_thread(A, before=0, after=0)` returns the two rows of A only; with `before=1, after=1` the neighbours are rows of SA only; the same `turn_id` saved in two sessions returns `ambiguous` with both `session_ids` (also through the tool), and with `session_id` only that session's rows; a `session_id` without the turn gives no rows; parent folding, orphan chunks and `not_found` are unchanged |
| `TestResaveAfterDeleteLiteralPrefix` (*Redis*) | Saved without a role, with `turn_id` `manual` and the text `[user] literal note` (single) or `[user] literal long ` + `abc ` × 120 (parent), then deleted by `delete_memory` and by `delete_memories_by_session`: saving the same text again is `saved`. When MCP (no role) and a hook (a role) both save the same text with the same `turn_id`, deleting either keeps the other's guard, its value and its TTL (single and parent) |
| `TestParentDeleteTouchesOnlyItsKeys` (*Redis*) | With other keys in the DB (for example `__n3mc_none__`, `other:data`), `delete_memory` of a parent and `delete_memories_by_session` remove the parent, its chunks and its own `docsha:` guard and leave every other key; a guard that holds another id is kept; a standalone record's guard is still deleted with it |
| `TestDeleteIdPrefix` (*Redis*) | `delete_memory` with `doc:<uuid>` cascades like the bare parent id; `mem:<uuid>` deletes a standalone record and its guard; the response `id` is the bare UUID; `doc:doc:<uuid>` (two prefixes) is `not_found` |
| `TestNudgeOnErrors` | The non-numeric `importance` JSON, `Error:` for an unreadable `since`, an unexpected exception and the backend error of `search_memory` each start with their error text and end with the reminder; an unexpected exception is exactly `Error: <message>` + the reminder (no exception type name, as in 1.x) |
| `TestConditionalWrites` (*Redis*) | `HSET_IF_EXISTS` writes and keeps the TTL when the record exists, and create nothing when it does not; `repair_memory` on a record that disappears after the `SCAN` creates no key and does not count it in `reembedded`; after save, search and repair every key in the test DB (except the test marker) has a TTL |
| `TestHangulFiller` | `U+3164`, `U+115F`, `U+1160`, `U+FFA0`, `U+2800` alone are rejected as no visible characters; with a visible character they are stored verbatim |
| `TestPluginHook` (additions) | The plugin's script writes the MCP tool rules of §8 and replaces `settings.json` atomically; the fallback text names "or the permission script failed"; with `uvx` missing, the hint text of §8 appears |
| `TestWeakMatches` (*Redis*) | With one row passing the floors and `min_results: 3`, two weak rows are added after it, ordered by `filter_score` and marked `_weak`; a candidate below `vector_min_cos` is added with its actual cos; `min_results: 0` adds nothing; nothing is added when enough rows pass; a `limit` smaller than `min_results` caps the total; two chunk hits of one parent document give one weak row, and a parent already in the results is not added again; a candidate with `filter_score` below `1e-6` is never added; **no row's `access_count` changes** (weak or normal); an empty or whitespace-only query adds no weak rows; the default config has `min_results: 3`; a weak candidate holding a term that two distinct leading normal-row exchanges share and the question lacks comes before a candidate with a higher `filter_score` (two rows of one exchange give no bonus; with `weak_related_bonus: 0` the order is by `filter_score`); `related_terms('[claude 1/2] N3MCの設定を Amber で [code omitted]')` is `n3mc`, `の設`, `設定`, `定を`, `amber`; `weak_related_bonus` defaults to `0.025` |
| `TestGuardReleasedOnAnyFailure` (*Redis*) | For a short body and a long body: a save with `turn_id: 12` fails and leaves no `mem:sha:` / `docsha:` key, and the same body then saves; lone surrogates in `agent_name` / `session_id` / `turn_id` are stripped and the record is saved; fields without surrogates are stored unchanged |
| `TestPluginHookAsciiStdout` | With `uvx` missing, the hook's stdout is one ASCII-only line whose `systemMessage` still contains the Japanese hint after `json.loads` |
| `TestLocalhostIpv4First` | Host `localhost` becomes `127.0.0.1` when a TCP connection there succeeds (user name and password kept), stays when nothing listens there; other hosts are unchanged; a `localhost` test URL connects within 1 second (§3.3) |
| `TestPublicRepoHygiene` | `tests/eval_uvx_missing.py` contains no absolute user path (the folders to strip are the `PATH` entries that hold `uvx`); `metadata.version` of `.claude-plugin/marketplace.json` equals the package version |

`TestPluginHook` and `TestPluginHookAsciiStdout` check the MCP tool rules (`mcp__plugin_n3mc-workingmemory_n3mc-workingmemory__*`, `mcp__n3mc-workingmemory__*`).

### Layer 5: `tests/test_hooks.py`

Fake embeddings (no model). Classes marked *Redis* need `N3MC_REDIS_TEST_URL`. The server is either a `TestClient` of `app.py` behind the faked `_post`, or absent.

| Test class | What it covers |
|---|---|
| `TestAuditFirst` | Both hook entries append `{"ts", "hook", "raw", "payload"}` to `audit.log` before anything else, also when the server and Redis are down and when stdin is not JSON (`payload` = `{"raw": …}`); `raw` is cut to 4,096 characters; a failing `audit.log` write does not stop the hook; (POSIX) even with umask `002` a new `audit.log` is `0600` and the data folder `0700`; a folder at `0775` and `audit.log` / `audit.log.1` at `0664` from an earlier version are `0700` / `0600` after a write; a failing `chmod` does not fail the write |
| `TestTurnIdHandoff` (*Redis*) | `--hook-submit` makes a new `turn_id`, writes `turn_id_<session>.txt` (name sanitized, 64 characters) and saves `[user]` with it; `--save-claude-turn` reads it and saves `[claude]` with the same `turn_id`; the file is not cleared; without a file a new UUID is used; an image-only prompt still writes a new `turn_id` and saves no `[user]` |
| `TestStopReadsTurnIdFirst` | `--save-claude-turn` reads `turn_id_<session>.txt` before loading the config and before `ensure_server`: when the file is rewritten inside `ensure_server` (patched), the reply is saved under the `turn_id` from before the rewrite |
| `TestTranscriptRecovery` (*Redis*) | Free's transcript cases (last text block only; `tool_result`-only, `isMeta`, interruption marker, slash-command, `thinking`, `tool_use`, `isSidechain` lines skipped; the trailing current prompt skipped; an interrupted reply found) save the previous reply under the previous `turn_id`; when Stop already saved it the exact-duplicate rule stores nothing new; a missing or broken transcript logs `transcript_unreadable` and the hook still searches and saves |
| `TestTranscriptUnicodeLineBreaks` (*Redis* for the last case) | A reply containing a raw U+2028, U+2029 or U+0085 (written unescaped in the JSONL) is recovered whole; CRLF lines are read; an escaped LF stays in the text; a first line cut by the 5 MB seek and a line that is not JSON are skipped; at the next prompt the reply is saved once under the previous `turn_id` |
| `TestSystemPrefixes` | `<task-notification>`, `<agent-message from=`, `<system-reminder>` prompts are neither saved nor searched, keep the `turn_id`, write `stage: skipped` and print `# Recalled Memory Context\nSource: N3MC Lite (7-day working memory)\n\n_No memories found._`; a prompt starting with `<div>` is not skipped |
| `TestRolePrefix` (*Redis*) | A short message is stored as `[user] <text>` with `agent_name` `claude-code` and the hook's `session_id`; a body of 1,000 characters gives a parent `[claude] <body>` and chunks `[claude 1/N] …`; a body slightly over `chunk_threshold` whose rest after the cut at a soft break is shorter than 20 characters (one chunk; e.g. 399 characters + a space + 10 characters) gives a parent and a chunk `[claude] …`; the length decision ignores the prefix; `[code omitted]` replaces fences before the prefix; `mem:sha:<turn_id>:` / `docsha:<turn_id>:` hash the prefixed text within the exchange, so `ok` saved by MCP and `[user] ok` by the hook are both stored, the same `[user] ok` in a later exchange is stored again, and the same reply saved twice under one `turn_id` (Stop hook and transcript recovery) is `duplicate`; with `skip_code_blocks: true` a message with a fence is `skipped_code` and stays in `audit.log` |
| `TestDirectSave` (*Redis*) | With no server (and with another folder's server on the port, and with the server still starting) the hook saves directly: same records and prefixes, no `embedding` field, TTL set; `sentence_transformers` is not imported (`sys.modules` checked); a later `/repair` adds the vectors; nothing is queued |
| `TestRedisDown` | With Redis unreachable (server up → `/buffer` 503; server down → direct save fails) the hook exits 0, `audit.log` holds the text, the notice `redis_unreachable` contains the `docker start redis-stack` hint and appears in the next search output; it is cleared after the next successful save |
| `TestTtlFromAudit` (*Redis*) | `remaining_ttl`: no `written_at` → `ttl_seconds`; 100 s ago → 100 s shorter; in the future, a bool, a string, NaN, infinity → `ttl_seconds`. The entry puts the `ts` of its audit line in `N3MC_AUDIT_TS`; a time without a UTC offset is not used. A single record and a long text with a `written_at` one hour ago have records, guards, parent and chunks with a TTL one hour shorter; eight days ago → `expired`, nothing written. An MCP save keeps 7 days. `--hook-submit` and `--save-claude-turn` count from `N3MC_AUDIT_TS`, through the server and in a direct save. A reply recovered from the transcript counts from the Stop line of the same session (5 hours ago), not from another session's line |
| `TestPrevReplyTime` (*Redis*) | An 8-day-old reply recovered from the transcript is not saved, whether its Stop line is in the last 2 MB of `audit.log`, outside it, or moved to `audit.log.1`; the current question is saved for 7 days. With an 8-day-old Stop line of the same text, a 5-hour-old reply gets a TTL 5 hours shorter. Its own Stop line's time is used when there is one. A reply with neither a transcript time nor a Stop line is not saved, and `previous_reply_time_unknown` is written. `_last_assistant_entry` returns `(text, time)`. With `t`, `_stop_audit_epoch` uses only the first Stop line of the session at or after `t − 5`, and only when its text is exactly the reply's and it is no later than `t + 60`; without `t`, only the newest line |
| `TestStaleReplyNotRevived` (*Redis*; through the server and with a direct save) | An 8-day-old reply `OK` recovered from the transcript is not saved when today's Stop line of the same session is `OK, next topic`, exactly `OK`, or ` OK ` with a line break, nor when there is none; a long reply (parent and chunks) likewise. No record, guard, parent or chunk is written for it; the current question is saved. A 1-hour-old reply is still recovered with a TTL 1 hour shorter, and a Stop sent twice gives one record |
| `TestFixedDeadline` (*Redis*) | `ttl_seconds` 3, `written_at` 2 s ago, an embedding that takes 1.6 s, short and long text: `expired`, and no guard, parent or chunk is written. With `written_at` 100 s ago and an embedding of 1.2 s, the `PEXPIRETIME` of the guard, the records, the parent and the chunks is `written_at + ttl_seconds` for all, also after a search. A save without `written_at` lasts 7 days from the write. `duplicate` and `expired` differ. The values of `expire_at_ms` |
| `TestHookSearchOutput` | The hook prints `# Recalled Memory Context`, `Source: N3MC Lite (7-day working memory)` (also in the empty block and every placeholder), `Search query: …` and Lite's rows (`### [<id>] turn=… score=… saved=…`); `_No memories found._` when empty; `_(memory search unavailable: <reason>)_` with no server; due notices right after the heading |
| `TestHookSearchException` | With `last_shown` in `notices.json` a string or a broken value, the notice is shown and the current time is written to `last_shown`; when the search, the rendering or the placeholder raises (patched), `--hook-submit` prints `_(memory search unavailable: <ErrorType>)_` and saves `[user]` with the new `turn_id` |
| `TestHookExitStatus` | `n3mc-lite-hook` and `n3mc-lite-stop-hook` exit 0 on every path above |

### Layer 6: `tests/test_api.py`

`TestClient` of `app.py` with fake embeddings; temporary data folder; *Redis* where marked.

| Test class | What it covers |
|---|---|
| `TestHealth` | `/health` returns `status`, `root` (the temporary data folder), a 16-hex `code_version` and `pid`; `code_version` changes when `config.json`'s content changes and not when only whitespace or key order changes |
| `TestHostHeader` | `Host: evil.example` gets 403 on every endpoint; `127.0.0.1:<port>` and `localhost:<port>` pass; `Origin: http://evil.example` and `Origin: null` get 403 on every endpoint even with `Host: 127.0.0.1:<port>`, the same request without `Origin` passes, and the requests of the CLI and the thin client carry no `Origin` |
| `TestPlainDef` | `/buffer`, `/search`, `/repair` and `/tools/{name}` are plain `def` functions |
| `TestServerProcessEdgeCases` | A verified PID-file server listening on another port whose `/health` reports this folder gets `/shutdown` on that port and a new server starts; another folder's server there is left alone. `run_server` ending with `SystemExit(1)` or an exception writes the marker and `server_start_failed`, a clean exit writes nothing, and the next `ensure_server(max_wait=0)` does not start again. With the model lock held, `no_model_wait` returns at once while a normal call waits; `/buffer` and `/search` with `no_model_wait` answer within about a second and save without `embedding`; the hook's requests carry the field and `--search`'s do not. A later save clears `save_failed`. A second `repair` while one runs answers "repair already running". `--search` gets the sanitized text. The Stop entry's second step gets what is left of `CHILD_TIMEOUT` |
| `TestBufferEndpoint` (*Redis*) | `role` user / claude store the prefixes of §3.16; the answer is the `save_memory` dict; Redis down → 503 with the hint |
| `TestSearchEndpoint` (*Redis*) | `{"text"}` starts with `# Recalled Memory Context`; `max_chars` limits it, its absence does not; an unreadable `since` → 400 with the `Error:` text; Redis down → 503 |
| `TestToolsEndpoint` (*Redis*) | Each of the seven tools returns the same text as the handler (Layer 3 assertions) with `nudge=1` and the same text without the reminder with `nudge=0`; an unknown name → `Error: unknown tool '<name>'`; a body that is not an object is read as `{}`; `search_memory` follows `context_max_chars` |
| `TestShutdown` | `/shutdown` with another `root` → 403; with its own `root` → `ok` (exit replaced by a fake) |
| `TestConcurrency` (*Redis*) | Saves and searches from 8 threads at once all succeed; two saves of the same text store one record |

### Layer 7: `tests/test_cli.py`

| Test class | What it covers |
|---|---|
| `TestServerDecision` | Healthy / other `code_version` / other `root` / no `root` and unverifiable; `/shutdown` first; never stops a process by the PID-file number; does not wait on a dead PID file |
| `TestServerStart` | Detach flags per platform, stderr to `server.log`, `-m n3mc_mcp.cli --run-server`; a child that exits early ends the wait, emits `server_start_failed` and writes the marker; no new start within 5 minutes; a later success clears both; a PID-file process still starting after 60 s is neither replaced nor duplicated (process creation faked) |
| `TestServerCwd` | The `cwd` of `_start_server`'s `Popen` is the data folder; run with this package's parent folder as the current folder, it is that folder |
| `TestStaleServerUnstoppable` | When our own old server does not stop (patched), `/health` is checked once more: `ok` → it is used, no answer → a server is started, the old server still answering → it is not used (`ensure_server` returns without a usable server, the hook saves directly and search prints `an old N3MC Lite memory server could not be stopped`) |
| `TestNoProxy` | With `HTTP_PROXY` pointing at another local server, `_get` reaches the N3MC Lite server and nothing reaches the proxy |
| `TestCommands` | `--search` → `/search` without `max_chars`, `--search --since/--until` passed through; an unreadable `--since` prints the `Error:` text to stderr and exits 2; `--buffer` → `/tools/save_memory?nudge=0`; `--list` → `list_memories`; `--recall-thread` → `recall_thread` with `--before` / `--after`; `--delete` → `delete_memory`; `--delete-session` → `delete_memories_by_session`; `--repair` → `repair_memory`; each prints the answer's text unchanged; `--since yesterday` and `--since 2026-13-01` print exactly the one `Error:` line of §4.3.1 to stderr and exit 2 (on Windows also `--until 9999-12-31` and `--since 1969-12-31`, which cannot be converted there; those two tests are skipped elsewhere), and `search_memory` / `/search` give the `Error:` text of §4.3.1 (400 for `/search`) |
| `TestServerPidAndIdentity` | `_write_own_pid` overwrites a PID file holding another number and creates a missing one; `run_server` calls it twice, the last time before listening; `_handle_other_port` with a PID-file server listening on another port whose `/health` reports this folder sends `/shutdown` to that port. After `redis_url_mismatch` was emitted, an answer of our own server whose `redis` matches clears it. `run_server` computes `code_version` before connecting to Redis and loading the model, and passes that value to `create_app(..., code_version=...)` |
| `TestForeignPort` | With another folder's server on the port: searches print the `port_conflict` placeholder, `--list` / `--delete` print the backend error, hook saves go in directly |
| `TestStop` | `--stop` writes the rules file (§12), removes `turn_id_*.txt` older than 30 days, rotates `audit.log` over 50 MB (threshold patched), prints nothing and does not stop the server. With the hook's `cwd` (or, without one, the working folder) = the home folder, `--stop` creates nothing in `.claude/rules/` (§12.4 step 1). **Project folder**: with `CLAUDE_PROJECT_DIR` naming another temporary folder, `--stop` creates the rules file there and nothing in the hook's `cwd`; without the variable it creates it in the hook's `cwd`; with the variable naming the home folder it creates nothing |

### Layer 8: `tests/test_mcp_client.py`

No model. The thin client's handlers are called as functions with the HTTP senders faked, plus one subprocess test.

| Test class | What it covers |
|---|---|
| `TestThinNames` | `n3mc-workingmemory`, `n3mc-mcp-lite` and `n3memorycore-mcp-lite` map to `n3mc_mcp.__main__:run`; `serverInfo.name` is `n3mc-workingmemory`; `pyproject.toml` declares version `2.3.4` and `mcp>=1.0.0,<2.0.0` |
| `TestThinTools` | `tools/list` gives the seven definitions of §5 (3) verbatim without a server; the instructions are the text of §5 (1) verbatim; the handler is registered with `validate_input=False` (or without it when refused) |
| `TestForwarding` | Each tool is sent as `POST /tools/<name>?nudge=1` with its arguments, and the answer's text is returned unchanged (byte for byte); `session_id` is filled for `search_memory` / `save_memory` only when missing (argument → `N3MC_SESSION_ID` → the process UUID, the same for every call); `agent_name` is filled (argument → `N3MC_AGENT_NAME` → `clientInfo.name` → empty; a blank argument with no other source becomes empty, never the spaces); an exception in the handler gives exactly `Error: <message>` + `_NUDGE_GENERIC`; no result has `isError` set; `importance: "nan"` reaches the server and gets Lite's JSON (no SDK validation error) |
| `TestThinNoServer` | With no server / still starting / start failed / another folder's server: `save_memory` saves directly (no `embedding` field, `warning` and `detail` of §4.6); the other tools return the texts of §4.6; Redis down too → the backend error JSON; `delete_memory` / `delete_memories_by_session` and `--delete` / `--delete-session`: not sent → "Nothing was deleted", completed → the normal answer, answer lost after the delete (timeout patched in) → `"status": "unknown"` |
| `TestRedisDisplayAndCodeVersion` | `redis_display` of a valid URL with user and password shows only host, port and db; of an unparseable URL (`redis://u:secret@host:abc/0`) gives `<unparseable redis_url>`, and neither `/health` nor the `redis_url_mismatch` notice (stderr, `notices.json`, `audit.log`) contains `secret`; `code_version` of the server equals the client's when nothing changed (also after a fill-in write) and is `stale` after `config.json` changes between `load_config()` and the start, then `ok` after the restart; `--stop-server`: stopped, none running, another folder's server, stop failed (exit 1): the request succeeded but the port stayed in use, and the request failed with the port still in use; a failed request after which the port became free is a stop (exit 0) |
| `TestThinStart` | `ensure_server` runs once in a background thread at start (`initialize` is answered while it is blocked, patched) and before every tool call; the entry never calls `/shutdown` |
| `TestThinNoModel` | Importing and running the thin client does not import `sentence_transformers` or `torch` (`sys.modules`); nothing is written to stdout outside MCP messages (captured): with empty stdin stdout is empty, and after `initialize` and `tools/list` it holds exactly the two answers (`serverInfo`, the instructions verbatim, seven tools) |
| `TestThinSubprocess` (*Redis*) | `n3mc-workingmemory` started as a child with the temporary `N3MC_DATA_DIR`, and with `HF_HOME` set to the real Hugging Face cache folder (resolved before the fixture replaces `HOME`; skipped when the model is not in that cache, so the test never downloads ~1.1 GB), and talked to with `mcp.client.stdio.stdio_client`: `initialize` within 2 s, seven tools, a `save_memory` then `search_memory` round trip through a real server on the test port; the server is still running after the client is closed, and the test stops it. The job of the client may also end the server (§3.15), so after the close the test stops the server if it still runs, and checks that the next CLI call starts it again if it is gone (either outcome passes) |

### Layer 9: `tests/test_context_limit.py`

No model, no Redis (rendering from prepared result rows).

| Test class | What it covers |
|---|---|
| `TestContextSize` | `context_size` counts UTF-16 code units (`😀` is 2) and each line break twice |
| `TestRenderLimit` | Without `max_chars` the output is unchanged (20 rows, over 10,000); an output that fits is identical to the unlimited one; over the limit the kept rows are the first rows in order, one more row would not fit, and the omission line with the right N follows the last kept normal row and comes before the weak heading; at 3 rows the text is cut and ends with the cut line; a 30,000-character parent document as the first hit is cut; notices and weak rows are kept by step 1; rows of Japanese and emoji stay within the limit; the MCP output keeps `_NUDGE_AFTER_SEARCH` at the end and counts it |
| `TestHookUsesLimit` | `--hook-submit` prints at most `context_max_chars` (default 9,500); a manual `--search` prints all rows |
| `TestConfigContextMaxChars` | Default 9500; `1999`, `10001`, `9500.0`, `"9500"` are ignored with `config_type`; `2000` and `10000` are accepted |

### Layer 10: `tests/test_coexistence.py`

Temporary `HOME` only.

| Test class | What it covers |
|---|---|
| `TestInit` | `--init` writes the two hooks with absolute forward-slash paths (quoted only when `shell_path` has to) and the `PERMISSION_RULES`; `shell_path` leaves a plain path and an 8.3 short name (`PROGRA~1`) bare, and double-quotes a path with a space, `'` or `&`, escaping `$` and `` ` ``; with the scripts folder under a folder named `O'Brien`, the hook is written quoted and recognised as ours; re-running writes nothing; a backup is made before a change; an invalid `settings.json` is left unchanged with exit status 1; our entry-point, `-m` and package-script forms are replaced, not duplicated (also written with backslashes) |
| `TestInitNonStringCommand` | Hook items whose `command` is null or a number are kept, and `--init` adds its own entries without ending in an exception |
| `TestKeepsOtherProducts` | Free's `n3mc-hook` / `n3mc-stop-hook` entries, Pro's `python ".../n3mc_hook.py"` entry and any other hook are kept and reported; Free's own matcher — its rules, written down here: the executable `n3mc-hook` / `n3mc-stop-hook` (with or without `.exe`), `-m n3memorycore.n3mc_hook` / `-m n3memorycore.n3mc_stop_hook`, or the script `n3mc_hook.py` / `n3mc_stop_hook.py` inside Free's package folder — does not match Lite's entries |
| `TestPluginEnabled` | With `enabledPlugins["n3mc-workingmemory@neuralnexusnote"]` true, `--init` still registers the hooks and the permission rules and prints the message of §12.8 step 3 |
| `TestPluginRegistersMcp` | `plugin.json` has the `mcpServers` entry of §8 (`uvx` pinned to the package version); `hooks.json` has `SessionStart` only; the marketplace lists the one plugin; `--init` never adds or removes an MCP server in `~/.claude.json` or `.mcp.json`; an `n3mc-workingmemory` entry there is reported as kept |
| `TestSeparateNames` | Default port 18524, data folder `~/.n3mc-workingmemory`, rules file `n3mc-lite-behavior.md`, PID file `n3mc-lite.pid`, commands `n3mc-lite*` — none equal to Free's (`18520`, `~/.n3mc`, `n3mc-behavior.md`, `n3mc*`) or Pro's (`18521`) |
| `TestRulesFile` | The rules file is written from the template with the `python -m n3mc_mcp.cli` form, or the `uvx` form with `--uvx`; a file equal to the other form's template is replaced (with backup); a hand-edited file is not replaced and gives `rules_md_edited:<hash>`; the first line is `<!-- n3mc-lite-behavior v2 -->` and the template says that of each Claude turn only the last message is saved; `_KNOWN_RULES_MD_HASHES` is `{"06240b36824257a4"}`, and a file with a known hash is backed up and replaced |

### Layer 11: `tests/test_shaping.py`

Only `TestSearch` and `TestEvidenceExcerpt` use the test Redis.

| Test class | What it checks |
|---|---|
| `TestCollapse` | Rows with the same content leave one row at the highest position. The ranking values (`score`, `filter_score`, `_version_group`) are those of the upper position; every other value (`id`, `session_id`, `agent_name`, `turn_id`) is the newest record's. A ranking value the upper row lacks is not carried |
| `test_short_answer.py` | Answered exchanges of the same question (§3.14 step 5a): reply tiers ("45" → 1; "120名です。ほかに確認しますか？" → 2; "どの件ですか？", "本館ですか？\n別館ですか？", "1.5倍ですか？" and no reply → 3); after "45", a later counter-question to the same question leaves the exchange with "45" as the representative, and the counter-question's exchange is neither a normal row nor a recalled turn; a newer answer ("46") wins; a question whose exchanges are all counter-questions or have no reply gives no normal row; a search for the question history still finds the question; identical rows that are not questions still collapse to the newest record; a reply split into chunks is judged by the end of the joined text; the replies are read inside the search's period |
| `TestSearch` (*Redis*) | Through `Database.search`: two records with the same content (saved in two exchanges) come back as one row, the newer one |
| `TestEvidenceExcerpt` (*Redis*) | With the answer at the start, middle or end of a 28-chunk parent, both the MCP `search_memory` text (`context_max_chars` 9,500) and the hook block contain the answer and the `Excerpt of this` line, within the limit. Chunk role prefixes are not shown and the stored parent text is unchanged. When the full text fits, it is shown whole. A parent row keeps its hit chunks in `_hit_texts`. With two parents and a weak row, each answer is there, the first hit chunk first. A short row is not changed |

### Layer 12: `tests/test_grounding.py`

Only `TestSearch` uses the test Redis. `TestSearch` sets `min_score` and `relative_min_score_ratio` to `0.0` so that only step 5b separates the rows.

| Test class | What it checks |
|---|---|
| `TestAskedTerms` | The words of the step 5b example questions, plus "ミレイは何歳？" → `ミレイ`, `歳`; "請求書の承認は誰がしている？" → `請求書`, `承認`; "Which GPU vendor do we use for inference?" → `GPU`, `vendor`. Also "実家の犬の好きなおやつは？" → `実家`, `犬`, `好`, `おやつ`; "Who approved the marketing budget?" → `approved`, `marketing`, `budget`; "Where are the database backups stored?" and "How long are database backups retained?" → `database`, `backups`; "How long does the CI pipeline take?" → `CI`, `pipeline`; "When will we upgrade numpy to 2.0?" → `numpy`, `2.0`; "When is the mobile app launching?" → `mobile`, `app`, `launching`. `asked_kind`: amount for いくつ, いくら and how many; duration for いつまで and how long; frequency for 頻度 and how often; time for いつ, 何時 and when; none for 名前 and where. None for an empty question, requests, a bare noun phrase, "今日の昼ごはんは何だった？" (hiragana before the topic marker), `Why …`, two sentences, a line break, or an English question of 15 or more words. `is_grounded`: "猫の名前はモカ" holds `猫` and `名前` but not `誕生日`; `node` and `NODES`; `ip` does not match `ship`; `ssid` matches `SSID`. An English question against a Japanese record, and a CJK word against a record without CJK, are not checked; `Pro` of "N3MC Pro のライセンスは？" is checked against a Japanese record. `grounding_check_enabled` defaults to `true` |
| `TestSearch` (*Redis*) | With "猫の名前はモカ。三毛猫で、朝5時に起こしに来る。" saved, "猫の名前は？" gives it as a normal row; "猫の誕生日はいつ？" gives no normal row and the record is the first weak row, marked `_weak`. With `grounding_check_enabled: false` it stays a normal row; so it does when its `cos_sim` is at least `vector_min_cos` plus the margin, and for a request ("猫の誕生日のお祝いの準備をお願いします"). When two records are both moved, no row appears twice among the weak rows |
| `TestAnsweredOrOnlyNear` | Pairs on one record, the first answered (in other words), the second only near: "実家の犬はコロという柴犬で、今年で九歳になる。" with "実家の犬の名前は？" / "実家の犬の好きなおやつは？" and "実家の犬は何歳？" / "実家の犬の名前の由来は？"; "「ミカン」の箱は玄関の左の棚にしまった。" with "ミカンの箱はどこ？" / "ミカンの箱はいくつある？"; "Nightly backups of the Postgres database are copied to an S3 bucket in us-east-1." with "Where are the database backups stored?" / "How long are database backups retained?"; "The CI pipeline runs on GitHub Actions and takes about 12 minutes per run." with "How long does the CI pipeline take?" / "Who maintains the CI pipeline?"; "仕事用のノートパソコンは ThinkPad X1 Carbon で、メモリは 32GB。" with "仕事用のパソコンのメモリは？" / "仕事用のパソコンはいつ買った？"; "The mobile app launch was moved to March 3 because the payment review was delayed." with "When is the mobile app launching?" / "Who approved the mobile app launch?". A naming phrase answers `名前` and `name`; a value of the asked kind is required (a count, a duration, a date) |
| `TestRefill` (*Redis*) | With limit 1 and a topic-only row ranked above a row that answers, the answering row is the normal row and the topic-only row is the first weak row. A moved row below the limit is not listed twice |

### Safe import path: `test_safe_path.py` (no model needed)

Every test that starts a process gives it a temporary data folder and a temporary home folder.

| Test | What it checks |
|---|---|
| `test_there_are_entry_modules` | The main module is one of the modules that end with `if __name__ == "__main__":`, and there are at least 3 of them |
| `test_entry_module_starts_with_the_safe_path_block` (once per entry module) | After the docstring, the first statements are `import os as _os`, `import sys as _sys` and the `if __name__ == "__main__":` block that deletes `sys.path[0]` |
| `test_files_in_the_current_folder_do_not_run` | In a folder that holds `argparse.py`, `shlex.py`, `queue.py`, `fastapi.py`, `pydantic.py`, `redis.py`, `numpy.py` and `uvicorn.py` (each writes a marker file and raises `ImportError`), `python -m n3mc_mcp.cli --help` prints the usage, exits 0 and leaves no marker |
| `test_without_the_block_they_would_run` | In the same folder, `python -c "import shlex"` writes the marker (so the test above is real) |
| `test_a_source_checkout_run_in_place_still_works` | From the repository root, without `PYTHONPATH`, `python -m n3mc_mcp.cli --help` exits 0 |
| `test_children_are_started_with_dash_P_outside_a_checkout` | `python_cmd()` is `[sys.executable, "-P"]` in another folder on Python 3.11 and later (`[sys.executable]` on 3.10), and `[sys.executable]` in the repository root |
| `test_no_child_is_started_without_python_cmd` | No module of the package contains `[sys.executable,` |

### Example runs

```bash
# Full suite
pytest tests/ -q

# Single layer
pytest tests/test_database.py -v

# Skip slow embedding tests
pytest tests/ -v -k "not TestEmbedding"
```

> **⚠️ The `slow` marker (optional)**: Heavy tests that load the embedding model can be excluded with `-k "not TestEmbedding"` as above. Alternatively, tag them with `@pytest.mark.slow` and register `slow` under `[tool.pytest.ini_options].markers` in `pyproject.toml`, then exclude them with `pytest -m "not slow"` (an unregistered marker raises `PytestUnknownMarkWarning`).

> **⚠️ Relationship to the Evidence Report**: A failing automated test does **not** block the §10 sign-off. The Evidence Report is the sole pass/fail gate for implementation completeness. The automated suite is an optional regression aid and must not trigger an endless fix-and-retry loop during the first build.

---

## Tests and completion criteria

- After changing code, run the tests that cover the changed parts. When verification of the whole of §9 is requested, run everything up to the regression tests on the dedicated test Redis Stack (`N3MC_REDIS_TEST_URL`) and the real-model tests (the `slow` marker).
- When a test fails, investigate the cause, fix it within the scope of the request, and run it again. Wait for a running test until it gives its result.
- The work is complete when every required test passes. Skipped tests, expected failures and tests not run are not counted as passed.
- The final report states the commands actually run, the numbers passed, failed and not run, and where the logs are. When something cannot be run because of the environment, it lists the unfinished items and the concrete reason.

## 10. Self-Evaluation (Evidence Report)

> Once implementation is complete, the AI runs the following checks autonomously and reports each item at ⭐⭐⭐⭐⭐. This is not a post-generation one-shot scorecard: run the §9 pytest suite first and report its result. Per §9, a failing test does not block this sign-off (the Evidence Report is the pass/fail gate), but every failing test is named in the report. MCP Lite is judged on *best-in-class behavior given the Redis-Stack + 7-day-TTL constraint set*.

> **How to run them (to save time)**: when the checks use a temporary data folder or a test Redis:
> - Prepare one temporary data folder, one resident-server port and one test Redis, and keep the resident server running across the checks. Do not recreate them or restart the server for each check (every start reloads the embedding model, about 20–30 seconds).
> - Run the checks that rewrite `config.json` last, together (changing settings can restart the server).
> - Make only the data folder temporary. Even when `HOME` / `USERPROFILE` are changed, keep `HF_HOME` pointing at the real model cache (`~/.cache/huggingface`), so the model (about 1.1 GB) is not downloaded again.
> - While fixing, run only the pytest files (§9) that concern the change; run the whole suite once, before this evaluation (as above).

> **How to call the tools in items 1–6**: call each tool **through MCP**, the way a user's call goes: the MCP entry (thin client, §4.6), the resident server, Redis. Setup registers MCP in the Claude desktop app only (Claude Code uses the hooks), so for these checks do one of the following. (a) Register the entry in Claude Code only for the checks: `claude mcp add n3mc-workingmemory -s user -- <absolute path of n3mc-workingmemory>`, ask the user to restart Claude Code (the template of §8), confirm that `claude mcp get n3mc-workingmemory` shows `Connected` and that the session has the seven tools of §4.3, run items 1–6, then remove the entry (`claude mcp remove n3mc-workingmemory -s user`) and tell the user. (b) Ask the user to run items 1–6 in the Claude desktop app, which has the entry, and to paste the results. **Do not switch to the CLI.** Claude Code may ask for permission for a tool (for example `delete_memories_by_session`): approve it. Name the path used for each item in the report (Claude Code over MCP, or the Claude desktop app). Item 1 (d) is a microbenchmark of the server-side functions, and the Redis-down check of item 1 uses the MCP entry of item 10 (see item 1). Item 10 also checks the MCP entry in a temporary folder.

1. **Latency & process health**: measure separately: (a) the MCP entry's answer to `initialize` (recorded); (b) the time from the server start until `/health` answers (recorded; the library import takes about 10 s, §3.9); (c) the first search after the model has loaded (recorded); (d) the median of 10 later searches, as server-side processing (embedding + Redis KNN/BM25 + ranking, measured with a microbenchmark that calls the `processor` / `database` functions directly). **Pass: (d) ≤0.5 s on CPU.** (a)–(c) depend on the PC and are reported, not judged. Also confirm that calling any tool while Redis Stack is down does **not** crash the server — it must return the "start Redis Stack" hint. Check this with the MCP entry of item 10 (a temporary data folder whose `redis_url` is the test Redis of §9): `docker pause redis-stack-test`, call a tool, then `docker unpause redis-stack-test`. **Never stop or pause the user's Redis**: its persistence is off (§3.4), so a restart erases every memory. (Also confirm the PID file is created while the server runs, and that after `config.json` is edited the next call starts a new server.)

   > **⚠️ Interpreting the measurement**: "≤0.5 s steady state" is a target for **pure server-side processing** (embedding generation + Redis KNN/BM25 + ranking). Measured *through* an MCP client (e.g. Claude Code), the **JSON-RPC round-trip plus client-side LLM processing time is added on top**, and the end-to-end median can be **5–10 s** (this is not a spec violation). To measure the pure server side, use a microbenchmark that calls the `processor`/`database` functions directly. Also note, per §3.9, that the model load is backgrounded, so **a call that arrives before the background load finishes waits at most 20 s** (`MODEL_WAIT_SECONDS`, §3.9) and then runs keyword-only with the "still loading" notice; the first call after the model is loaded takes a few seconds.

2. **Real-person recall test (historical data)**: Save a passage about a real historical figure via `save_memory`, then search for that figure's name with `search_memory`. Pass criterion: the saved record appears in the **top-3 results**.
   - Japanese example: "坂本龍馬" (Sakamoto Ryoma)
   - English example: "Abraham Lincoln"

3. **Fictional-setting test (creative world-building / parent-document contract)**: Save a passage **≥400 characters** containing made-up names/places/terms via `save_memory`, then retrieve it with `search_memory`. Pass criterion: **every section of the saved text is restored byte-for-byte**. Per §3.11's parent-chunk design, even though search hits land on chunks, the response must substitute the verbatim full text fetched from `doc:<parent_id>`. Code blocks inside a Claude response are replaced with `[code omitted]` per the purification contract.
   - Japanese example: "Floating city Shiranui (fictional setting sheet)"
   - English example: any fictional character, city, or proper noun

4. **FTS punctuation + CJK tolerance test**: Save Japanese text containing brackets or punctuation (e.g. `架空の惑星「アルファ9」の気温設定`) via `save_memory`, then search with a query that drops the brackets (e.g. `アルファ9 気温`) **and with a query that keeps CJK punctuation** (e.g. `「アルファ9」の気温は？`). Pass criterion: the record shows up in the **top-3 results** for both. This verifies that §3.7's punctuation stripping and CJK bigram expansion are applied consistently on both the save side and the query side.

5. **Complete-recording test**: Confirm that any non-empty input is recorded — the legacy "skip if under N chars", "skip boilerplate", and "noise pattern" filters must **not** exist.
   - A 2-character string (e.g. `はい` / `ok`) passed to `save_memory` **is saved**.
   - Stock replies (`ok`, `yes`, `thanks`) passed to `save_memory` **are saved** (exact duplicates may be rejected server-side — if so, retry with a different string).
   - An updated fact (e.g. `The project budget is 100 dollars.` then `The project budget is 120 dollars.`) **is saved as a new entry** (no `near_duplicate`), and `search_memory` for it lists both with `saved=` times.
   - Empty or whitespace-only input is rejected with `empty content`; input with no visible character (e.g. `\x00`, a lone `U+200B`) is rejected with `empty content (no visible characters)` (§3.13).

6. **Bulk-delete-by-session test (`delete_memories_by_session`)**: Confirm that working memory belonging to a finished project/task can be wiped without waiting for the 7-day TTL.
   1. Pick a unique `session_id` (e.g. `eval-cleanup-YYYY-MM-DD`) and call `save_memory` several times under that session_id, covering **multiple shapes**:
      - a short single record (a 2–10-char string such as `了解です` / `noted`; use a string not saved in item 5, which an exact-duplicate check would reject)
      - a medium single record (a few dozen to a few hundred chars carrying one fact)
      - **a long body that exceeds `chunk_threshold` (default 400)** — the server auto-splits it into a parent document (`doc:<uuid>`) plus child chunks.
   2. Before deletion, confirm via `search_memory(query=..., session_id=<the test session>)` that the records are retrievable, and via `list_memories` that the parent shows the `[doc×N]` tag.
   3. Call `delete_memories_by_session(session_id=<the test session>)` **once**. The response must take the form `{"status": "deleted", "session_id": ..., "documents_deleted": D, "chunks_deleted": C, "singles_deleted": S, "deleted": D+C+S}`. Verify the numbers reconcile with what was inserted (parent + every child chunk must cascade out together).
   4. Immediately re-run `search_memory` against the same session_id and confirm **zero results** for the previously inserted content. Records under other session_ids must be unaffected — the operation is a hard, session-scoped delete, not a soft demotion.
   5. **Idempotency check**: call `delete_memories_by_session` again with the same session_id; the server must respond `{"status": "not_found", ..., "deleted": 0}` cleanly — no errors, no crashes.
   6. **Pass criterion**: insertion count matches the server's `deleted` total, parent→chunk cascade is complete, no collateral effect on other sessions, and the second call is a safe no-op. **This is an irreversible operation. Run this test only against a dedicated test session_id; never against a production session_id.**

7. **Hook integration (adapted from Free §6 test 7)**: verify within Claude Code:
   1. **Global hook registration is in place** (mandatory gate). Run:
      ```bash
      python -c "import json,os; s=json.load(open(os.path.expanduser('~/.claude/settings.json'),encoding='utf-8')); h=s.get('hooks',{}); p=s.get('enabledPlugins',{}).get('n3mc-workingmemory@neuralnexusnote'); ok=lambda ev,names: any(any(n in c.get('command','').lower() for n in names) for e in h.get(ev,[]) for c in e.get('hooks',[])); assert not p, 'the plugin is enabled: its MCP entry runs the PyPI code, not this installation (Method A step 3)'; assert ok('UserPromptSubmit',('n3mc-lite-hook','n3mc_mcp.lite_hook')), 'UserPromptSubmit hook missing'; assert ok('Stop',('n3mc-lite-stop-hook','n3mc_mcp.lite_stop_hook')), 'Stop hook missing'; assert any(r.endswith('-m n3mc_mcp.cli --search *)') for r in s.get('permissions',{}).get('allow',[])), 'permission rules missing'; print('OK')"
      ```
      Pass: prints `OK`. It requires the hooks written by this installation's `--init`; an enabled plugin fails it, because the plugin's MCP entry runs the PyPI code instead of the generated one (Method A step 3). If it fails, the implementation is not complete: run `n3mc-lite --init` (§12).
   2. **UserPromptSubmit**: from a Claude Code session opened **outside the install folder** (e.g. `~`), send a message and confirm that `# Recalled Memory Context` is in that turn's context, and that the previous reply and the message are saved (`python -m n3mc_mcp.cli --list` shows `[claude] …` and `[user] …` records). Outside the install folder is essential: inside it, a missing global registration could be hidden.
   3. **Stop**: after the reply of that session, confirm that the reply is saved (`[claude] …`, same `turn_id` as the `[user]` record — check with `--recall-thread <turn_id>`), and that the project's `.claude/rules/n3mc-lite-behavior.md` starts with `<!-- n3mc-lite-behavior v1 -->`.

8. **Complete recording through the hooks (adapted from Free §6 test 9)**:
   - Pass a 2-character reply as `last_assistant_message` to `--save-claude-turn` and a 5-character prompt to `--hook-submit` (hook JSON on stdin): both are saved, as `[claude] …` and `[user] …`.
   - A routine prompt (`ok`, `yes`, `thanks`) is saved every time it is sent, once in each exchange: hook saves reject exact duplicates only within the same `turn_id` (§3.16).
   - Every hook call writes an `audit.log` record, also when the save fails. **Check the failing save in a temporary data folder whose `redis_url` is the test Redis of §9**: `docker pause redis-stack-test` for one hook call, then `docker unpause redis-stack-test`. **Never stop or pause the user's Redis**: its persistence is off (§3.4), so a restart deletes every memory.
   - A long, uniformly formatted reply (a settings text of 12 items, about 2,000 characters) is saved as one parent document `[claude] …` with chunks `[claude i/N] …`, and `--search` returns it in full as one `[doc×N]` hit. An almost identical settings text (a few values changed) in another exchange is saved too, and both versions are shown with the newer first.

9. **Fully automatic saving (adapted from Free §6 test 10)**:
   1. Note the newest records with `python -m n3mc_mcp.cli --list`.
   2. Have **3 or more turns** of conversation in Claude Code. Claude must **not** call `--buffer` at any point.
   3. `--list` again: every turn has its `[user]` and its `[claude]` record, also when a message repeats an earlier one, with one `turn_id` per turn.

10. **MCP thin client (like N3MC MCP Pro §6 test 20)**: in a temporary data folder (`N3MC_DATA_DIR`) whose `config.json` has a `server_port` of its own and the **test** Redis as `redis_url` (`redis://localhost:6390/0`, §9 — a temporary `config.json` has another `owner_id`, and its records in the real Redis would block the same texts for the real owner, §3.8), start `n3mc-workingmemory` as a child process with `N3MC_DATA_DIR` set and `N3MC_AGENT_NAME=test-client`, and talk to it over stdio with the `mcp` client (`mcp.client.stdio.stdio_client`, `ClientSession`):
    1. `initialize` and `tools/list`: the seven tools of §4.3 are listed with the definitions of §5 (3), and the instructions are the text of §5 (1). Everything the child wrote to stdout was MCP messages (no parse error).
    2. With the temporary server stopped, call `search_memory`: the server is started and a result is returned. Then start a second MCP entry while the server runs and record how long `initialize` takes (not judged; Layer 8 `TestThinNoModel` checks that the entry loads no model). Both entries share one server (one PID file, one process).
    3. Save with `save_memory` and find it with `python -m n3mc_mcp.cli --search` (same `N3MC_DATA_DIR`); save with `--buffer` and find it with `search_memory`. The `save_memory` record has `agent_name` `test-client` (when the call passes none) and no role prefix.
    4. `list_memories`, `recall_thread`, `delete_memory`, `delete_memories_by_session` and `repair_memory` return the texts of §4.3 (Layer 3).
    5. Stop the server (`/shutdown`), block its start (an occupied port), and call `save_memory`: the record is saved without a vector with the `warning` / `detail` of §4.6; `search_memory` returns `Error: memory backend unreachable. …`; the entry keeps running.
    6. Close the MCP entry: the server (when one runs) is still running (`/health`). Stop it afterwards with `/shutdown` and delete the temporary folder. On Windows the Python `mcp` stdio client used by this test may end its process tree through a Job Object when it closes, so the server may end too (§3.15). Step 5 blocked the port, so a server start failed and left the marker `server_start_failed` in the data folder; while it is less than 5 minutes old, no server is started again (§3.15), so delete the marker first. If the server is gone, check that the next CLI call starts it again; if it still runs, stop it with `/shutdown` as above. Either outcome passes.
    Do **not** register the MCP entry in Claude Code or in the real desktop app configuration for this test.

11. **Context size limit (like N3MC-Pro §6 test 19)**: in a temporary data folder whose `config.json` has `context_max_chars: 4000` and its own `server_port`, against the **test** Redis, save 30 records of 300–400 characters about the same subject (the same text with a few words changed in each) with `--buffer`. Run `--hook-submit` with a `UserPromptSubmit` JSON whose `prompt` asks about that subject, a manual `--search` with the same question, and the MCP `search_memory` with it. The stdout of `--hook-submit` and the `search_memory` text are each at most 4,000 as `context_size` counts it (§3.17), have fewer rows than the manual search and contain `lower-ranked match(es) omitted to keep this block within the context limit`; the manual `--search` prints every row and no such line. Then save one parent document of 20,000 characters on the same subject and repeat the hook search: the output still fits. When that document is in the output, it appears as an excerpt (`_(Excerpt of this …)_`, §3.17 step 2) instead of its full text; the output ends with `_(cut here to keep this block within the context limit.)_` only when it does not fit even with the excerpt.

> Items 1–9 run in the real installation with the user's Redis (items 1–6 through the MCP tools of Claude Code), except the Redis-down check of item 1 and the failing-save check of item 8 (test Redis).
>
> **Items 7–9 check the hooks, which setup registers in Claude Code: run them in the Claude Code session, the way a user's turn goes.** Items 1–6 run through MCP ("How to call the tools in items 1–6" above); the pytest suite covers the hooks' code as well (§9 Layer 5). Items 7–9 run in the real installation; a check that must make a save fail uses the test Redis of §9, never the user's Redis. Items 10 and 11 use a temporary data folder and their own port.

---

## 11. Save guarantees and the limit of the MCP protocol

> **Stated up front as a design premise**: this server can persuade the LLM to save and search via MCP, but **whether the LLM actually calls those tools cannot be enforced at the MCP-protocol level**. This is not an implementation defect — it is a limit of what an MCP server is allowed to do.

> **Claude Code is not limited by this.** In Claude Code the hooks save every message and reply and search with every message (§12), whatever the model decides — the guaranteed save this section describes as out of reach for MCP. This section applies to applications without hooks (the Claude desktop app and other MCP clients), which use the thin client of §4.6.

### The three persuasion levers an MCP server has

1. **The `description` field of each tool in `tools/list`** — visible to the LLM on every turn.
2. **The `instructions` field** — sent once to the client at session start.
3. **`tools/call` response text** — read by the LLM whenever it does call a tool. (See §4.3: each tool's response ends with a short reminder that re-anchors the auto-save discipline mid-turn.)

This spec uses all three. Even so, **whether the LLM follows through is non-deterministic**. Compliance depends on:

- the model's own training and tool-calling bias,
- the MCP client's prompt construction (some clients summarize or drop the `instructions` field),
- competing instructions from the user prompt, the project's `CLAUDE.md`, etc.

### What this looks like in practice

Most turns auto-save correctly. But **short answers, fact-correction turns, and turns where the LLM is heavily focused on the user's question** sometimes skip the save. The behavior is hard to evaluate automatically, so it is not part of the §10 Evidence Report. "If it skipped, it stays skipped" — you don't notice until the next session, when you find the fact missing.

### Two paths when guaranteed save matters

When you cannot rely on the LLM's voluntary discipline, **only these two paths exist within the MCP framing**:

**Path 1: ask the LLM explicitly in your prompt** (operational workaround, immediate)
- Write `"save this to N3MemoryCore"` / `"record this in memory"` into the prompt.
- LLMs almost always honour explicit user requests.
- **Pros**: zero infrastructure, works today, works with every MCP client.
- **Cons**: cognitive load on the user (you must remember to say it; not auto).

**Path 2: bypass MCP and orchestrate against the first-party Anthropic Messages API** (architecture change)
- Drop the MCP path entirely and drive `messages.create` `tool_use` directly from your own application code.
- You can then make `save_memory` fire deterministically every turn regardless of what the LLM "decided" to do.
- **Pros**: deterministic — code does what code is written to do; saves are guaranteed.
- **Cons**: you have to write that orchestration application; you step outside MCP clients (Claude Code, etc.).

In short, **the convenience of "let MCP + the LLM handle it" and the guarantee of "every turn saves" sit at opposite ends of a tradeoff** — picking either side means giving up the other. The most this server can do is "pack the response with persuasion to make the LLM want to comply"; any stronger guarantee is, by spec, the user's or the client implementer's choice.

---

## 12. Claude Code Hooks

The flow is N3MC-Free's (§4, §4.5, §5 of the Free specification), with Lite's names, Lite's save rules (§3.16) and Lite's search (§3.14). It is written out here in full, because the code is generated from this document only.

> **🛑 Hook registration is a mandatory automated step.** The most common reason cross-session memory "does not work" after a successful-looking install is that the implementing AI tested the CLI and then left the `~/.claude/settings.json` hook block to the user. Method A ends with `n3mc-lite --init` (§8); the gate of §10 item 7.1 must print `OK` before the setup is reported as complete. (Plugin users get the hooks from the plugin.)

### 12.1 What the hooks do

| Hook | Entry point | Steps (each step is a synchronous `subprocess.run`, never `Popen`) |
|---|---|---|
| `UserPromptSubmit` | `n3mc-lite-hook` (`n3mc_mcp/lite_hook.py`) | Step 0: append the audit record. Then `python -m n3mc_mcp.cli --hook-submit` with the same stdin; its stdout is the hook's stdout (Claude Code puts it into the turn's context) |
| `Stop` | `n3mc-lite-stop-hook` (`n3mc_mcp/lite_stop_hook.py`) | Step 0: append the audit record. Then `python -m n3mc_mcp.cli --save-claude-turn` with the same stdin, then `python -m n3mc_mcp.cli --stop` with the same stdin (for `cwd`, §12.4) |

- `python` here is the hook's own `sys.executable`. The hook entries pass `--uvx` on to both `cli` calls when they were started with `--uvx` (§8).
- **Why synchronous**: `--repair` must finish before the search, and the search must have printed before control returns to Claude Code, or Claude does not see it (Free §5.2).
- **Time limit**: the hook entries are registered with `"timeout": 60` (seconds) in their `settings.json` / `hooks.json` entries, so Claude Code ends a hook that hangs; with the rules above a hook normally takes a few seconds. Not measured: Claude Code's own default when no `timeout` is given. Each step runs with a child timeout, and **the steps of one entry share `CHILD_TIMEOUT = 55` seconds** (each step gets what is left, at least 1 s), so the Stop entry's two steps end within the 60 s it is registered with. On a timeout the stdout already printed is kept.
- **Exit status**: both entries always exit 0. An error is one line on stderr. A hook that fails is shown to the user by Claude Code on every message, and a non-zero `UserPromptSubmit` can block the prompt; the text is already safe in `audit.log`. (Free exits with the status of `--hook-submit`; Lite does not: in Lite the hook never fails.)
- Total processes per turn: `n3mc-lite-hook` + 1 (`--hook-submit`), `n3mc-lite-stop-hook` + 2 (`--save-claude-turn`, `--stop`).
- The UTF-8 reconfigure block of §3.13 (1) runs at module top of both entries and of `cli.py`, before the first `sys.stdin.read()`.

### 12.2 `audit.log` (Step 0)

- One JSON line per hook call: `{"ts": <UTC ISO 8601>, "hook": "UserPromptSubmit" | "Stop", "raw": <the first 4,096 characters of stdin>, "payload": <the parsed JSON in full>}`; when stdin is not JSON, `payload` is `{"raw": <the whole stdin>}`. Written with `ensure_ascii=False`, UTF-8, append mode, **before anything else**, by the entry itself (not by a subprocess).
- Other records in the same file: `{"ts", "hook": "UserPromptSubmit", "stage": "skipped", "reason": "system_prompt"}`, `{"ts", "hook": "UserPromptSubmit", "stage": "transcript_unreadable", "reason": "<short reason>"}`, and the notices of §3.15.
- A failing write goes to stderr and never stops the hook.
- The entry puts this line's `ts` in the environment variable `N3MC_AUDIT_TS` of its child steps (`cli`), also when the write failed. A hook save counts its TTL from this time (§12.6).
- `--stop` renames `audit.log` to `audit.log.1` (replacing an older one) when it is larger than 50 MB.
- `audit.log` holds every prompt and reply in full, including code blocks and pasted text. It is the last-resort copy for a message that could not reach Redis; nothing reads it back into the memory (§7).

### 12.3 `--hook-submit`

Input: the UserPromptSubmit JSON on stdin (`session_id`, `transcript_path`, `cwd`, `permission_mode`, `hook_event_name`, `prompt`, and keys added by newer Claude Code versions, which are ignored). `message` is accepted as an alias of `prompt`. When stdin is not JSON, the whole stdin is the prompt.

1. **Clean**: pass the whole parsed JSON through `sanitize_surrogates` (§3.13 (2)).
2. **Text**: `_extract_text(prompt)` — a string `prompt` is a multimodal array **only when it parses as a non-empty JSON array whose elements are all objects with a string `type` key**; then the text is the `text` of its `type == "text"` parts joined with `\n`. Any other string is the user's own text, unchanged (`[1, 2, 3]` stays `[1, 2, 3]`). A list `prompt` is read the same way.
3. **System inputs**: when the text starts with one of `_SYSTEM_PROMPT_PREFIXES = ("<task-notification>", "<agent-message from=", "<system-reminder>")`, write the `skipped` audit record, print `# Recalled Memory Context\nSource: N3MC Lite (7-day working memory)\n\n_No memories found._\n`, and stop: no repair, no save, no search, and **no new `turn_id`** (Claude's reply to that input belongs to the current exchange).
4. **Server**: `ensure_server(cfg, max_wait=0)` (§3.15). **The hook never waits for a server start**: when no healthy server answers, it starts one in the background (unless one is starting or the 5-minute back-off applies) and goes on at once without a server (direct save, placeholder search). Waiting up to 60 s for a start, plus the first `uvx` fetch of the plugin, would make the user wait to send. `ensure_server` takes `max_wait` (default 60, which the CLI keeps): it limits the poll of "PID file handling" and of "Starting the server" step 2. The Stop hook (`--save-claude-turn`) does the same. **Nor does the hook wait for the model**: its `/buffer` and `/search` requests carry `"no_model_wait": true` (§3.9, §4.5).
5. **Repair**: when a server is in use, `POST /repair` `{}` (one batch: `ensure_index()` and up to 200 missing vectors, §3.10) with a timeout of 10 s. A failure or a timeout is one stderr line. Without a server, skip.
6. **Previous reply**: read Claude's previous reply from `transcript_path` (12.5). When there is one, save it with `role = "claude"` and the `turn_id` in `turn_id_<session>.txt` (the previous exchange; when the file is missing, a new UUIDv4 that is written to the file) — §12.6. When the Stop hook already saved it, the save is answered `duplicate` and nothing is stored twice.
7. **New exchange**: make a new `turn_id` (UUIDv4) and write it to `turn_id_<session>.txt` — also for an image-only prompt.
8. **Search**: when the text is not empty, `POST /search` with `query` = the text, `session_id` = the hook's `session_id`, `max_chars` = `context_max_chars`, and print the answer's `text`. Empty text (image-only): print `# Recalled Memory Context\nSource: N3MC Lite (7-day working memory)\n\n_No memories found._\n`. Without a server, or on an error: print the placeholder of 12.7. **An exception in the search or its rendering does not skip step 9**: catch it, also while building the placeholder (reading and writing `notices.json`), print `# Recalled Memory Context\nSource: N3MC Lite (7-day working memory)\n\n_(memory search unavailable: <ErrorType>)_\n`, and save the message. Otherwise the message would not be saved (the new `turn_id` was already written in step 7).
9. **Save the message**: when the text is not empty, save it with `role = "user"` and the new `turn_id` (§12.6).

- Every record of this hook has `agent_name = "claude-code"` and `session_id` = the hook's `session_id`.
- The search runs **before** the message is saved, so the message never finds itself.
- Image-only prompts: steps 5–7 still run; steps 8 and 9 print the empty block and save nothing.

### 12.4 `--save-claude-turn` and `--stop`

**`--save-claude-turn`** reads the Stop JSON (`session_id`, `stop_hook_active`, `last_assistant_message`), applies `sanitize_surrogates`, and, when `last_assistant_message` is not empty, saves it with `role = "claude"` and the `turn_id` from `turn_id_<session>.txt` (when the file is missing, a new UUIDv4 that is written to the file) — §12.6. The file is not cleared (the next `--hook-submit` overwrites it). **Read `turn_id_<session>.txt` before loading the config and before checking the server (`ensure_server`)** (the new UUIDv4 for a missing file is also made and written then). Starting or replacing the server can take time; if the next message's `--hook-submit` writes a new `turn_id` to the same file meanwhile, this reply would be saved under the next exchange's `turn_id`. **Why the new UUID is written**: the hook's exact-duplicate check works only within one `turn_id` (§3.16). If Stop saved a reply under a new UUID without a file and did not write it, the next `--hook-submit` would recover the same reply from the transcript (step 6) under another new UUID, and the reply would be saved twice (for example the first reply right after `--init`). If Stop fires twice in one exchange, the second save is a `duplicate`. Prints nothing to stdout.

**`--stop`** (session-end housekeeping; it does **not** stop the server — `--stop-server` does, §13):

1. Prepare `<project>/.claude/rules/n3mc-lite-behavior.md` (§12.9). `<project>` is the value of the environment variable `CLAUDE_PROJECT_DIR` when it is set and names an existing folder (Claude Code sets it for the hook commands it starts, plugin hooks included: the root of the project the session was started in; on Windows it is written with forward slashes, e.g. `C:/Users/you/work`; the hook entry's children inherit it). Otherwise it is `<cwd>`: the `cwd` of the Stop hook's JSON, which `n3mc-lite-stop-hook` passes on to `--stop` on stdin as it does to `--save-claude-turn`; without it, the process's working folder. **When `<project>` is the home folder**, skip this step: `~/.claude/rules/` would apply to every project. **Why the project folder**: the hook's `cwd` is the session's current working folder, a subfolder after Claude has `cd`ed into it, so with the `cwd` alone `--stop` would also create rules files in subfolders. A rules file in a subfolder is loaded whenever Claude reads files in that folder, on top of the project's own file, and it stays after this product is uninstalled. Rules files already in subfolders (created by an earlier version) are left alone: `--stop` does not search the user's folders.
2. Delete `turn_id_*.txt` files in the data folder whose modification time is more than 30 days old.
3. Rotate `audit.log` when it exceeds 50 MB.
4. Exit 0 and print nothing. Errors in steps 1–3 are one stderr line each.

`turn_id_<session>.txt`: `<session>` is the hook's `session_id` with every character outside `[a-zA-Z0-9_-]` replaced by `_`, cut to 64 characters; `turn_id.txt` when there is no `session_id`. The value comes from the hook's JSON and must never reach the file system unchanged.

### 12.5 Previous reply from the transcript

Free's rule, unchanged. `transcript_path` is the session's JSONL transcript. Read at most its last 5 MB (seek from the end) and walk the lines backwards. **A line ends only at LF** (`data.split(b"
")`, then drop one trailing CR): do not use `str.splitlines()`, which also cuts at U+2028, U+2029, U+0085 and the other Unicode line breaks — JSON keeps those characters unescaped inside a string, so a reply containing one would be cut into lines that are not JSON and would not be recovered. A first line cut by the 5 MB seek, and any other line that is not JSON, is skipped:

1. Skip lines that are not JSON objects, lines with `isSidechain: true`, and lines whose `type` is neither `user` nor `assistant`.
2. Skip `user` lines that are not a real prompt: `isMeta: true`; `message.content` with no string and no `type: "text"` part (`tool_result` only); text starting with `[Request interrupted by user`, `<command-`, `<local-command-`, or one of `_SYSTEM_PROMPT_PREFIXES`.
3. Skip the current prompt itself — **the trailing line only**: the newest `user` or `assistant` line of the walk is skipped when it is a real prompt whose text is the new prompt. An older real-prompt line ends the walk even when its text is the same.
4. The first `assistant` line with a non-empty `type: "text"` part gives the answer: its **last** non-empty text part (`thinking` and `tool_use` parts are ignored). If another real prompt is reached first, there is no previous reply.

Any failure (missing path, unreadable file, unexpected structure) means "no previous reply": write the `transcript_unreadable` audit record and go on. The transcript is a recovery source only and never makes the hook fail. **Why the last text block**: Claude Code's Stop input carries only the final text block of a reply, so the same block makes the duplicate rule skip what Stop already saved.

### 12.6 Saving from a hook

0. **The time the TTL counts from** (`written_at`, UNIX seconds): for the message and for Stop's `last_assistant_message`, the time in `N3MC_AUDIT_TS` (§12.2). For a previous reply recovered from the transcript (§12.5), it is decided with the `timestamp` of that reply's transcript line (`t`). Only one Stop line can belong to that reply. Among the lines in the last 2 MB of `audit.log` whose `hook` is `Stop`, whose `payload.session_id` is the same and whose `ts` has a UTC offset, it is, with `t`, the earliest line at or after `t − 5` seconds, and without `t` (or with one that has no UTC offset), the newest line. Its `ts` is used only when its `payload.last_assistant_message`, with lone surrogates replaced and trimmed, is exactly the reply's text, and, with `t`, the `ts` is no later than `t + 60` seconds. Otherwise, with `t`, `written_at` is `t`; without `t`, the reply is not saved, and `{"hook": "UserPromptSubmit", "stage": "skipped", "reason": "previous_reply_time_unknown"}` is written to `audit.log`. When `N3MC_AUDIT_TS` is missing or has no UTC offset, `written_at` is not sent for the message and Stop's reply. When `ttl_seconds − floor(now − written_at)` is 0 or less, `save_memory` saves nothing and answers `{"status": "expired", "saved": false}`; otherwise it writes the guard, the records, the parent and the chunks so that they all expire at the end time `written_at + ttl_seconds` (§3.8 (A) step 4; the time spent on the embedding does not lengthen it). Without `written_at` (MCP and CLI saves), or with a value that is not a number, not finite, or in the future, the records expire `ttl_seconds` after the write. Why: the save in the promise "deleted 7 days after it was saved" is the moment the text reached N3MC and was written to `audit.log`. A reply that the Stop hook failed to save and that the next message recovers hours later still lasts no more than 7 days from then. A reply whose time is not known must not get 7 days from now: when an old session is resumed (after its Stop line was rotated away or left the last 2 MB), a reply past its 7 days would stay another 7 days. Why one line and an exact match: the recovered reply is the last one before the current prompt, and its own Stop line, when there is one, comes within seconds after it, so it is the first Stop line after `t` (or the newest one). Matching a part of the text, or taking any later line, lets another turn's Stop line (a short reply such as `OK` repeated in the same session, or a longer one that contains it) give a reply past its 7 days another 7 days. With these rules the time can move later than `t` by at most 60 seconds, and without `t` it is never later than the reply's own Stop line.
1. **Through the server**: `POST /buffer` with `content`, `role`, `agent_name = "claude-code"`, `session_id`, `turn_id` and `written_at` (when there is one) (§4.5). `saved`, `duplicate`, `skipped_code` and `expired` are final. An `error` answer is one stderr line (for example `empty content`).
2. **Redis unreachable** (`/buffer` answers 503): do not try a direct save. Emit `redis_unreachable`: `N3MC Lite could not reach Redis, so a message was kept only in <audit.log path>. ` + `backend_hint(redis_url)` (§3.9 item 4).
3. **No server or another failure** (no usable server after `ensure_server`, connection error, timeout, another HTTP status): **direct save** of §3.16 (`embed=False`), same `role`, `agent_name`, `session_id`, `turn_id`, `written_at`. When it fails because Redis is unreachable (`redis.ConnectionError` / `redis.TimeoutError`, or the connect check of §3.9 fails), emit `redis_unreachable` as in step 2. Any other exception: emit `save_failed` (`A record could not be saved (<ErrorType>: <message>). Current memories may be lost.`).
4. A save that ends `saved`, `duplicate` or `expired` clears `redis_unreachable` and `save_failed` (without the second, one failed save would leave `save_failed` shown once a day for good).
5. Nothing is queued for resending; `audit.log` already holds the text.

### 12.7 Search output (`/search`, `--hook-submit`, `--search`)

The server renders (`context.py`):

```markdown
# Recalled Memory Context
Source: N3MC Lite (7-day working memory)
Search query: <query>

> ⚠️ N3MC notice: <message>

_If several versions of the same content appear, the one with the newest `saved` time is the current one._

### [doc×3] [<id>] turn=<turn_id> score=0.812 saved=2026-11-13 10:34 (UTC+0900)
[claude] <content>

---

### [<id>] turn=<turn_id> score=0.640 saved=2026-11-13 10:33 (UTC+0900)
[user] <content>

#### Possibly related (weak matches — may be unrelated)

### [<id>] turn=<turn_id> score=0.412 saved=2026-11-12 21:15 (UTC+0900)
<content>
```

- The first line is `# Recalled Memory Context`, the second `Source: N3MC Lite (7-day working memory)` (N3MC Free and Pro hooks print the same heading; this line is what the MCP instructions look for, §5 (1)), the third `Search query: <query>` (the query as searched: cut to `search_query_max_chars`, line breaks replaced by spaces), then an empty line, then **exactly the `search_memory` text of §3.14** — notices (§3.15 "Where notices are shown"), version sentence, rows, weak part, or `_No memories found._` — without the reminder. The CLI prints the block followed by one line break.
- With `max_chars` (the hook), the limit of §3.17 applies; without it (manual `--search`), the block is complete.
- **Degraded-state placeholders** (printed by the CLI itself, not limited): `# Recalled Memory Context` + `Source: N3MC Lite (7-day working memory)` + empty line + the due `notices.json` notices (if any) + one of:
  - no usable server: `_(memory search unavailable: <reason>)_` with the reasons of §4.6 ("the memory server is still starting (…)", "the memory server could not start; see <server.log path>");
  - another folder's server on the port: `_(memory search unavailable: another N3MC folder's server is using port <port>)_`;
  - `/search` answered 503 (Redis unreachable): `_(memory search unavailable: <hint>)_`, and the notice `redis_unreachable` is emitted;
  - any other error: `_(memory search unavailable: <ErrorType>: <message>)_`.
- The CLI prints something on **every** call, so Claude always sees the state of the memory.

### 12.8 `--init`

`n3mc-lite --init` (pip installations; plugin users do not need it):

1. Load (create) `config.json` in the data folder (§6).
2. Read `~/.claude/settings.json`. **A missing file is read as `{}`**: it is created in step 6, without a backup (there is nothing to back up), and `~/.claude/` is created if needed. An unreadable file, or `hooks` / `permissions` / `permissions.allow` of the wrong type: change nothing, print the reason, exit 1.
3. **Plugin enabled?** When `settings["enabledPlugins"]["n3mc-workingmemory@neuralnexusnote"]` is `true`, print `The n3mc-workingmemory plugin is enabled: Claude Code also uses the MCP entry of the PyPI package (n3memorycore-mcp-lite==<version>). The hooks and the MCP tools work together when both run the same code.` and go on (the plugin registers the MCP entry, not hooks).
4. **Merge the hooks**: for `UserPromptSubmit` and `Stop`, keep every entry that is not ours (report each kept command that contains `n3mc` with `Another N3MC hook is registered for <event> and was left in place: <command>`), and append one entry `{"hooks": [{"type": "command", "command": resolve_cmd(<entry point>), "timeout": 60}]}`. A hook item whose `command` is not a string (null and the like) is not ours and is kept (it is not reported either).
5. **Permission rules**: append the missing `PERMISSION_RULES` of §8 (the `python -m n3mc_mcp.cli` and `n3mc-lite` forms); never remove anything.
6. **Write only when something changed**: copy the file to `settings.json.bak-n3mc-lite-<YYYYmmddHHMMSS>`, write a temporary file in the same folder, `os.replace` it.
7. **Old MCP registration**: report an `n3mc-workingmemory` entry in `~/.claude.json` or `./.mcp.json` as §8 says (read only).
8. Print `N3MC Lite hooks registered in <settings path>. Saving starts with the next Claude Code session.` (after the message of step 3, when there is one).

```python
OURS = {  # event -> (entry-point name, module name)
    "UserPromptSubmit": ("n3mc-lite-hook", "n3mc_mcp.lite_hook"),
    "Stop":             ("n3mc-lite-stop-hook", "n3mc_mcp.lite_stop_hook"),
}
PKG_DIR = os.path.normcase(os.path.abspath(os.path.dirname(n3mc_mcp.__file__)))

def _tokens(command: str) -> list:
    command = command.replace("\\", "/")      # posix shlex reads "\" as an escape
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()

def is_own_hook(command: str, event: str) -> bool:
    if not isinstance(command, str):                   # null or another type: not ours, keep it
        return False
    exe_name, module = OURS[event]
    toks = _tokens(command)
    if not toks:
        return False
    first = os.path.basename(toks[0]).lower()          # (a) our entry point, any folder
    if first.endswith(".exe"):
        first = first[:-4]
    if first == exe_name:
        return True
    for i, t in enumerate(toks[:-1]):                  # (b) python -m n3mc_mcp.lite_hook
        if t == "-m" and toks[i + 1] == module:
            return True
    script = module.split(".")[-1] + ".py"             # (c) a script in this package's folder
    for t in toks[1:]:
        if os.path.basename(t).lower() == script:
            d = os.path.normcase(os.path.abspath(os.path.dirname(os.path.expanduser(t))))
            if d == PKG_DIR:
                return True
    return False

# Characters that make bash (Git Bash on Windows) split or reinterpret an unquoted word. "~" counts only at
# the start of a path (the only place bash expands it); 8.3 short names (PROGRA~1) contain it mid-word.
SHELL_SPECIAL = frozenset(" \t'\"&|;<>()$`\\!#*?[]{}")

def _needs_quotes(s: str) -> bool:
    return s.startswith("~") or any(c in SHELL_SPECIAL for c in s)

def shell_path(p) -> str:
    s = pathlib.Path(p).as_posix()                     # forward slashes: bash reads "\" as an escape
    if _needs_quotes(s) and os.name == "nt":           # a command that starts with a quote
        short = _short_path(p)                         #       does not run as a hook on Windows:
        if short and not _needs_quotes(pathlib.Path(short).as_posix()):
            s = pathlib.Path(short).as_posix()         #       use the 8.3 short name when it needs no quotes
    if not _needs_quotes(s):
        return s
    for ch in ("\\", '"', "$", "`"):                   # still special inside double quotes
        s = s.replace(ch, "\\" + ch)
    return f'"{s}"'                                    # an unquoted ' or & is a bash syntax error

def _short_path(p) -> str:
    """Windows 8.3 short path of an existing file, or "" (8.3 names may be disabled on the volume)."""
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(p), buf, len(buf))
    return buf.value if 0 < n < len(buf) else ""

def resolve_cmd(script_name: str) -> str:
    folders = [sysconfig.get_path("scripts")]
    try:
        folders.append(sysconfig.get_path("scripts", sysconfig.get_preferred_scheme("user")))
    except (KeyError, ValueError):
        pass
    for folder in folders:
        for name in (script_name + ".exe", script_name):
            cand = pathlib.Path(folder) / name
            if cand.is_file():
                return shell_path(cand)
    exe = shutil.which(script_name)
    if exe:
        return shell_path(exe)
    module = {"n3mc-lite-hook": "n3mc_mcp.lite_hook",
              "n3mc-lite-stop-hook": "n3mc_mcp.lite_stop_hook"}[script_name]
    return f"{shell_path(sys.executable)} -m {module}"
```

- `lite_hook.py` and `lite_stop_hook.py` have a `main()` and also run under `python -m` (the fallback form).
- **Why this exact matching** (as in Free): matching every command that merely *contains* a hook name would delete other N3MC products' hooks; matching only one form would leave duplicates. Lite's names (`n3mc-lite-hook`, `n3mc_mcp.lite_hook`) differ from Free's (`n3mc-hook`, `n3memorycore.n3mc_hook`) and Pro's, so neither `--init` removes the other's entries (§14).
- **Why the scripts folder first and no quotes** (as in Free): right after installing Python, Claude Code's `PATH` lacks the scripts folder, and a hook command that starts with a quote may not run on Windows. A path with a space or another character in `SHELL_SPECIAL` still needs the quote: unquoted, a `'` or `&` (`C:/Users/O'Brien/...`) is a bash syntax error and the hook fails on every prompt. So on Windows `shell_path` uses the 8.3 short name of the file (`GetShortPathNameW`) when that name needs no quote. Otherwise the path is double-quoted, with `\`, `"`, `$` and `` ` `` escaped inside the quotes (they are still special there); `--init` then prints `The hook command for <event> starts with a quote because <path> contains a space or another character the shell treats specially; if the hook does not run, install Python into a folder without such characters.` Linux paths are quoted the same way (the quote is not known to fail there). `is_own_hook` reads the quoted form with `shlex`, so a re-run of `--init` recognises it and does not add a second entry.

### 12.9 The rules file `.claude/rules/n3mc-lite-behavior.md`

Claude Code loads `.claude/rules/*.md` of the project at session start. `--stop` keeps `<project>/.claude/rules/n3mc-lite-behavior.md` up to date (`_ensure_rules_md`; `<project>` is the project folder of §12.4 step 1, never the home folder). Free writes `n3mc-behavior.md`; the names differ so both products can be installed (§14).

**Template** (`_RULES_MD_TEMPLATE`, exactly this text with a line feed after the last line; do not rephrase it). `{cli}` is replaced by the command form of this installation: `<python> -m n3mc_mcp.cli` (pip), where `<python>` is `shell_path(sys.executable)` of the process that runs `--stop` — the absolute path of the Python that has the package, with forward slashes, quoted only when `shell_path` has to quote it (§12.8) — or `uvx --from n3memorycore-mcp-lite==<version> n3mc-lite` when `--stop` was called with `--uvx` (plugin). (A bare `python` is another Python when the package is installed in a venv.)

````markdown
<!-- n3mc-lite-behavior v2 -->
# N3MemoryCore Lite Behavioral Guidelines

These guidelines apply to every Claude Code session in this project. They are
loaded automatically from `.claude/rules/` at session start. N3MC Lite is a
working memory: every record is deleted 7 days after it was saved.

## Fully Automatic Saving
All conversations are saved by hooks (UserPromptSubmit + Stop). Do NOT call
`--buffer` for them. Every non-empty user message and Claude response is
saved (fenced code blocks as `[code omitted]`); there is no length filter and
no skip-pattern filter. Of each Claude turn only the last message is saved:
earlier messages, tool calls and their output (command output, file contents)
are not, so read the file or run the command again when you need them. Make
NO acknowledgement when a save succeeds — silence is correct. Run `{cli} --buffer "<text>"` only when the user asks
you to remember something specific.

## Recalled Memory Context
Every turn, the UserPromptSubmit hook adds a `# Recalled Memory Context` block
to your context. Each hit starts with `### ` and shows its `saved=` time and,
when it has one, `turn=<turn_id>`; a `[doc×N]` hit is a long text shown in
full. When several versions of the same content appear, the one with the
newest `saved` time is the current one. If the block contains a
`> ⚠️ N3MC notice:` line, tell the user what it says.

## Weak Matches
Records under `#### Possibly related (weak matches — may be unrelated)` did
not pass the relevance floors and are often unrelated. Use one only when it
is actually relevant to the question; if it is not, ignore it and do not
mention it.

## Active RAG
When prior context would help, run a search proactively. **Always invoke via
`{cli} --search "<keywords>"`** (optional `--since 2026-11-13`,
`--until 2026-11-14`). To read the conversation around a hit, run
`{cli} --recall-thread <turn_id>`. `{cli} --list` shows the newest records.
These commands are auto-allowed via `permissions.allow`.

## Cut Context
The block is kept within a size limit. If it says that lower-ranked matches
were omitted, or ends with `_(cut here to keep this block within the context
limit.)_`, and the missing part is needed, run `{cli} --search` with the same
keywords: a manual search is not limited.

## Deleting
Delete only when the user explicitly asks: `{cli} --delete <id>` or
`{cli} --delete-session <session_id>`. Both are irreversible and are not
auto-allowed; confirm the id or session_id with the user first. They
remove the memory from Redis only: the raw text stays in `audit.log` in
the data folder (no TTL); tell the user so when they ask to forget
something.

## Seven-Day Lifetime
When the user expects something to be kept permanently ("remember this
forever", 「ずっと覚えておいて」), the hooks save it as usual; add ONE short
sentence in the user's language: Lite memories are deleted 7 days after they
were saved; for permanent storage use the Pro build or keep an external copy.

## Recall Acknowledgment
When recalled memory actually shapes your reply (you are recalling something
saved earlier), open the reply with a short acknowledgment in the user's
language — e.g. "Pulling this from earlier memory in this session." or
「前回の回答がメモリに保存されています。」 If no relevant memory was found,
or it did not influence your answer, do NOT announce anything.

## Save Failures
If a `> ⚠️ N3MC notice:` line says that Redis could not be reached or that a
record could not be saved, tell the user prominently and relay the command it
gives (for example `docker start redis-stack`): until then, new messages are
kept only in `audit.log`.
````

**File handling**:

| Existing file | Behaviour |
|---|---|
| None | Write the rendered template (create `.claude/rules/` if needed) |
| The content equals the template rendered for this installation | Nothing; clear the notice `rules_md_edited:<hash>` for this path |
| The content **with its command forms taken out** (below) equals the current template or a previous one (`_KNOWN_RULES_MD_HASHES`) | Back it up (`n3mc-lite-behavior.md.bak-n3mc-lite-<YYYYmmddHHMMSS>`), then write the rendered template. This covers another Python path, the other installation form and an older pinned version |
| Anything else (edited by the user) | **Do not replace it.** Emit `rules_md_edited:<hash>`: `The rules file <absolute path> has been edited by hand, so it was not updated. Merge the new template manually if needed.` `<hash>` = the first 12 hex characters of the SHA-256 of the file's absolute path |

- Content is compared with line endings normalized to LF. **Taking the command forms out**: replace every match of ``(?:"[^"\n]*"|[^\s`]+) -m n3mc_mcp\.cli`` and of `uvx --from n3memorycore-mcp-lite==\S+ n3mc-lite` with `{cli}`; the result is compared with `_RULES_MD_TEMPLATE` itself and, for a previous template, by the first 16 hex characters of its SHA-256 with `_KNOWN_RULES_MD_HASHES`. It holds `06240b36824257a4`, the v1 template. Because the pinned version of the `uvx` form is taken out, a new release does not make every plugin user's file look edited.
- **Whenever the template changes, bump the marker version and add the hash of the previous unrendered template to `_KNOWN_RULES_MD_HASHES`.**
- Write through a temporary file in the same folder and `os.replace`.
- **Why the command form is filled in**: a plugin installation has no package that `python -m` could find (the code lives in `uvx`'s environment), and a pip installation has no reason to start `uvx`. The form that wrote the file is the one that works in that project.

---

## 13. CLI `n3mc-lite`

`n3mc-lite` (`n3mc_mcp.cli:main`, also `python -m n3mc_mcp.cli`) is Free's CLI with Lite's functions. In Claude Code it gives the same as the tools, also when Claude Code does not use the MCP entry: each tool command calls the tool's handler in the resident server (`POST /tools/<name>?nudge=0`) and prints the answer's text unchanged, followed by one line break. Exactly one command per call (argparse, mutually exclusive group). Every string argument is passed through `sanitize_surrogates` (§3.13) before any command uses it, `--search` included.

| Command | Calls | Prints |
|---|---|---|
| `--search "<keywords>" [--since S] [--until U] [--limit N]` | `POST /search` with `query`, `since`, `until`, `limit`, and `session_id` = `N3MC_SESSION_ID` of this process when set; no `max_chars` | The block of §12.7 (not limited) |
| `--buffer "<text>"` or `--buffer -` (stdin) `[--agent-name NAME] [--session-id S] [--turn-id T] [--importance X]` | `/tools/save_memory` with `content`, `agent_name` (default `claude-code`), `session_id`, `turn_id`, `importance` (each only when given) | The `save_memory` JSON of §4.3 |
| `--list [--limit N]` | `/tools/list_memories` | The `list_memories` text |
| `--recall-thread <turn_id> [--before N] [--after N] [--session-id S]` | `/tools/recall_thread` (`--session-id` is sent as `session_id`) | The `recall_thread` text |
| `--delete <id>` | `/tools/delete_memory` | The `delete_memory` JSON |
| `--delete-session <session_id>` | `/tools/delete_memories_by_session` | The JSON of §4.3 |
| `--repair` | `/tools/repair_memory` (one call: up to 200 vectors; run again while `remaining` > 0) | The `repair_memory` JSON |
| `--stop-server` | `ensure_server`'s identity check without starting anything: when `/health` on `server_port` reports our `root`, `POST /shutdown` with it and wait until the port is free (§3.15) | `Stopped the N3MC Lite server (pid <pid>).` only when the port became free within the 15 s wait; `No N3MC Lite server of this data folder is running.` (also when another folder's server holds the port, which is never stopped); exit 0. **When the stop is not confirmed** (the shutdown request failed and the port is still taken, or the wait ended with the port in use): `Could not stop the N3MC Lite server (pid <pid>): <reason>. End the process whose command line contains n3mc_mcp.cli and --run-server.` on stderr, exit 1 (printing success after a failed stop would let the uninstall steps go on with the server running) |
| `--hook-submit`, `--save-claude-turn`, `--stop` | §12 | §12 |
| `--init` | §12.8 | §12.8 |
| `--run-server` | Runs the resident server in this process (§3.15): load `config.json`, warn about a `bind_host` other than `127.0.0.1`, steps 1–3 of §3.9 and the library import, then uvicorn on `bind_host:server_port` with the lifespan that starts the model load; removes the PID file on exit when it holds its own PID | nothing on stdout |
| `--uvx` | Modifier for `--hook-submit`, `--save-claude-turn` and `--stop`: this installation runs through `uvx` (§8, §12.9) | — |

- `--search`, `--list`, `--recall-thread`: when no server is usable, `--search` prints the placeholder of §12.7 and the tool commands print the texts of the §4.6 table without the reminder. `--buffer` without a server saves directly (§3.16, no `role`) and prints the §4.6 `save_memory` JSON without the reminder.
- **Time bounds**: `--since` / `--until` are read with the rules of §4.3.1 before any request. An unreadable value, or `since` later than `until`, prints the `Error: …` text of §4.3.1 to stderr and exits with status 2.
- **Exit status**: 0, except 2 for argument errors, 1 for `--init` on an unreadable `settings.json`, and 1 for `--stop-server` when the stop cannot be confirmed. A tool's own error text (`Error: …`, `"status": "error"`) is printed with status 0, as the tool returns it.
- **PID file**: the process that starts the server (`_start_server`) creates the PID file with `open(path, "x")` before `Popen` and writes the child's PID into it. When the exclusive create fails, another process is starting a server: follow "PID file handling" (§3.15). **The server writes its own PID**: the server writes its own `os.getpid()` into the PID file (`_write_own_pid`: exclusive create when the file is missing, otherwise overwrite; an `OSError` is ignored) twice: at the start of `_run_server`, before Redis and the model, and again right before `uvicorn.run`, because the starter writes `Popen.pid` just after `Popen` returns and the last write must be the server's. Free does the same once. Why: on Windows the `python.exe` of a venv (the standard venv and uv's, so also `uvx`) is a launcher that starts the real Python as its child, so `Popen.pid` is the launcher's number. The launcher listens on no port, so with that number the moved-port check of §3.15 would find no port after a change of `server_port`, the old server would never be stopped and every CLI call would wait 60 s; `remove_pid_file_if_own()` would never match either. **An empty or unreadable PID file** (the moment between the create and the write) is treated as "still starting" for 60 s after the file's modification time, never as a dead process: it is not deleted and no second server is started.
- **Which commands Claude may run without asking**: §8 "Auto-approve". `--delete`, `--delete-session` and `--init` always need the user's approval.
- Do not print hints such as "run n3mc-lite --search …" in normal output; the rules file tells Claude which commands exist.

---

## 14. Coexistence with other N3MC products

Lite can be installed on the same PC as N3MC-Free, N3MC-Pro and the MCP Pro / PostgreSQL / Ollama editions. Nothing is shared:

| | N3MC-Free | N3MC-Pro | MCP-Lite (this) |
|---|---|---|---|
| Data folder | `~/.n3mc` (`N3MC_HOME`) | `~/.n3mc-pro` (`N3MC_PRO_HOME`) | `~/.n3mc-workingmemory` (`N3MC_DATA_DIR`) |
| Database | SQLite in the data folder | SQLite in the data folder | Redis Stack (`redis_url`) |
| Server port | 18520 | 18521 | **18524** (PostgreSQL edition 18522, Ollama edition 18523) |
| Hook commands | `n3mc-hook`, `n3mc-stop-hook` | `n3mc-pro-hook`, `n3mc-pro-stop-hook` | `n3mc-lite-hook`, `n3mc-lite-stop-hook` |
| CLI | `n3mc` / `python -m n3memorycore.n3memory` | `n3mc-pro` / `python -m n3memorycore_pro.…` | `n3mc-lite` / `python -m n3mc_mcp.cli` |
| Rules file | `.claude/rules/n3mc-behavior.md` | `.claude/rules/n3mc-pro-behavior.md` | `.claude/rules/n3mc-lite-behavior.md` |
| MCP server name | — | `n3mc-pro` (N3MC MCP Pro; `n3mc-pg` for its PostgreSQL edition) | `n3mc-workingmemory` |

- **`--init` keeps the other products' hooks** (`is_own_hook`, §12.8) and reports them; the other products' `--init` keep Lite's (their matching does not match `n3mc-lite-hook` or `n3mc_mcp.lite_hook`).
- **Server identity**: each server reports its own data folder as `root`; a CLI that finds another product's server on its port never uses or stops it (§3.15 "When the port belongs to another folder's server").
- **Two products' hooks together**: Claude gets one `# Recalled Memory Context` block from each product every turn, each from its own memory, and each rules file names its own commands. This is the user's choice; neither product removes the other.
- **Plugin and pip on one PC**: the plugin registers the MCP entry and `n3mc-lite --init` the hooks; both together work when they run the same version (the plugin pins `uvx` to the package version, §2). A generated installation has another `code_version`; Method A therefore stops while the plugin is enabled (§8).
- **MCP coexistence**: rule 0 of the instructions (§5 (1)): when a persistent N3MC memory is connected over MCP in the same application — `n3mc-pro` (N3MC MCP Pro), `n3mc-pg` (its PostgreSQL edition) or `n3mc-longtermmemory` (the earlier MCP Pro) — Lite is the working memory.

---

## Appendix A: Optional Extensions (not shipped)

The Lite build intentionally stops at the hybrid + time-decay ranker described in §3.6. The following extensions are **not part of the shipped spec** — they are sketched here so a future AI or contributor has a clean starting map when the user decides to try them. None of them are required for the Lite build to behave correctly; each is a precision-vs-latency trade.

- **Cross-encoder or LLM re-ranking** — a model that reads the question and each candidate record together (a cross-encoder), or an LLM that reads the candidates again. Precision may rise, but each search takes much more CPU time and a model has to be downloaded. Pick a multilingual model, not a language-specialised one, and measure the result on your own records before relying on it.
- **HyDE (Hypothetical Document Embeddings)** — before embedding the user's query, ask a small LLM to synthesize a hypothetical *answer* to the query, then embed that answer instead of (or in addition to) the raw query. Helps when queries are short/vague and memories are long/specific. Needs an LLM hop per search, so it is a poor fit for the Lite build's "no external API calls" promise unless a local model is already available.
- **Japanese morphological analysis** — the shipping build already supplements RediSearch's default tokenizer with CJK bigram expansion (see [§3.7](#37-text-tokenization--punctuation-handling)), which covers the basic case. For further precision, pre-tokenize the body at save time with a morphological analyzer — candidates: `fugashi` + `unidic-lite` (MeCab-based, ~50 MB), `SudachiPy` + `sudachidict-core` (~70 MB, multi-granularity A/B/C modes), or pure-Python `Janome` when binary dependencies are a problem — store the space-joined surface forms in a parallel `text_tokens` TEXT field and point BM25 search at that field. Vector search is unaffected (e5 handles Japanese natively) and the raw body stays untouched for display. Expected cost: +5–20 ms per `save_memory` call; the delta versus bigram expansion shows up most on compound words and inflected forms.

All three extensions are additive — none of them require changes to the Redis schema's existing fields or the TTL/dedup contracts (the morphological tokenizer only **adds** a parallel field). A future implementer should treat them as separate feature flags, default-off, and benchmark each independently against the baseline ranker.

---

## Appendix B: Recommended AI-Assisted Workflow

> **This appendix is a human operator guide.** At each phase, copy the prompt inside ``` and paste it into Claude Code. The AI does not advance to the next phase on its own. Method A registers the **hooks** in Claude Code and the **MCP entry** in the Claude desktop app (§8). The MCP tools are exercised through MCP for §10 items 1–6 (registered in Claude Code only for those checks, or run by you in the Claude desktop app) and through the thin client in a test folder (§10 item 10).

| Phase | What you do | Model |
|---|---|---|
| 1. Implementation | Paste the prompt to kick off the build | **Sonnet** (fast) |
| 2. Debugging | Paste four prompts **in order** to verify | **Sonnet** |
| 3. Evidence Report | **Restart Claude Code first**, then paste the prompt to run §10 | **Sonnet** or **Opus** |
| 4. Quality review | **Start a new session**, then paste the review prompt | **Opus** (deep reasoning) |

> **⚠️ A full Claude Code restart is required before Phase 3**
>
> The hooks and the rules file are read by Claude Code at startup; a session that started before `n3mc-lite --init` ran has no hooks. The resident server replaces itself when its code changes (`code_version`, §3.15), so it needs no manual restart; §10-1 measures the first search after a server start, which is easiest to observe after a fresh start.
>
> Pre-restart checklist:
> 1. Confirm the latest code is on the import path (`pip install -e .` or reinstall).
> 2. Confirm the hooks are registered: the gate of §10 item 7.1 prints `OK` (see [§8](#8-client-configuration), §12).
> 3. Confirm `~/.claude/settings.json` has the CLI permission rules (`Bash(python -m n3mc_mcp.cli --search *)` …; see [§8 Auto-approve](#auto-approve-claude-code-only)). Setup does not register MCP in Claude Code; items 1–6 of §10 register it only for their checks (§10 "How to call the tools in items 1–6").
> 4. Confirm Redis Stack is up (`docker ps`; if not, `docker start redis-stack` or `docker run -d --name redis-stack -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest`).
> 5. **Fully exit and relaunch Claude Code.** On **Windows**: closing the window with × or running `/exit` can leave background processes alive — open **Task Manager** and end every `Claude` / `claude` process. To measure a fresh server start, also end the `python.exe` whose command line contains `n3mc_mcp.cli --run-server`.
> 6. The first search after a server start takes 2–10 minutes if the multilingual-e5-base (~1.1 GB) HF cache is missing; meanwhile the hook prints a "still starting" placeholder or keyword-only results with a notice (§3.9).

---

### Phase 1: Implementation (Sonnet)

Set the model to **Sonnet** and paste:

```
Implement n3mcmcp-lite according to this specification. The installation folder is this folder. Carry out the prerequisite checks (folder, Python and Redis), the code generation, the installation from this folder, the registration of the hooks in Claude Code and, if the Claude desktop app is installed, of the entry in its settings file, the automated tests of §9 and the autonomous evaluation of §10, without stopping partway and without asking me to confirm. When you ask me to allow an action, continue from where you were after I allow it. But when the specification says to stop, for example because Redis Stack is not running, show me the steps and stop. When everything is done, show the results in the Evidence Report, and at the very end of your final answer tell me how to restart Claude Code. After I restart it and send "I restarted" in this session, check that memory works, run yourself the checks that can only be done after the restart, and tell me the results and what to do next.
```

Sonnet will automatically handle code generation, hook setup, and server startup. Once complete, proceed to Phase 2 ("done" ≠ "spec-compliant", so do not stop here).

> **⚠️ Fully restart Claude Code between Phase 1 and Phase 2**
>
> When Claude Code launched at the start of Phase 1, the hooks did not exist yet, so this session saves nothing and gets no `# Recalled Memory Context`. Before pasting the Phase 2 debugging prompts, **fully exit Claude Code and reopen it** so the hooks registered by `n3mc-lite --init` and the rules file take effect.
>
> **How to fully exit on Windows**: closing the window with × or running `/exit` can leave the app running in the background.
>
> 1. Close every open Claude Code (the desktop app, terminals, Claude Code in VS Code and other editors).
> 2. Open the "^" at the right end of the taskbar (near the clock); if a Claude icon is there, right-click it and quit.
> 3. If unsure, sign out of Windows once and sign in again: Start menu → your account icon (bottom left) → **Sign out**. Restarting the PC also works.
> 4. Open Claude Code again.
>
> After relaunch, send one message and check that it was saved (`python -m n3mc_mcp.cli --list` shows its `[user]` record).

---

### Phase 2: Debugging (Sonnet)

Stay on **Sonnet** and paste the following four prompts **one at a time, in order**.

**① Data-flow trace** (check that nothing is silently dropped)
```
For n3mcmcp-lite:
Read the code and trace the end-to-end data flow from a save_memory tool
call (through the MCP thin client and /tools/save_memory) and from a hook
save (--hook-submit / --save-claude-turn and /buffer, and the direct save
without the server) all the way to the Redis pipeline's EXECUTE, and from
a search_memory call and a hook search back to the output. Verify that
TTL is set on every write, that the role prefixes of §3.16 are on the
parent document and on every chunk, and that the parent-document fallback
(§3.11) is not lost mid-flight. Fix any issues you find.
```

**② Spec-to-code comparison** (find behaviors documented but not implemented)
```
For n3mcmcp-lite:
Walk the input schema and behavior of each MCP tool in §4.3 one by one,
then the endpoints of §4.5, the thin client of §4.6, the hooks of §12 and
the CLI of §13, and compare them against the actual implementation. Also walk the parent-
chunk contract in §3.11 line by line (verbatim restoration, parent→chunk
cascade delete, [doc×N] rendering). Flag anything documented but not
implemented and fix it.
```

**③ Cross-session test** (confirm data survives a server restart)
```
For n3mcmcp-lite:
Use the MCP tools of this Claude Code session (n3mc-workingmemory); if
they are not available, stop and ask me to restart Claude Code. Save one
entry with save_memory and find it with search_memory. Stop the resident
server with python -m n3mc_mcp.cli --stop-server (keep Redis running), then
call search_memory again: the server is started again and the record is
found. Do the same with save_memory through the MCP thin client in a
temporary data folder (§10 item 10). Fix anything that prevents this.
```

**④ Failure and Recovery Test** (check whether faults cause memory loss)
```
For n3mcmcp-lite:
Use a dedicated temporary data folder and a free loopback port, and actually cause the faults described in §3.3 "Redis Connection & TTL" and §4.4 "Error Handling" of the specification. Use only a dedicated test Redis started on a port other than the everyday one, and leave the everyday Redis, data folder, hook settings and MCP settings alone. If you cannot prepare a dedicated test Redis, stop and tell me so. Save one baseline record, then try 1–3 below. For each test, check the exit status, stdout and stderr, the notices, and what was saved in Redis and audit.log.
1. Resident server shutdown: stop only the test server. The hook saves and save_memory must behave as the specification says, and no record may be lost. Then a search must start the server again and find the records saved while it was stopped.
2. Redis unreachable: stop the test Redis and try saving. The notice the specification gives (with the steps to recover) must appear, and the messages must remain in audit.log. Start Redis again: later saves and searches must work, and the notice must clear.
3. Invalid input: pass malformed JSON to the hooks and arguments of the wrong type to the MCP tools. Each must end as the specification says, with the records unchanged. Correct the input and send it again: it must be saved.
Make any necessary corrections, then run the fixed faults and the retries after recovery again. Finally, stop the test server and the test Redis, and report the results.
```

When all four are done, proceed to phase 3.

---

### Phase 3: Evidence Report

> **Fully exit and relaunch Claude Code before running this phase** (see the "⚠️ A full Claude Code restart is required before Phase 3" box above). Without the restart, the hooks of a changed installation may not be in effect, and §10-1's first-call timing after a server start cannot be captured. Items 1–6 run through MCP (§10 "How to call the tools in items 1–6"): when they run in Claude Code, the entry is registered for them first, which needs one more restart.

The model can be **Sonnet** or **Opus** — Sonnet is sufficient to verify the items; Opus tends to grade harder. After the restart, paste:

```
For n3mcmcp-lite:
Run the §10 Evidence Report from the spec. Run items 1-6 through MCP as
§10 "How to call the tools in items 1-6" says: either register the MCP
entry in Claude Code only for these items (I restart Claude Code when you
ask, and you remove the entry afterwards), or ask me to run them in the
Claude desktop app. Run the hook checks of items 7-9 in this Claude Code
session, the MCP client test of item 10, and item 11, in order. Name the
path used for each item. Score each item on a
1–5 ⭐ scale and write up a short Evidence Report.

Be explicit about:
- §10-1: first search latency after a server start, and the median of 5
         steady-state search latencies; verify a hint (no crash) when
         Redis is down
- §10-3: byte-for-byte verbatim recall of a >400-char body (parent-doc
         contract and [doc×N] tag)
- §10-4: bracketed save text retrieved via a bracket-free query within
         the top 3 (CJK bigram coverage)
- §10-6: mixed inserts (short / medium / long-exceeding-chunk_threshold)
         under one session_id → delete_memories_by_session → matches
         the inserted count, leaves other sessions untouched, second
         call returns not_found
- §10-10: the MCP thin client in a temporary folder (no model, same texts)
- §10-11: the context size limit with context_max_chars 4000

If anything fails, identify the root cause and fix the implementation,
then rerun. When all items are ⭐⭐⭐⭐⭐, advance to Phase 4.
```

Once the Evidence Report is green, proceed to Phase 4 (quality review).

---

### Phase 4: Quality review (Opus)

> **⚠️ Review in a new session**: Do not review in the session that implemented and debugged the code. Exit Claude Code, start it again in the same folder, and begin a new session with the model set to **Opus**.
> - The implementing session's context holds its own decisions and explanations, so a review there tends to confirm them instead of checking the code against this specification afresh.
> - The resident server replaces itself when the code changes (`code_version`), so the review sees the server as a user will.
> - In the new session, memory searches may return notes saved during the implementation; that is expected. Base the review on the code, this specification and the results of commands actually run.

Switch the model to **Opus** and paste ① below.

①
```
Please review n3mcmcp-lite and fix anything that needs fixing.

On a scale of 1–10, what score does n3mcmcp-lite earn as (a) a memory
device (hooks for Claude Code, MCP for other apps) and (b) a RAG system? Split the evaluation:
memory device (save / 7-day TTL / dedup / parent-document verbatim
contract) vs. RAG (hybrid search / CJK bigram / lightweight reranker /
time decay / auto importance). Generate a scorecard.
```

Opus will actually run the CLI commands (and the MCP thin client in a test folder) and produce a two-axis scorecard: **memory device** (persistence, TTL, dedup, parent doc) vs. **RAG** (retrieval precision, ranking, noise resistance).

> **Note**: The memory device side should score well. The RAG side keeps improving, but the following are not yet implemented. **Whatever the RAG score, ask for improvements:**
> - Morphological analysis (MeCab / SudachiPy, etc.) for stricter word boundaries (see Appendix A)
> - Language-specialized embedding models (e.g. `multilingual-e5-large`)
> - Query-expansion techniques such as HyDE (see Appendix A)
>
> Re-ordering of search results is limited to the lightweight lexical reranker (§3.6); no cross-encoder, larger model or LLM re-ranking is included (see Appendix A).
>
> Soft grading robs you of improvement opportunities — grade strictly. **Regardless of the score, have Opus explicitly list what is missing and discuss concrete fixes with it.**

---
