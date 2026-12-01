# Security policy

## Supported versions

wc3-mcp ships from this repository. Fixes land on `master` and go out in the next
tagged release; security fixes are backported to the latest release only.

| Version | Supported |
| ------- | --------- |
| 1.17.x  | Yes       |
| < 1.17  | No        |

## Reporting a vulnerability

Please do not open a public issue. Report privately through GitHub Security
Advisories: [Report a vulnerability](https://github.com/BenqsXd/wc3-mcp/security/advisories/new).

Include the affected version, the tool or file involved, what an attacker gains,
and steps to reproduce it. If a map or asset is needed to reproduce, attach the
smallest one that still triggers the issue.

Expect an acknowledgement within 7 days and a fix or mitigation plan within 30 days
of a confirmed report. Credit is given in the advisory unless you ask otherwise.

## Scope

In scope:

- The MCP server and its tools (`src/wc3mcp`), including map, campaign, AI, script
  and asset handling of untrusted input files.
- The manifests and skill that define what gets run: `plugin.json`, `mcp.json`,
  `.claude-plugin/`, `.cursor-plugin/`, `gemini-extension.json`, `skills/`.

Out of scope:

- Warcraft III, the World Editor and Battle.net itself; report those to Blizzard.
- Anything that requires the user to run untrusted code as themselves.

## Handling of credentials

The tools never type, read or store Battle.net or Blizzard credentials. `game_test`
starts the game through the Battle.net desktop app, which supplies its own session.
