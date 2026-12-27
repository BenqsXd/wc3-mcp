---
name: wc3-map-making
description: Use when the user wants to create, edit, inspect, validate or test a Warcraft III map, campaign, AI or model/texture asset, or drive the Warcraft III World Editor or game, through the wc3 MCP tools.
---

# Warcraft III map making with the wc3 tools

The `wc3` MCP server works on real map files (`.w3x`/`.w3m`, map folders, `.w3n` campaigns). Game data comes read-only from the local Warcraft III install.

If a parameter or op named here is missing from the tool definitions you see (for example `wait`, `lint` or `probe_functions`), the session still holds an older version of the tools: ask the user to reconnect the `wc3` server (in Claude Code `/mcp`; elsewhere the client's MCP reload) or start a new session instead of working around it.

## Workflow

1. **Open or create.** `map_open` copies the map into a private working copy; `map_new` creates a new melee-ready map (JASS or Lua) and opens it. Edits touch only the working copy, which lives on disk, so the tools resume it after a server restart. If a tool still answers `not_open`, call `map_open`: it starts again from the map file, so only saved work is there.
2. **Look things up.** `data_search` / `data_get` find unit, ability, item, buff, upgrade, doodad, destructible, tile, sound and trigger-function ids, and `kind=native` gives the signature of any JASS native or Blizzard.j function of this build. **Never guess ids or signatures.** `tileset="L"` (or `"Lordaeron Summer"`) lists only one tileset's tiles, cliffs, doodads and destructibles; a plain `query="A"` is a text search, not a tileset filter.
3. **Edit with the typed tools.**
   - Map info and imports: `info_get`, `info_edit`, `imports_edit`. Text: `strings_get`, `strings_edit`.
   - Object data: `objdata_list`, `objdata_get`, `objdata_edit`, `objdata_diff`, `balance_report`. Gameplay constants (hero level cap, experience curve, attribute bonuses): `constants_get`, `constants_edit`.
   - Triggers: `triggers_tree`, `trigger_get`, `triggers_edit`, and `script_recipe` for the systems every map repeats.
   - World: `terrain_get`, `terrain_edit` (shape, water, the landscape brushes and `mirror`), `terrain_render`, `elements_list`/`elements_edit` (regions, cameras, sounds), `placed_list`/`placed_edit` (objects, the scenery generators and `mirror`).
   - Scenery and layout: the `placed_edit` ops `forest`, `line`, `town`, `cluster`, `clear`, then `layout_check`, `map_flow` and `melee_check`.
   - Custom UI: `ui_get`, `ui_edit` (.fdf layouts, their .toc and the loader script). Audio: `sound_add`.
   - Campaigns: `campaign_new`, `campaign_get`, `campaign_edit`. AI: `ai_get`, `ai_edit`, `ai_export`. Assets: `asset_info`, `asset_convert`, `asset_edit`, `asset_preview`.
   - `map_file_read` / `map_file_write` are raw escape hatches; prefer the typed tools.
   - Several calls at once: `wc3_batch`. The full op shapes of any tool: `wc3_help("<tool>")`.
4. **Check.** `script_build` regenerates `war3map.j`/`war3map.lua`; `script_validate lint=true` runs pjass/JassHelper or the Lua checker plus the runtime traps; `map_validate` checks cross-file consistency; `layout_check`, `map_flow` and `melee_check` say whether the map reads and plays. `triggers_edit validate=true` does the build and check in one call.
5. **Save.** `map_save` rebuilds the script and minimap image when needed, validates, writes a timestamped backup of the previous file (named in `backup`) and replaces the map atomically. `map_snapshot` makes a restore point before risky changes; `map_close` ends the session.
6. **Test in the game.** `game_test` (see `references/testing.md`).
7. **Release.** `map_protect` writes `<name>_protected.w3x` next to the original. That copy plays in the game, but the World Editor refuses to open it: it has no editor sources and an obfuscated script. Keep the original for further work. `map_unprotect` restores only maps protected on this machine, from the vault. Test the protected copy with `game_test` before you publish it.

## Classic installs (1.26 / 1.27)

With `WC3MCP_INSTALL` pointing at a `war3.exe` + `.mpq` folder (no `_retail_`), the tools read and rebuild classic maps (MPQ, w3i v25, WTG7/WCT, legacy doo, YDWE TriggerData, `pjass-classic.exe`) and `game_test` starts `war3.exe -loadfile <map> -window`.

- `-loadfile` takes a path of at most 53 characters: a longer path is ignored and the game sits at its main menu with the "cannot initialise sound device" dialog. `game_test` copies such a map to `w3.*` beside `war3.exe` itself; do not wait for the dialog to be clicked.
- Classic has 16 player slots: `Player(16..23)` crashes 1.27. Probe or map code that loops players must stop at 15.
- The probe report is written under `<install>\wc3mcp\probe.txt`, not `CustomMapData`; `game_test` reads it there.
- `map_new` is not classic-ready (its script skeleton uses Reforged-only calls that classic pjass rejects).

## Reference files

Each is a list of facts established in real maps, the editor and the game. Together they are about 33,000 tokens: **do not read a file whole.** Grep it for the tool, native or raw code you are working with, or Read the one section you need (`## ` headings, listed under the table).

| File | What is in it |
|---|---|
| `references/building-a-map.md` | **how to build a map to order**: the order of the passes, what to check between them, and why there are no templates |
| `references/terrain.md` | map size and playable area, `terrain_edit` ops and brushes, buildability, derived pathing, placed objects, ids whose model does not load, **the scenery generators** (`forest`, `line`, `town`, `cluster`, `clear`) and reading `layout_check` |
| `references/objects.md` | `info_edit` shapes, `objdata_edit` fields per kind, what a copy inherits, shops and stock, **gameplay constants**, **custom heroes**, items, Channel, **order strings**, `objdata_diff`, `balance_report`, the string table |
| `references/triggers.md` | trigger ops and position, function order, GUI variable types, JASS pitfalls, the `lint` rules, the native lookup, `script_recipe`, custom UI (.fdf), audio |
| `references/game-behaviour.md` | heroes and experience, vision, combat, items, deaths, players and UI, workers and building |
| `references/testing.md` | `game_test`, probes, background runs, logins, the World Editor round trip |

Sections:

- `references/building-a-map.md`: 1. Read the request as a map; 2. Terrain first, in layers; Carving a path network; 3. Scenery that reads as placed; 4. Objects, then the systems; 5. Check before launching the game; 6. Then the game; What to do when the user asks for "a map like X"
- `references/game-behaviour.md`: Heroes and abilities; Vision, groups and invisibility; Combat; Items; Timers, stats and measurement; Shops and camps; Deaths; Players, dialogs and UI; Workers, training and building; Common practice (not verified by the tools)
- `references/objects.md`: Map info; objdata_edit; Copies keep what their base has; Units, buildings and shops; Gameplay constants; Custom heroes; Items and abilities; Order strings; Reviewing a batch; What an object is worth; The string table
- `references/terrain.md`: Coordinates and size; terrain_edit; Water and heights; Buildability; Derived files; terrain_render; Placed objects; Footprints and walls; Mirroring; Missing models; Scenery that looks placed
- `references/testing.md`: game_test; Logins; Probe code and scenery runs; World Editor; After a game patch
- `references/triggers.md`: Trigger ops; Function order; GUI variables; JASS pitfalls; The script API of the installed build; Custom user interface; Systems that are the same in every map; Audio

## Keeping calls cheap

Every answer stays in the conversation and is paid again on each later turn, so keep bulk on disk and ask for the part you need.

- `game_test` and `game_status` answer short by default: state, result files (a long one as its path and first 20 lines: Grep or Read the file), failed checks, the last report lines, and screenshots as `{dir, prefix, count, times}`. `brief=false` only when logs or the message log matter. Poll a long run with `game_status(wait=300)`.
- Let the run judge itself: `ProbeExpect(name, condition)` per check, so the answer is `checks_passed` and the names of the failed ones instead of text to read.
- Pictures: take the few that matter (`ProbeScreenshot("name")`, `screenshots_from`), shrink them at capture (`screenshot_crop`, `screenshot_scale=0.5`), find the right frame of a series on one `image_sheet`, and read a part with `image_crop`. `image_diff(a, b)` answers "did the look change" in text. Never read a whole series one by one.
- When the look of an effect is a matter of taste, show two or three candidates side by side in one run and let the user choose once.
- Large script triggers: `trigger_get outline=true` lists functions with line ranges, `trigger_get function="Name"` returns one function, and `triggers_edit` `{"op": "script_replace", "name": trigger, "function": "Name", "new": text}` replaces it by name.
- `objdata_get modified_only=true` returns only the fields the map changes. `wc3_batch summary=true` shortens every step that worked to its verdict.
- Answer offline what needs no game: `asset_info` (blend modes, sequences, timing), `script_validate lint=true`, `map_validate`, `map_flow`. A launch costs a minute and about 10,000 tokens.
- `wc3_usage` at the end of a session shows which tools' answers cost the most.

- `data_get` / `objdata_get` take a **list of ids** in one call and answer compactly (raw code -> value, empty fields left out); `fields` narrows further, `verbose=true` brings back names, categories and types when you need them.
- Write generated batches to a local JSON file and pass `ops_file` instead of `ops` (`placed_edit`, `terrain_edit`, `objdata_edit`, `triggers_edit`, `elements_edit`, `info_edit`, `strings_edit`); a long trigger script can come from `script_file`.
- `placed_edit` compact rows: `{"op": "add", "kind": "destructible", "columns": ["type", "x", "y", "variation", "angle"], "rows": [["LTlt", -1833, -3653, 2, 113], ...]}`. Fields outside `columns` apply to every row.
- `placed_edit` `scatter` places random objects in one op: `{"op": "scatter", "kind": "destructible", "types": {"LTlt": 3, "ATtr": 1}, "count": 200, "rect": [l, b, r, t], "exclude": [{"x": 0, "y": 0, "radius": 1500}], "min_distance": 96, "seed": 7}`. It stays on land by default, picks only variations whose model is installed, and beats computing coordinates yourself.
- One `game_test` run can hold many checks; every launch costs a minute or more and can ask for a login.
- `wc3_batch` runs up to 20 calls in one round trip: the edit, the rebuild and the check that always go together.
- `terrain_get format="summary"` answers with ranges and counts instead of every corner; `format="runs"` packs the rows.

## Call shapes that differ from the obvious guess

- `objdata_edit` and `objdata_get` take a top-level `kind`; `objdata_get` takes `id` (a list is fine), not `ids`.
- `info_edit` ops are `{"op": "set", "path": "flags.melee_map", "value": false}`, not a flat object of fields.
- `editor_map action="open"` takes `map_path`, not `path`.
- The terrain brushes are split over two help pages: `wc3_help("terrain_edit")` (raise ... paint, cliff, water) and
  `wc3_help("terrain_landscape")` (river, coast, ridge, erosion, terrace, blend, stamp, heightmap, mirror).

## Rules

- **Never type, read or store credentials**, and never click through a login screen or the Battle.net app for the user. `game_test` (login="auto") has the Battle.net desktop app start the game, which hands it the app's own session, so a login screen should not appear at all; it does when the app itself is logged out - then ask the user to log in to the app once, with "Keep me logged in". `login_required: true` leaves the game open, and the same call again continues in it (`continued_game: true`). A run restarts the Battle.net app to store its launch options and again to put them back when the run ends; say so when the user is using the app.
- The game loads a map only while its window is in front, so leave the game window alone while a run is loading.
- Take turns with the user in the World Editor and **never discard unsaved work** there; `map_save` refuses while the editor holds the map.
- Keep a backup (`map_save` makes one) before replacing a user's map, and say which file changed.
- If `game_test` returns no results and `exited_early`, the map failed to load: take a screenshot (`screenshot=true`) and tell the user.
- Before a launch, run `script_validate lint=true` and `map_validate`: a rule that fires there is a game run saved. To prove a wall, moat or cliff ring closed (or find its hole), use `map_flow` with `origins` and `targets` before reaching for a game run. Pathing read before the first World Editor save is derived; re-check the ways that matter after `editor_map open` + `save`.
- **Build the map the user asked for, not a template.** These tools have generators and recipes to compose, and no canned maps; `references/building-a-map.md` is the order to compose them in.
