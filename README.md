# wc3-mcp

An MCP server and Claude Code plugin for making Warcraft III maps with Claude. It works directly on map files and can also drive the World Editor and the game.

- **Maps:** create maps (JASS or Lua), and edit map info, imports, object data, GUI/JASS/Lua triggers, terrain, regions, cameras, sounds and placed units, items and doodads.
- **Scripts:** build `war3map.j`/`war3map.lua` the way the World Editor does, validate them with pjass/JassHelper, and check maps for errors.
- **More content:** campaigns (`.w3n`), AI files (`.wai`), and models and textures (MDX/MDL, BLP/DDS).
- **Desktop:** drive the World Editor and run maps in the game (`game_test`).

The plugin also installs a skill (`wc3-map-making`) that tells Claude how to use the tools.

## Prerequisites

| Requirement | Why |
|---|---|
| **Windows 10/11** | The editor and game drivers use the Win32 API (pywin32). |
| **Warcraft III 3.x (Reforged), installed with Battle.net** | Game data, pjass and JassHelper are read from the install. The install is found automatically; otherwise set `WC3MCP_INSTALL`. |
| **[uv](https://docs.astral.sh/uv/getting-started/installation/)** | Runs the server. On first start it downloads Python 3.13 (if missing) and the Python packages `mcp`, `pywin32`, `numpy` and `pillow`. |
| **[Claude Code](https://docs.claude.com/en/docs/claude-code)** | Hosts the plugin (any MCP client works with the manual setup below). |
| The Battle.net desktop app, logged in (for `game_test` only) | A game started on its own has no Battle.net session and asks for a login. `game_test` therefore lets the app start the game, the way its Play button does, and the app hands the game its own session. Log in to the app once yourself with "Keep me logged in"; the tools never type, read or store credentials. The first run stores the map's path in the app's launch options for Warcraft III and restarts the app once; without the app, `game_test` flashes the game window and waits for you to log in there. |

Install uv (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

## Install in Claude Code (plugin)

Run in Claude Code:

```
/plugin marketplace add BenqsXd/wc3-mcp
/plugin install wc3-mcp@wc3-mcp
```

Or from a terminal:

```powershell
claude plugin marketplace add BenqsXd/wc3-mcp
claude plugin install wc3-mcp@wc3-mcp
```

Restart Claude Code. `/mcp` should list the `wc3` server. The first start takes a minute while uv installs the packages.

Try it: *"Create a 64x64 Lordaeron Summer map at C:\Maps\Arena.w3x with a hero for player 1, then test it in the game."*

## Codex, Copilot CLI, Cursor, Gemini CLI, DeepSeek and other harnesses

The repository is also an [Agent Plugins](https://agent-plugins.org) plugin (`plugin.json`, `mcp.json`,
`skills/`), a Codex/ChatGPT and a Cursor marketplace, and a Gemini CLI extension:

```bash
codex plugin marketplace add BenqsXd/wc3-mcp                    # Codex / ChatGPT, then /plugins
copilot plugin install BenqsXd/wc3-mcp                          # GitHub Copilot CLI
gemini extensions install https://github.com/BenqsXd/wc3-mcp    # Gemini CLI
```

Any other MCP client starts the server with `uvx --from git+https://github.com/BenqsXd/wc3-mcp wc3-mcp`.
[docs/harnesses.md](docs/harnesses.md) has every harness, DeepSeek's agents included, and `WC3MCP_TOOLS` for
clients that cap the number of tools.

## Manual setup (any MCP client, no plugin)

```powershell
git clone https://github.com/BenqsXd/wc3-mcp
cd wc3-mcp
uv sync
claude mcp add wc3 --scope user -e PYTHONPATH="$PWD\src" -- uv run --directory "$PWD" python -m wc3mcp.server
```

For other clients, run `uv run --directory <repo> python -m wc3mcp.server` over stdio with `PYTHONPATH=<repo>\src`. With plain pip instead of uv, run `pip install mcp pywin32 numpy pillow` on Python 3.13+, then `python -m wc3mcp.server` with the same `PYTHONPATH`. To get the skill too, copy `skills/wc3-map-making` to `%USERPROFILE%\.claude\skills\`.

## Configuration

All settings are optional environment variables:

| Variable | Default |
|---|---|
| `WC3MCP_INSTALL` | Warcraft III folder from the registry, else `C:\Program Files (x86)\Warcraft III` |
| `WC3MCP_DOCUMENTS` | `Documents\Warcraft III` (follows OneDrive redirection) |
| `WC3MCP_HOME` | `%LOCALAPPDATA%\wc3mcp` (working copies, backups, logs, tool copies) |

The game install is never modified. Maps are edited in working copies; `map_save` backs up the original before replacing it.

## Classic Warcraft III (1.26 / 1.27)

A classic install (a folder with `war3.exe` and the `.mpq` archives, no `_retail_`) is read through StormLib and
launched straight from `war3.exe -loadfile <map> -window`. Point `WC3MCP_INSTALL` at that folder.

- **What is supported**: MPQ archives, w3i v25, WTG/WCT (classic trigger data), legacy `war3mapUnits.doo`, YDWE
  TriggerData, script build/validate with `pjass-classic.exe` (classic 1.27's `Blizzard.j` is rejected by the newer
  pjass), and `game_test` / `probe` runs with result files and screenshots.
- **`-loadfile` path limit**: 1.27 copies the argument into a 64-byte buffer, so a map path longer than 53 characters
  is ignored and the game stays at its main menu (showing its "cannot initialise sound device" dialog). `game_test`
  runs such a map from a short `w3.*` copy beside `war3.exe` and watches that copy.
- **Player slots**: classic has 16 player slots (`Player(0..15)`); `Player(16..23)` crashes 1.27. The probe's
  chat/click watcher and force ids only loop over the slots the game accepts.
- **Probe data**: classic `PreloadGenEnd` writes under the game folder (`<install>\wc3mcp\...`), not
  `CustomMapData`, and `game_test` reads the report from there.
- **Not covered yet**: `map_new` still writes a Reforged-era script skeleton (`SetPlayerRaceSkin` and other
  Reforged-only calls), which classic pjass rejects.

## What's new in 1.17

- **`game_test tail=N`** keeps more report lines in the short answer.
- **`wc3_batch summary=true`** leaves `game_test`, `game_status` and `game_close` steps as they answered, so probe
  reports are not cut away.
- **`asset_info`** says when a model is emitters only and so has no extent to read its size from.
- Skill: Engineering Upgrade's buff and hidden geosets, attached effects and unit scale / alpha, looping of common
  spell models, `ProbeScreenshot` timing.

## What's new in 1.16

- **`map_validate` `levels_hole`** (error): a per-level field stored at some ranks but not at every rank above the
  base object's level count - the game reads the base object's data there. **`objdata_edit` `fill_levels`** fills
  the ranks.
- **`timeout` counts from the moment the map runs**; a slow launch (up to 300 s) no longer fails a run.
- **A run whose map never started carries `last_screen`**, the game window as last seen, so a failed login is
  told from a map that does not load. An empty `Battle.net.config` is named in the error.
- **Short answers, shorter**: `game_close` answers like `game_status`; a trimmed report keeps its first 5 lines
  as well as its last, and the whole report is in `probe.report_file`; long `camera`, `marks` and
  `named_screenshots` lists come back as counts.
- **`triggers_edit`** lists under `existing` the variables an `existing_ok` op found already there.

## What's new in 1.15

Cheaper sessions: an answer stays in the conversation and is paid again on every later turn, so bulk stays on disk.

- **`game_status` and `game_test` answer short by default** (`brief=false` for logs and messages). A result file of
  more than 20 lines comes back as its path and first lines; checks as a count and the names that failed.
- **Smaller pictures**: `screenshot_crop` and `screenshot_scale` shrink what a run saves; **`image_sheet`** puts a
  screenshot series on one contact sheet; **`image_diff`** says in text whether two frames differ.
- **Function-level script access**: `trigger_get outline=true` (functions with line ranges), `function="Name"` (one
  function), and `triggers_edit` `script_replace` with `"function"` replaces a function by name.
- **`objdata_get modified_only=true`**, **`wc3_batch summary=true`**.
- **`wc3_usage`**: estimated tokens per tool and the largest answers, from `usage.jsonl` in the server's folder.

## What's new in 1.14

- **`brief=true`** on `game_status` and `game_test`: the short result (state, result files, checks, last report
  lines, screenshots as dir / prefix / count / times) without logs and the message log. A poll costs a few hundred
  tokens instead of thousands.
- **`ProbeScreenshot("name")`** takes a picture at the moment the probe code asks for it; **`ProbeMark("name")`**
  notes the game time of a moment and the result names the nearest picture of the series;
  **`screenshots_from=S`** starts a series late. **`ProbeLearn(hero, ability)`** says why a hero learned nothing.
- **`asset_info`**: `drawn_by` lists how each part of a model blends and says when a model is additive only (it
  barely shows on snow); `detail="tracks"` gives, per sequence, event times, when emitters and geosets turn
  visible, and when moving nodes are lowest - the moment of an impact. Game paths work as scripts write them
  (`.mdl` for `.mdx`, `.blp` for `.dds`, either slash).
- **`objdata_edit previous_ops_file`** applies only what a generator changed since its previous run, so fields
  later passes set in the map stay. A batch can delete an id and create it again; an unknown field answers with
  `did_you_mean`; levels on a copy of an item ability get a warning.
- **`script_validate lint=true`**: rule `effect_death` for `DestroyEffect(AddSpecialEffect(...))` of a model
  that has a Stand and a Death sequence (it shows nothing).
- **`game_test`** names another Warcraft III process (`other_games`) when the game exits before the map runs.

## What's new in 1.13

- **`ProbeFinish()`** writes a probe's report at once, so a game of unknown length ends its own run instead of
  waiting for `probe_seconds`; **`ProbeBool(condition)`** gives "true"/"false" (JASS has no `B2S`).
- **`game_status wait=N`** answers when the background run ends or after N seconds: a poll without a sleep.
- **Late report lines are kept.** Lines a probe reports after its report file was written are merged in from the
  partial file, and a run that ended before the report gets the partial file as its probe result.
- **A game window that cannot be captured no longer fails the run** (it ended as `game_failed` with the game left
  open); a run that does fail now closes its game.
- **`replay_read`** says what a replay does not hold: no unit state, so "a unit disappeared" needs a probe.

## What's new in 1.12

- **`replay_read kinds=["cast", "learn"]`** pairs each command-card press with the order it led to (ability,
  target) and lists learned abilities, and says that a replay never shows whether a cast took effect.
- **`map_flow` counts custom types' footprints.** A unit, doodad or destructible type the map made or changed
  (a shop copied from the Goblin Merchant) was looked up in the stock data only and blocked nothing.
- **`editor_dropped` lists real losses only**: fields whose value equals the base object's are left out.
- **`game_close` answers with the finished run** (it failed with a JSON error when it ended a run that held
  screenshots).

## What's new in 1.11

- **Runs in more agents.** Besides the Claude Code plugin, the repository is an Agent Plugins 1.0 plugin (Codex and
  ChatGPT, GitHub Copilot CLI, Cursor), a Codex and a Cursor marketplace and a Gemini CLI extension, and
  `uvx --from git+https://github.com/BenqsXd/wc3-mcp wc3-mcp` starts it in any MCP client (DeepSeek's agents
  included). See [docs/harnesses.md](docs/harnesses.md). Tool descriptions fit OpenAI's 1,024-character limit;
  `WC3MCP_TOOLS` exposes a subset for clients that cap the tool count.
- **Loading screens get their key on their own.** The full PRESS ANY KEY bar is found anywhere in the bottom of
  the window on any background (a map's own loading screen, any window shape), the screen is read even while you
  work in another window, and keys go to the game window only. If the prompt is still not recognised, a key goes
  to the game every 5 s once it has loaded the map 20 s. `loading_screen` says how it was dismissed. Verified live
  on a map with a 16:9 loading screen model.
- **A run closes what it started**, handed-over game processes and crash reporters included (`closed_also`).
- **A dialog the map opens is reported at once** in a probe run (`run.dialog_open`, `dialog_shown`).
- **`objdata_edit` upsert says when it renamed an object** (`renamed`); `expect_new: true` refuses a taken id.
- Lint: a handle handed to one of the map's own functions is not a leak, and `R2I(x * y + 0.001)` counts as
  rounded.

## What's new in 1.10

- **Probes run on protected maps.** A map without trigger data (a `map_protect` build, or any script-only map) gets
  the probe straight into its script, so `game_test probe=true` checks the build that ships. Probe code there can
  call only natives and Blizzard.j functions, since the map's own names are renamed. Verified live on a protected
  build.
- **`replay_read` and `desync_read`.** A replay's players, chat, leaves and each player's orders (Reforged actions
  0x76-0x7A included), and a desync log's sections by name, with several players' logs compared. `wc3_help("replays")`.
- **`map_flow sight` and `open_near`.** Whether one point sees another (higher cliff levels and sight-blocking
  destructibles, the first blocker named), and open, reachable ground in sight of a point, for placing test units.
- **`game_regress`** runs a folder of probe files after a game patch and reports every check whose verdict changed
  since the last run; a starter suite ships in the skill (`regress/`).
- **`game_test loading_screenshot=true`** saves one picture of the map's loading screen when its bar is full.
- **`probe.script_started`** gives the game time the probe script began; `wc3_help("game_test")` says when each part
  of a probe runs (dialogs pause the game, and so the script).

## What's new in 1.9

- **Maps with their own loading screen run in `game_test`.** Whether the map loads is now read from the map file the
  game holds open instead of from pixels: a loading screen model (or teal ground) that looked like the main menu made
  every run start the game again and end `stuck_at: "main_menu"`. The full loading bar is found at any height, so
  such a screen gets its key press too. Verified live on a map with a custom loading screen model.
- **Blizzard's login queue is waited out** (`login_queue.seconds`, not counted against the timeout) instead of
  being read as a stuck menu and restarting the game, and screenshots start only once the game has the map.
- **Plain runs end by design.** A run with no results ends once the map runs and its screenshots are taken
  (`ended`), instead of sitting at the map's first dialog until the timeout.
- **Probes report a person playing along.** `probe.user_input` lists chat lines and counts mouse clicks by human
  players during the run (JASS maps). Keep hands off the game window during probes.
- **`game_status` stays small**: a long probe's `run.partial` keeps its last 100 report lines and messages
  (`tail`, `grep`, `left_out`). `loading_screen_note` no longer guesses a cause.

## What's new in 1.8

- **`map_protect`** writes a copy of a saved map that plays in the game but that the World Editor refuses to open
  ("Level Info data missing or invalid", and "Unit data missing or invalid" if someone repairs w3i). The copy has
  no editable sources: GUI triggers, trigger text, placed units, regions, cameras, sounds, the import list and the
  listfile are left out, and war3map.w3i ends after the forces. The script is obfuscated: every JASS function,
  global, local and parameter gets a random look-alike name (`lIl1I1...`), including literal `ExecuteFunc` targets,
  and comments and layout are removed. Lua maps get their own global functions and `udg_`/`gg_`/`Trig_` names renamed.
  Checked live: the editor refuses the copy, and JASS and Lua copies run in the game.
- **`map_unprotect`** restores the original byte for byte. At protection time the original goes into a vault in
  `WC3MCP_HOME\protected`, keyed by the protected file's SHA-256. A restore reads that vault and never reverses the
  protection. Maps protected on another machine, or changed since, are refused with `not_ours`.
- Limits: the game has to read terrain, object data, strings and imported assets, so MPQ tools can still extract
  them. The protection removes the editable sources and makes the code unreadable. It cannot hide assets.
- `editor_map open` fails at once with `load_failed` and the editor's message when the editor cannot load a map,
  instead of waiting 120 s behind the error box.

## What's new in 1.7

- **Long game tests are safe to watch.** Every `game_test` run has its own thread, so an interrupted waiting call no
  longer loses the run: it finishes and `game_status` holds the result. A JASS probe rewrites what it reported so far
  every 30 s of game time, shown in `game_status` as `run.partial`. `probe.message_to` says whom each message was
  shown to, `screenshot_times` gives each picture's game time, and every result carries `server_version`.
- **Probe helpers stay with their probe.** A `.j` path given as `probe_functions` is read, and `<probe>.functions.j`
  beside a `probe_script_file` is picked up.
- **`map_flow areas=true`** labels every walkable area (largest first, rect, a walkable sample point) and, with
  `grid_step`, gives a run-length label grid - the data for keeping blinks and spawns on reachable ground.
- **Clashes are named.** `objdata_edit` upsert onto an id with another base refuses with `base_mismatch`;
  `triggers_edit` warns when a variable op declares a name that exists (who uses it) and refuses another type.
- **New checks.** Lint: real literals of 2^31 or more, `R2I` of a product without `+ 0.5`, unknown string escapes
  (also flagged when `triggers_edit` writes the script). `map_validate`: `shop_select` (a shop without Select
  User lists nothing), `shop_slots` (12 items show 11), `model_missing` / `model_hd_only` for model paths in object
  data, and `locked_ability` now covers abilities the script adds.
- **Smaller.** `data_get` / `objdata_get` with `fields` return only those fields. Curse's 3-letter `Crs` field no
  longer breaks a level extension. `editor_map save quit_after=true` ends a round trip with the editor closed.

## What's new in 1.6

- **`game_test` says why a map never started.** `focus` names the windows that took the foreground while the game
  loaded (`lost_to`), the Battle.net app's windows are minimised once the game shows (`launcher_minimized`), and a
  map whose log says it loaded but never started comes back `stuck_at: "loading_screen"`. A login screen that
  cleared on its own says so (`login.seconds`, `login.note`). `probe_functions_file` reads the probe's functions
  from a file.
- **Icons in classic graphics.** `data_get kind=icon` answers `classic`, `hd` and the storage `layers`;
  `map_validate` warns `icon_hd_only` for object data that names an icon only the HD graphics have (about 800
  command buttons) - it draws as the green square in classic graphics.
- **Compact results for loops.** `data_search` reports the whole `count` (and `capped` past 500) and takes
  `fields`; `placed_list` takes `fields`; `map_flow` targets drop the sampled route unless `verbose`, and `min_gap`
  keeps only the narrow or unreachable ones; `terrain_edit` answers cliff totals (per op with `verbose`).
- **Generators can run twice.** Deletes in `elements_edit`, `objdata_edit` and `placed_edit` take `missing_ok`;
  `placed_edit` deletes everything of a kind in an `area` (optionally some `types`).
- **Smaller things.** `placed_edit clamp_scale`; new tool `image_crop` to look closely at part of a screenshot;
  `editor_map save` reports object data fields the editor dropped (`editor_dropped`); `editor_map close` with no
  editor is not an error; `map_validate levels_unset` for extended abilities that keep stock values between written
  levels; more measured notes on natives and in the skill.

## What's new in 1.5

- **`game_test` gives the user's launcher back.** Every run - however it ends - puts the Battle.net app's launch
  options back and deletes the launch copy; before, a Play in the app started the last tested map in a window.
  `game_status` reports what a Play would start today, and `game_close` restores after a crashed run.
- **Shops.** `objdata_edit` no longer calls `isto` 0 "unlimited" (it means never in stock) and warns on it;
  `map_validate` reports `shop_stock`, `shop_hotkey` and `icon` (a path the game does not have), and
  `balance_report kind="shop"` reads a whole shop card with what stops each purchase.
- **Order strings.** `data_search kind=order` says whether a shipped ability uses a string (`backed`) and whether
  the game resolved it (`resolves`); `map_validate` reports `channel_order` for a Channel on a string `OrderId`
  does not know, and `channel_levels` for a Channel with no button at some ranks. A game test sweeps every string.
- **Object data.** `upsert`, `quiet=["extended_levels"]`, buttons off the card (`arpy` -11), the classic-graphics
  default the World Editor compares art fields with, and `learn_card` for hero abilities on one learn-menu cell.
- **`game_test probe_init`** runs at map initialization, before any dialog; `ProbeSkipDialogs()` keeps dialogs shut.
- **`data_get kind=native`** carries `observed`: what the game was seen to do where a native's name promises more.
- Smaller: globs for every `data_search` kind (`kind=sound query="*"`), `placed_list type` (one or a list), `.mdl`
  paths resolve in `data_get`, `button_cells` over every ability, `wc3_batch` calls inherit `path`, a snapshot
  without a label names the parameter, and `ui_edit` writes a `.toc` the game can load.

## What's new in 1.4.1

The live World Editor calibration, which 1.4 left open, has run. It confirmed the 1.3 cliff rule - the editor
rewrote none of the levels `terrain_edit` settles - and found one defect in the derived pathing.

- **A cell counts as deep water only where its shallowest point is deep.** The tools judged a cell by the water
  depth at its centre, the editor by the cell's shallowest point, so a sloping shore came back one cell narrower
  than the game has it. Against an editor-saved `war3map.wpm` that took the disagreement from 0.58 % of the cells
  to 0.05 %, with the deep-water threshold unchanged.
- **`editor_map action="save"` answers the Reminder box** a map still named "Just another Warcraft III map" gets on
  every save. It used to wait for that box to close by itself, which hung the save until its timeout.

## What's new in 1.4

The rest of the map-session feedback that 1.3 started.

- **Doodads and destructibles with a fixed rotation** (`dfxr`/`bfxr`) now stand and path at that angle, as the World
  Editor and the game do. Gates and trees no longer leave slits that only existed in the tools' own footprint.
- **`mirror` refuses an image that overlaps its source**, and `axis: "rot4"` fills the other three quadrants from one
  untouched quadrant.
- **A brush area narrower than the 128-unit corner spacing** snaps to the nearest corner line (result: `snapped`)
  instead of failing.
- **`map_flow` warns while the terrain pathing it used is derived**, and `layout_check` reports `narrowest`: the
  tightest gap on the walk between two start locations.
- **Scenery says what it blocks.** `data_search` carries `pathing` and `blocks` per doodad and destructible;
  `scatter` and `cluster` warn about blocking types, and `cluster` warns when it places fewer than `count`.
- **`data_get`** lists field names that matched nothing under `unknown_fields`, and finds an icon or model by its
  bare name (`BTNChainLightning`).
- **`data_search kind=order`**: every order string with its targeting and the abilities that use it.
- **Per-level values from a line or a list**: `{"from": a, "step": s}`, `{"from": a, "to": b}`, `[v1, v2, ...]`, and
  a text field from `{"template": "... {Htb1} ... {level} ..."}` rendered per level from the object's own values.
- **`objdata_edit` warns** about a lowercase hero copy and about more than 5 abilities in `uhab`; the `isit` range
  error names the unlimited-stock shape.
- **`map_validate`** gains `hero_id_case`, `hero_ability_slots`, `hero_skill_points`, `channel_target` and
  `waygate_self`; **`balance_report kind="ability"`** lists abilities sharing a command-card cell.
- **A map with no triggers stays workable**: the Triggers section is put back instead of `not_editor_script`, and
  deleting the last trigger warns.
- **`damage_detection` handles the event as a condition**, inside the damage call; new lint rules cover effect
  leaks, corpses in group enumerations, item-event re-entry and damage handlers registered as actions.
- **Probes write their report at the end** (a `PreloadGenClear()` in probe code no longer loses it) and every run
  reports `handles`, with `ProbeHandleCount()` for sampling around a loop.
- **`editor_map action=quit force=true`** ends an editor stuck in a long operation; **`map_status`** reports file
  sizes and custom/modified object counts per kind.

## What's new in 1.3

- **Cliff steps settle themselves.** The World Editor keeps neighbouring corners (diagonals included) at most 2 cliff
  levels apart and rewrites anything steeper when it loads a map. `terrain_edit` now does it first: an op's own
  corners keep the level asked for, the ground around them steps, and the result reports `cliffs` per op. A carved
  corridor keeps its full width, a 2-tile doorway stays open, and what the tools read is what the editor keeps.
  Terrain written by an older version is lowered to valid steps on the next edit, with a warning.
- **Profile sections match ids whatever their case**, so `Ycgd`'s model (section `[YCgd]`) is found and `model_ok`
  tells the truth.
- **`constants_get`** takes `query` (over keys and the editor's display names) and returns keys it does not know
  under `unknown` beside the ones it answered.
- **A library custom script** gets an `InitTrig` that only creates the trigger, instead of registering a function
  that takes parameters (which fails pjass).

## What's new in 1.2

- **Game tests no longer ask for a Battle.net login.** The game started on its own (`Warcraft III.exe -launch -loadfile ...`) has no session, and signing the Battle.net app in does not give it one - which is why 1.1's sign-in did not help. `game_test` (`login="auto"`) now has the **app itself start the game**, the way its Play button does (`-launch -uid w3`), and the app hands the game its own session: no login screen, and no password read, typed or stored anywhere. The map is copied to one fixed path inside the server's folder and that path is stored in the app's launch options for Warcraft III, so only the first run has to restart the app; the copy is removed when the run closes the game. Verified live: from `--exec=launch W3` to the map's loading screen in 13 s, `login.screen_seen: false`. The app has to be logged in once, with "Keep me logged in".
- **`constants_get` / `constants_edit`**: the World Editor's Gameplay Constants (`war3mapMisc.txt`) as a typed tool - the hero level cap, the experience formula, `HeroAbilityLevelSkip`, revive costs, illusion and aura rules. Every key the game defines with its default and where it comes from; a misspelt key is refused instead of silently ignored, and `map_validate` warns about one already in a map.
- **More ability ranks now carry values.** Raising `alev` above the base ability's own level count used to leave every per-level field at the base's ranks; `objdata_edit` repeats the last value into the new ranks, as the World Editor does, and reports what it filled in (`extended_levels`).
- `objdata_edit` accepts the numeric strings `data_get` hands back (`"0"`, `"600.5"`), and `null` clears a field or one of its levels - there was no way to unset `aubx` before.
- **`balance_report` reads a hero as a hero**: life, mana, armour and damage computed from `ustr`/`uagi`/`uint` and the gameplay constants at level 1 and at the level cap, and compared with the stock heroes instead of Peasants (every hero's unit fields say life 100, mana 0, damage 2).

## What's new in 1.1

- **No more logins by hand for game tests** (usually): when the game shows the Battle.net login screen, `game_test` (`login="auto"`) closes it, starts the game once through the Battle.net desktop app - which signs it in with the app's own remembered login, no credentials involved - and runs the map again. When that is not possible it flashes the game window, plays a warning sound and waits `login_wait` seconds for you, then carries on in the same call. `login="wait"`, `"battlenet"` and `"stop"` pick one behaviour. A game that lands on its main menu instead of the map after a login is started again (`relaunched`).
- **Deep water is unwalkable** in every walkability the tools compute (terrain pathing, `terrain_render pathing=true`, `map_flow`, `layout_check`, `map_validate reachable`): deeper than about 53, measured against the editor's own pathing on the shipped maps (flat water up to 51.95 deep is always walkable there, from 56.4 never). Water heights are now right on every tileset: Ashenvale, Underground, Dungeon and Outland draw their water at their own offset (Outland water is never walkable).
- **`map_flow origins/targets`**: can a unit walk from these points, regions or start locations to those, on the game's 32-unit pathing cells, with every placed object's footprint turned the way the editor turns it? `sealed: true` proves a tree wall, a moat or a cliff ring closed; a leak comes back with the gap and where it is.
- The `river` brush put its water 89.6 too low and ignored cliff levels; it now takes `water_level`, joins standing water at its level, keeps a promise with `walkable: false` (a channel units cannot wade) or `true` (a ford), and reports the depths it made. `coast` had the same bug and is fixed; every water op reports its stored level and depth range.
- `game_test screenshots=N` works while the map runs (the series used to start on a log line the game writes late, so it was empty in real runs); it starts at the probe's start marker and lists frames it could not take with the reason.
- `terrain_render area` draws only that part of the map (up to 16 px per tile) and says which rectangle it drew; a heightmap export now returns its `base` and `amount`.
- `elements_edit`, `info_edit` and `strings_edit` take `ops_file`; `terrain_edit quiet` silences the unbuildable-tile or stale-files warnings on a scenery map.
- `layout_check` says why objects stand on bad ground, per kind: deep or shallow water, cliff, boundary, unwalkable tile, outside the playable area.
- `sound_add kind=ambient` uses the settings the World Editor writes for region ambience (`DoodadsEAX`, volume 127, distances 0/10000/3000); one sound may serve many regions, as it does in the shipped maps.
- `map_snapshot restore` no longer marks every file dirty; `placed_edit` accepts a scale within 0.01 of a fixed-scale type; `data_get kind=ability` names the order string the game accepted for the three abilities checked in the game.

## What's new in 1.0

**Ground, shaped like ground.** `terrain_edit` gained the landscape brushes: `river` (a bed deepest in the middle, water in it, banks painted), `coast` (floods under a waterline, slopes the sea floor, lays a beach band), `ridge`, `erosion` (thermal, so hills stop looking like cones), `terrace`, `blend` (a speckled tile seam) and `stamp` (copy a patch, rotated or mirrored).

**Symmetry.** `mirror` on both `terrain_edit` and `placed_edit`: build one half or quadrant, then reflect or rotate it, facings turned and, with `owner_map`, the copies handed to another player.

**Heightmaps.** A picture over an area goes in (`{"op": "heightmap", ...}`, any Pillow format, any channel, set or add) and `terrain_render heightmap="height"|"cliff"|"water"` writes a 16-bit PNG back out over the same corner window.

**Does it play?** `map_flow` gives walking distances between starts, to mines and expansions, the narrowest choke on each route and the pockets nobody reaches on foot. `melee_check` measures the map the way the 272 melee maps shipped with the game are measured and reports every metric against their p10, median and p90 for the same player count. `balance_report` computes damage per second, effective life and cost efficiency from the object fields and flags a custom object far outside what the stock objects of the same price show.

**Systems and text.** `script_recipe` holds nine tested JASS systems as `triggers_edit` ops (damage detection, unit indexer, respawn, waves, scoreboard, hero tavern, quest, camera, cinematic), each compiled with pjass by the tests. `strings_get` / `strings_edit` read and write the string table, including a `replace` that renames one thing everywhere and an `import` for a translated table. `sound_add` imports audio, registers it in `war3map.w3s` and hands back the script that plays it.

**Cheaper calls.** `wc3_batch` runs up to 20 tools in one round trip. `wc3_help(topic)` holds the op catalogues the tool descriptions used to carry (32.6 KB of descriptions down to 27 KB, with sixteen reference pages a caller asks for when it needs them). `terrain_get format="runs"` packs rows into `[value, count]` pairs and `format="summary"` answers with ranges and counts: a whole map's three layers go from 48 KB to 36 KB or 1 KB.

**Tests in the game.** `ProbeStartAI` gives an empty slot a melee AI, so a run has an opponent, and `ProbeGold` pays for what the test builds.

There are deliberately **no map templates**: the tools are pieces to compose for the map someone actually asked for, and the skill's `references/building-a-map.md` is the order to compose them in.

## What's new in 0.9

- **Scenery that looks placed.** `placed_edit` gained generator ops that build a layout instead of a heap, with Poisson-disk spacing: `forest` (density from noise, thinning toward the edge and around clearings, kept to the right tiles), `line` (even spacing along a path, with offset, sides and facing), `town` (a row of buildings along every block side facing its street, props between them, streets returned for `terrain_edit` to pave), `cluster` (dense in the middle, objects shrinking to the rim) and `clear` (empty an area first).
- **`layout_check`** reports what a top-down picture cannot show: nearest-neighbour spacing with its spread (a grid stamp is near 0, hand-placed work 0.15-0.45), objects on water or on ground no unit can stand on, the tiles they ended up on, and how much of the walkable map the start locations still reach.
- **`game_test screenshots=N`** saves a series of pictures while the map runs, and the probe helper `ProbeCamera(x, y, distance, seconds)` walks the camera over the scenery, so the result can be looked at in the game.
- **`data_search` / `data_get kind=native`** answer from the installed build's `common.j`, `Blizzard.j` and `common.ai`: natives, functions, constants and handle types with their signatures.
- **`ui_get` / `ui_edit`** read and write custom UI: `.fdf` layouts (the game's own included), the `.toc` beside them and the loader script, with a check for unknown frame types, bad anchors, a `SetPoint` to a frame that does not exist and missing textures.
- **`objdata_diff`** shows what a batch changed against the map on disk or a snapshot, field by field.
- **`map_validate`** gained `ability_order` (two abilities of one unit sharing an order string) and `reachable` (start locations cut off from each other, or a preplaced unit its own player cannot walk to).
- **`script_validate lint=true`** gained a desync rule: game state changed, or a random number drawn, inside a `GetLocalPlayer()` block.
- **`ProbeExpect(name, condition)`** records pass/fail checks, so a test run answers with a verdict (`probe.checks`, `checks_failed`) instead of text.
- `terrain_render write_preview=true` writes `war3mapPreview.tga`, the picture the map list shows.

## What's new in 0.8

- Fewer, smaller calls: `data_get` and `objdata_get` take a **list of ids** and answer compactly (raw code -> value, empty fields left out, about a tenth of the size); `verbose=true` brings back the field metadata.
- `game_test wait=false` runs the test in the background and returns at once: `game_status` reports the run and its whole result when it ends, so the map can be edited while a long probe runs.
- `script_validate lint=true` reports the runtime traps pjass cannot see: leaked handles, event data read after a wait, a trigger with an action but no event, endless or operation-limit loops, a handle used after it was destroyed, and a local or parameter named after a JASS type (the cause of a pile of misleading pjass errors).
- Replacing a trigger keeps its position in its category, so the triggers after it still see its functions; `index` and `after` move one on purpose, and `map_validate` reports a call into a later trigger (`function_order`).
- `data_get kind=ability` returns an `orders` block with the ability data's order, the World Editor's presets and their targeting, and `disagree: true` for the ~15 abilities where only one of the two works; `map_validate` warns when a script issues one of those or an order string nothing knows (`order_string`).
- The variable-type error names the editor's own name for a handle type (`rect` for a region, `location` for a point) and what to use instead where the editor has no global (`itempool`, `code`, `boolexpr`).
- The skill is split into a short core plus `references/*.md` loaded on demand, so a session starts with about 6 KB instead of 34 KB of skill text.
- The tool log records the result size in bytes and the duration of failed calls too.

## What's new in 0.7

- Probes observe more: `ProbeCountEvent` / `ProbeEventCount` count player-unit events, `probe_functions` adds your own callback functions, and `probe.messages` includes text shown with `DisplayTextToPlayer`, `DisplayTimedTextToPlayer` and the force variants.
- `map_validate` warns about object data pitfalls: `command_card` (buttons sharing a position, including Rally and Cancel), `inherited_builds` (a copied worker that keeps its base's build list) and `locked_ability` (a required research nothing in the map offers).
- `terrain_get` snaps an area narrower than the corner spacing to the nearest corner line (`window.snapped`).
- `terrain_render` gives tree marks a light rim so they show on dark grass.

## What's new in 0.6

- `game_test` after `login_required`: once the user has logged in, the same call continues in the game left open instead of launching again. Each probe run gets its own copy, so an open game never blocks the next run.
- Terrain buildability: `data_search kind=tile` gives `buildable`, `walkable` and `flyable`; `terrain_edit` warns when it paints an unbuildable or unwalkable tile over an area; `terrain_get` pathing and `terrain_render pathing=true` show pathing derived from the current terrain before an editor save.
- `objdata_edit create` copies a custom object when `base` is one of the map's custom ids.
- `objdata_get` checks the model the map sets (`umdl`, `dfil`, `bfil`) instead of the base model.
- `data_get kind=tile` honours `fields`; file globs match without the storage layer prefix (`PathTextures/8x8*`).

## What's new in 0.5

- `game_test probe_script` can call the map's own trigger functions: the probe trigger now comes after all map triggers.
- `game_test` presses a key on a loading screen that waits for one (maps with loading-screen text), and ends a run stuck on the Battle.net login screen after about 30 seconds with `login_required`, leaving the game open for the user.
- `game_test` returns Preload strings unescaped, and a run without results hints that an open dialog pauses a single-player game.
- `objdata_get` sizes `levels` by the map's own `alev`/`glvl` and lists values beyond it as `unused_levels`.
- `data_search kind=icon|model|file` returns one result per file with `ref` (the object-data path, `.blp` icons and `.mdl` models) and its storage `layers`.

## What's new in 0.4

- Model checks cover classic graphics, which the World Editor uses: HD-only files such as `ZPsh` variation 3 no longer pass as present, and `data_search` lists the `variations_ok` of a partly usable type.
- `placed_edit` warns when a doodad or destructible scale is outside its type's minimum and maximum, which the World Editor clamps on save.
- `triggers_edit` `script_replace` changes one exact piece of a script trigger or the map header without resending the script.
- `map_save` compiles a regenerated or edited map script and refuses to save when it does not compile (`validation.script`).
- `game_test probe_script` runs caller test code in the throwaway probe copy, with `ProbeReport(text)` for reports of any length; result lines at the Preload length limit are listed under `truncated`.
- Stock unit `Solid texture substituted` log lines count as benign.
- `objdata_edit` refuses op keys it does not know (a misspelt `set` no longer drops the values silently).

## What's new in 0.3

- Bulk work stays out of the conversation: `ops_file` (and `script_file` for triggers), compact `columns`/`rows` adds, a `scatter` op with weights, exclusion zones and spacing, and `created` as ref ranges.
- Missing models are caught before the editor shows them: `data_search` reports `model_ok`, `data_get` lists missing model files, `placed_edit` warns and `map_validate` flags every placed object without a model.
- `map_save merge_external=true` (and `map_open merge_external=true`) keeps working-copy edits and takes what a World Editor save recomputed, instead of a lossy choice.
- Moving a start location with `placed_edit` updates the player start in `war3map.w3i`; `map_validate` warns when they disagree.
- `terrain_render` draws doodads and destructibles; `data_search tileset=` also scopes doodads and destructibles.
- `editor_log` returns the editor's viewport messages and missing files (and says the editor writes its log only on quit); `game_test` reports `missing_files`, captures the game window behind other windows, and the probe adds hero counts and `BJDebugMsg` output.

## What's new in 0.2

- Terrain brushes take a rectangle, a path stroke (roads) or no area at all (the whole map), not only circles; results report the 16-slot tile palette.
- `map_new` takes and reports `fill_tile`, and `data_search kind=tile` can be scoped to a tileset.
- Script triggers get the editor's `InitTrig_` wrapper automatically, and `triggers_edit validate=true` checks the script in the same call.
- `game_test probe=true` reports what a running map looks like without a reporting trigger of your own; screenshots capture the game window only.
- Clearer failures: `map_save` names the World Editor when it holds the map, working copies survive a server restart, and `map_validate` warns while pathing, shadows and the minimap are older than the terrain.

## Development

```powershell
uv sync
uv run pytest              # offline tests (the corpus tests use the local install and ladder maps)
uv run pytest -m editor    # drives the World Editor
uv run pytest -m game      # launches Warcraft III (log in to Battle.net when asked)
```

Design notes and phase plans are in `docs/superpowers`.

## License

MIT, see [LICENSE](LICENSE). Free to use, change and share, for personal projects and others.
Warcraft III and its game data belong to Blizzard Entertainment; this project reads a local install and ships none of it.
