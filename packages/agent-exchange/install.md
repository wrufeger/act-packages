# Setting up agent-exchange

For the main session, after the owner said yes to the install plan. Work through the steps in order; each ends with a
check. Only add, never overwrite: a file or entry that exists is extended, not replaced. What only the owner does is
marked "Owner". The assistant never starts the server, never reads or asks for a token and never reads a secret file.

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
  a login link for the web page; it is valid for this run only.
- Check: the owner confirms that the terminal shows the server listening and the link opens the page.

## 3. Register this project

- Owner: runs `python .act-local/packages/agent-exchange/post-template/scripts/agent_exchange_server.py --add-project <id> --name
  "<name>"` once per project (id: lower case letters, digits, `.`, `_`, `-`). The command prints a token once and the
  name of the environment variable, `ACT_AGENT_EXCHANGE_TOKEN_<ID>` (id upper-cased, `-` written as `_`). The owner sets that
  variable for their user and never pastes the token into a chat or a file of the project.
- Assistant: asks for nothing but the id and the confirmation that the variable is set.
- Check: the owner confirms the variable is set; `--list-projects` shows the id (it never prints tokens).

## 4. The MCP entry

- Assistant: proposes this entry for `.mcp.json` and writes it only after the owner's yes (the main session writes it;
  `R-safe-git-metadata` covers the file for workers). The token is only ever the `${...}` reference, never a value:

```json
{"mcpServers": {"agent-exchange": {"type": "http", "url": "http://127.0.0.1:<port>/mcp",
  "headers": {"Authorization": "Bearer ${ACT_AGENT_EXCHANGE_TOKEN_<ID>}"}}}}
```

- Owner: says yes or no; restarts Claude Code from an environment that has the variable, then approves the server
  when Claude Code asks.
- Check: after the restart `list_projects` of the MCP server `agent-exchange` returns this project. A 401 is reported with
  its message (`R-safe-access-refused`), not retried with other values.

## 5. First round

- Assistant: runs the skill `agent-exchange-sync` once and reports what the server now holds.
- Owner: opens the web page and sees the project with its open entries.
- Check: counts on the page match the inbox of the project.

## Way back

- Assistant: `python .act/scripts/packages.py remove agent-exchange` (after the plan and the owner's yes), and removes the
  `agent-exchange` entry from `.mcp.json` after the owner's yes.
- Owner: stops the server, removes the environment variable, and deletes the data folder (`.act-agent-exchange` in the home
  folder, or the one chosen) if the stored entries and messages are no longer wanted.
