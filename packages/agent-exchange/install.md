# Setting up agent-exchange

For the main session, after the owner said yes to the install plan. Work through the steps in order; each ends with a
check. Only add, never overwrite: a file or entry that exists is extended, not replaced. What only the owner does is
marked "Owner". The assistant never starts the server and never reads a secret file. The server has no authentication: any
program of any user on this computer can read and write the stored entries and messages; only browsers are kept out, by
the Host and Origin checks.

## 1. Port

- Assistant: the question `agent-exchange-port` comes from the package flow (`python .act/scripts/packages.py settings
  agent-exchange`); it asks it once, suggests `8770` and stores the answer there.
- Owner: answers; picks another port only if `8770` is taken.
- Check: `packages.py settings agent-exchange` shows an answer for the key.

## 2. Start the server

- Owner: starts it in a terminal of their own and leaves it running:
  `python .act-local/packages/agent-exchange/post-template/scripts/agent_exchange_server.py` (add `--port <port>` when the port is
  not `8770`). The data folder is `.act-agent-exchange` in the home folder, outside every project; `--data-dir <path>` or the
  environment variable `ACT_AGENT_EXCHANGE_HOME` names another place, never one inside a git work tree. The terminal prints
  the address of the web page, `http://127.0.0.1:<port>/`. A data folder made by another version stops the start with a
  message naming the folder, and nothing is migrated: one made by the earlier, token-based version the owner moves or
  deletes; one made by a newer package means this package is out of date — update it instead of deleting the folder.
- Check: the owner confirms that the terminal shows the server listening and the address opens the page.

## 3. The MCP entry

- Assistant: proposes this entry for `.mcp.json` and writes it only after the owner's yes (the main session writes it;
  `R-safe-git-metadata` covers the file for workers). `<project-id>` is the id of this project (lower case letters,
  digits, `.`, `_`, `-`; at most 64 characters, starting with a letter or digit); the project registers itself under it on
  its first request. Take the project folder's name in lower case unless the owner names another; before writing,
  the owner checks on the web page or with `--list-projects` that no other project uses the id yet: two projects with
  one id share one record and overwrite each other's entries. At most 100 projects register themselves; a request
  beyond that gets 403 with a message. The entry:

```json
{"mcpServers": {"agent-exchange": {"type": "http", "url": "http://127.0.0.1:<port>/mcp/<project-id>"}}}
```

- Owner: says yes or no; restarts Claude Code (no special environment is needed), then approves the server when Claude Code
  asks.
- Check: after the restart `list_projects` of the MCP server `agent-exchange` returns this project. A refusal (403 or 404)
  is reported with its message (`R-safe-access-refused`), not retried with other values.

## 4. First round

- Assistant: runs the skill `agent-exchange-sync` once and reports what the server now holds.
- Owner: opens the web page and sees the project with its open entries; the page updates itself every few seconds
  and saves each input shortly after typing (no Save click needed; Save buttons only without JavaScript). Question and
  todo text show as formatted Markdown with id and date as badges, one free-text field per question; a confirmed entry
  disappears from the page.
- Check: counts on the page match the inbox of the project.

## Way back

- Assistant: removes the `agent-exchange` entry from `.mcp.json` first, after the owner's yes (a project removed with
  `--remove-project` while its entry stays registers again on its next request), then runs
  `python .act/scripts/packages.py remove agent-exchange` (after the plan and the owner's yes).
- Owner: stops the server and deletes the data folder (`.act-agent-exchange` in the home
  folder, or the one chosen) if the stored entries and messages are no longer wanted.
