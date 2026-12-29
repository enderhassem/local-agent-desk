# Local Agent Desk

A personal, loopback-only case dashboard for macOS with a Spanish interface. Track incidents, DAG runs, tickets, pull requests and agent turns. Investigate a case, review a plan, and explicitly authorize changes in a separate Git checkout. The dashboard uses the same local chat for all three turns.

Use the star in the list or case details to add or remove a case from **Seguimiento**. This view includes starred tickets even when their Linear status is filtered out elsewhere. Stars stay in the local ledger across restarts and follow a pull request across new commits.

## Run locally

Use Python 3.9 or later, Git, and a signed-in Codex CLI or Claude Code installation. The server uses the Python standard library. Frontend dependencies and their licenses are included in [web/vendor](web/vendor/sources.json).

```sh
python3 -B server.py --repo /absolute/path/to/your/repository --open
```

Open [the dashboard](http://127.0.0.1:8765/) on the same computer. An empty installation starts with no cases. Use **Registrar fallo** to record a DAG failure or import snapshots from your own monitoring client. See [example.json](example.json) for synthetic inputs.

```sh
python3 -B refresh.py --example
python3 -B refresh.py --dry-run < example.json
```

To store your own batch locally, use `python3 -B refresh.py --apply < my-cases.json`. Imports do not start agents. Calendar groups use UTC−6. Linear filters start with Blocked, In Progress, In Review and Stakeholder Review.

## Configure repositories

For a persistent launch configuration, save a private file in `.control/personal/repositories.json` and start with `python3 -B server.py --work --open`.

```json
{"default":"~/projects/example", "github":["example-owner/example"]}
```

The first investigation creates a shallow Git checkout under `.control/personal/repos/<case-id>`. DAGs and tickets use the committed HEAD of the configured local source. Pull requests use the listed GitHub repositories and require Git read access and a matching PR head SHA. Uncommitted work and installed dependencies are not copied. Keep the checkout for follow-up turns. Without a configured repository, the limited launcher can record decisions but cannot implement them.

## Work with a case

1. Select an available model and reasoning effort. **Investigar y planificar** starts an investigation and a second turn for a structured plan. These consume provider quota. Provider availability depends on your CLI version and account. The reference catalog lives in [providers.py](providers.py).
2. In **Necesita decisión**, read the plan and verify its scope and checkout. **Autorizar e implementar** asks for confirmation and starts a third turn in that chat with local editing enabled.
3. Review the files and tests. A completed turn with Git changes moves to **Review**. Only an explicit validation snapshot confirms recovery. No automatic publish, merge or deploy.
4. Where the case has linked destinations, draft a comment, verify the account, destination and literal text, and confirm the send separately. GitHub uses the authenticated `gh` CLI. Slack and Linear require compatible servers named `slack` and `linear` in the local Codex MCP configuration. Check the service if a send cannot be confirmed. No automatic retry.

The SQLite ledger reserves at most five concurrent or uncertain jobs. Restarting never starts old work. Chat continuation has no panel time limit, but depends on provider retention, matching identity and a verified inactive turn. Monitor chats are observed without sending messages. A verified Codex PR review can be continued by explicit confirmation.

## Native investigation and planning

Investigations and plans use Claude Code with interactive permission requests, a limited set of built-in tools and a per-process guard for the read MCP calls listed in [claude_local.py](claude_local.py). This supports lookups that Claude's plan mode would reject when a server omits the read-only hint. Use a trusted profile with read-only shell permissions and a BigQuery connector that enforces read-only SQL. The provider applies your existing grants and denies first. A tool approval cannot grant access to a database or override an administrator restriction.

### Review a permission or open a chat

- **Ver en vivo** in a case, review or chat history follows the running agent without resuming or messaging it. The board refreshes about once per second. It shows assistant messages, tool activity and pending permissions. The latest 80 events are kept in memory for that run. Raw tool inputs, outputs and internal reasoning are excluded from the feed. An existing permission request still shows the exact operation in **Revisar permiso**.
- [Claude Desktop](https://code.claude.com/docs/en/desktop#move-a-cli-session-into-desktop) cannot take over a running CLI session. Use the live view until it finishes. Active Codex chats in the desktop profile also have a [thread link](https://developers.openai.com/codex/app/commands) without a prompt. The native app may lag behind the panel.
- Claude can inspect files in the current checkout, run recognized read-only command chains and query the listed MCP read tools without a prompt. **Ver en vivo** marks reads approved by the panel. The panel checks every command in a pipeline. Unrecognized options, scripts, shell expansion, redirection and paths outside the checkout require review. GitHub CLI reads are scoped to the PR repository.
- SQL stays manual unless a trusted connector that enforces read-only access is explicitly listed in `TRUSTED_SQL` in `claude_local.py`. Only single SELECT or WITH queries qualify there. The connector must enforce its own policy. The panel never retries denied calls.
- In native repository mode, **Revisar permiso** shows the waiting case, chat, tool and exact input. **Autorizar una vez** or **Denegar** answers the running CLI directly. Codex permission profiles are labeled **Autorizar este turno** because they last for the turn. The panel never edits your settings. Requests expire after 15 minutes and cannot be replayed after cancellation or a restart.
- Claude Code sends tool requests through its streaming CLI. The [Codex app-server](https://developers.openai.com/codex/app-server) supports command, network, permission and implementation file prompts here, plus simple confirmations. Requests that need credentials or more form input require the native client. An earlier denial cannot be approved retroactively. Expand **Respuesta parcial** and choose **Continuar y preparar plan** on a resumable investigation to request the remaining work in the same chat.
- In the case or its history, **Abrir en Claude Desktop** uses the [Claude CLI handoff](https://code.claude.com/docs/en/desktop#move-a-cli-session-into-desktop) with the session ID in the case checkout. This requires Claude Code 2.1.285 or later, Desktop and a compatible Claude subscription. **Abrir en Codex** uses the [registered thread link](https://developers.openai.com/codex/app/commands). The idle-session buttons request an app launch for a verified local session without sending a prompt. The panel cannot confirm which window was shown.

The case and chat history keep the names of declined tools and the verified partial response. For an older Claude denial, **Verificar ID** can recover the response when the transcript through that turn matches its original receipt. Only a completed investigation can start the planning turn.

If you continued a blocked investigation in Claude Code, let that turn finish and close the interactive session first. The panel checks `claude agents --json` before resuming. Only an explicit investigation resume can accept a later completed turn in the same conversation after verifying the saved transcript prefix. Planning and implementation still require the exact latest receipt.

After a blocked investigation or plan, **Continuar con la evidencia reunida** uses two turns in the same Claude chat to consolidate existing findings and prepare a plan without tools or fresh queries. Keep any unverified checks in the plan. Implementation still requires separate authorization.

## Private PR reviews

Open **Reviews** in repository mode to see one card per PR in the review stage, including your own and teammates’ PRs. The list uses existing snapshots. A Linear issue by itself does not identify a PR. The personal review workflow needs Git read access, authenticated GitHub CLI access, the repository in `repositories.json` and the local skill at `~/.codex/skills/ender-pr-review/SKILL.md` with its evidence, pipeline and ticket-scope references. These private files are not bundled.

**Review externo en curso** identifies a review linked by a monitor. **Ver en vivo** polls the local Codex app-server for the most recent 32 items and displays assistant messages and tool progress for the matching PR and commit. The panel keeps unconfirmed work reserved. A verified end releases the local reservation without closing the PR or changing the monitor.

- **Nuevo review en otro chat** lets you choose a provider, model and effort.
- **Repetir en la misma sesión** requires a completed Codex turn, a matching profile and the original model and effort. Confirming checks the latest turn before and after resuming the exact thread. A changed turn stops the request. No other chat starts automatically.

1. Choose **Hacer review**, select the provider, model and reasoning effort, then confirm. The agent receives the local skill, its references, the exact comparison and any linked ticket URL. It runs one private turn in a separate checkout under `.control/personal/reviews/<attempt>`. By default the review starts in its own chat. Active or uncertain work on that PR reserves its slot.
2. Inspect the verdict, evidence, limits and findings. **Repetir review** checks GitHub again, including when a monitor still lists an older SHA. Each attempt has a fresh checkout. The panel keeps earlier reports and marks a report stale if the base or HEAD changed during review.
3. Choose **Revisar borrador para GitHub** on a finding to edit its general PR comment. Preview the exact destination, identity and text before confirming the individual send. Both steps recheck the open PR, base and HEAD. The panel never submits a formal approval or requests changes.

## Stage skills

With a repository configured, open **Skills** to edit and preview the Markdown instructions for each of the eight stages. **Guardar skill** applies to future turns across cases on this Mac. The panel takes a snapshot when it reserves a turn. Private overrides live in SQLite under `.control/`. **Restaurar original** restores the matching [built-in skill](stage_skills). A stale edit returns HTTP 409.

- **Investigando** and **Plan** run consecutively in one chat. Both can consult the local shell and MCP tools subject to the provider's permissions. **Implementación** runs only after explicit authorization of the plan.
- **Comprobar etapa** runs one report for **Detectado**, **Review**, **Merge**, **Deploy** or **Validado** on eligible cases. It uses the verified chat if one exists. It cannot authorize implementation, merge, deploy or advance the case. A pending plan takes precedence.
- Each native case workflow turn sends the selected stage skill and that case's snapshot, links, summary, personal notes, imported events, previous reports, plans and decisions to the selected provider. Review sensitive notes before starting. A provider change carries that case history to the new provider. Data from other cases and authentication receipts are excluded.
- The panel retains complete reports and accepts any nonempty list of plan steps. Provider context windows and output limits still apply. The HTTP request size limit for saving a skill or summary is 8 MiB. The isolated launcher without a repository keeps its restricted inputs and tools.

## Trust boundary

- The dashboard listens on IPv4 loopback without a password. Any local process that can connect to the port may access it. Use a trusted, single-user machine. Do not expose it on a network or through a tunnel.
- Use only trusted repositories and CLI profiles. Native agent mode uses local shell tools and configured MCPs. Agents may send case identifiers, links, repository contents and tool results to their provider. Shell restrictions do not constrain remote MCP permissions. Some interactive permission requests stop a headless job.
- Keep `.control/`, local profiles, transcripts, private settings, credentials, and any real case files out of Git. The local database has no additional encryption.
- Markdown, highlighted code and Mermaid render locally. Launch HTML or inline JavaScript only after reading it. Scripts run in an isolated frame. Loading a remote image contacts that server.

## Development

```sh
python3 -B -m unittest discover -s tests -v
PYTHONPATH=. python3 -B tests/browser.py -v
```

CLI integration tests require compatible CLI installations. The optional browser suite uses Playwright for Python with Chromium. Tests use disposable data, local transports and synthetic providers. They do not verify live permissions for external writes.
