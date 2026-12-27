"""game_test(probe=true): a throwaway copy of the map with one trigger that reports what the running game sees, so a
caller can check that a map loads and runs without adding a reporting trigger to the map itself."""
import re
import shutil
from pathlib import Path

from ..errors import ToolError
from ..project.workspace import MapProject
from ..script import validate
from . import script as script_ops
from . import terrain as terrain_ops
from .triggers import _read, triggers_edit

NAME = "wc3mcpProbe"
REPORT = "wc3mcp\\probe.txt"
PARTIAL = "wc3mcp\\partial.txt"   # the lines reported so far, rewritten every 30 s (JASS maps)
STARTED = "wc3mcp\\started.txt"   # written the moment the map runs: game_test starts its screenshot series there
SHOT = "wc3mcp\\shot.txt"   # written by ProbeScreenshot(name): game_test takes a picture when it changes
DIALOG = "wc3mcp\\dialog.txt"   # written the moment the map shows a dialog (a single-player game then pauses)
MAX_MESSAGES = 50
# JASS maps: the probe copy routes BJDebugMsg and the text display functions through these, which keep the text for
# the report
JASS_GLOBALS = """    string array wc3mcpProbe_messages
    string array wc3mcpProbe_to
    integer wc3mcpProbe_count = 0
    hashtable wc3mcpProbe_table = null
    string array wc3mcpProbe_lines
    integer wc3mcpProbe_lineCount = 0
    integer wc3mcpProbe_handles0 = 0
    timer wc3mcpProbe_clock = null
    boolean wc3mcpProbe_noDialogs = false
    integer wc3mcpProbe_clicks = 0
    integer wc3mcpProbe_dialogs = 0
    real wc3mcpProbe_dialogFirst = 0.0
    boolean wc3mcpProbe_userRan = false
    boolean wc3mcpProbe_written = false
    integer wc3mcpProbe_shots = 0
"""
JASS_MESSAGES = """
function wc3mcpProbe_Line takes string s returns nothing
    if wc3mcpProbe_lineCount < 8000 then
        set wc3mcpProbe_lines[wc3mcpProbe_lineCount] = s
        set wc3mcpProbe_lineCount = wc3mcpProbe_lineCount + 1
    endif
endfunction

function ProbeHandleCount takes nothing returns integer
    local location l = Location(0, 0)
    local integer id = GetHandleId(l)
    call RemoveLocation(l)
    set l = null
    return id
endfunction

function wc3mcpProbe_Keep takes string s, string to returns nothing
    if wc3mcpProbe_count < {limit} then
        set wc3mcpProbe_messages[wc3mcpProbe_count] = SubString(s, 0, 200)
        set wc3mcpProbe_to[wc3mcpProbe_count] = to
        set wc3mcpProbe_count = wc3mcpProbe_count + 1
    endif
endfunction

function wc3mcpProbe_ForceIds takes force f returns string
    local integer i = 0
    local string ids = ""
    loop
        exitwhen i > {players}
        if IsPlayerInForce(Player(i), f) then
            if ids != "" then
                set ids = ids + ","
            endif
            set ids = ids + I2S(i)
        endif
        set i = i + 1
    endloop
    return ids
endfunction

// what a person does in the game during a run: chat lines and mouse clicks of the human players, so a failed check
// can be traced to someone playing along
function wc3mcpProbe_UserChat takes nothing returns nothing
    call wc3mcpProbe_Line("userchat=" + I2S(GetPlayerId(GetTriggerPlayer())) + ":" + SubString(GetEventPlayerChatString(), 0, 150))
endfunction

function wc3mcpProbe_UserClick takes nothing returns nothing
    set wc3mcpProbe_clicks = wc3mcpProbe_clicks + 1
endfunction

function wc3mcpProbe_WatchUsers takes nothing returns nothing
    local trigger chat = CreateTrigger()
    local trigger click = CreateTrigger()
    local integer i = 0
    loop
        exitwhen i > {players}
        if GetPlayerController(Player(i)) == MAP_CONTROL_USER and GetPlayerSlotState(Player(i)) == PLAYER_SLOT_STATE_PLAYING then
            call TriggerRegisterPlayerChatEvent(chat, Player(i), "", false)
            call TriggerRegisterPlayerEvent(click, Player(i), EVENT_PLAYER_MOUSE_DOWN)
        endif
        set i = i + 1
    endloop
    call TriggerAddAction(chat, function wc3mcpProbe_UserChat)
    call TriggerAddAction(click, function wc3mcpProbe_UserClick)
    set chat = null
    set click = null
endfunction

function wc3mcpProbe_Msg takes string s returns nothing
    call wc3mcpProbe_Keep(s, "all")
    call BJDebugMsg(s)
endfunction

function wc3mcpProbe_DisplayTextToPlayer takes player p, real x, real y, string s returns nothing
    call wc3mcpProbe_Keep(s, I2S(GetPlayerId(p)))
    call DisplayTextToPlayer(p, x, y, s)
endfunction

function wc3mcpProbe_DisplayTimedTextToPlayer takes player p, real x, real y, real d, string s returns nothing
    call wc3mcpProbe_Keep(s, I2S(GetPlayerId(p)))
    call DisplayTimedTextToPlayer(p, x, y, d, s)
endfunction

function wc3mcpProbe_DisplayTextToForce takes force f, string s returns nothing
    call wc3mcpProbe_Keep(s, wc3mcpProbe_ForceIds(f))
    call DisplayTextToForce(f, s)
endfunction

function wc3mcpProbe_DisplayTimedTextToForce takes force f, real d, string s returns nothing
    call wc3mcpProbe_Keep(s, wc3mcpProbe_ForceIds(f))
    call DisplayTimedTextToForce(f, d, s)
endfunction

// a shown dialog pauses a single-player game, so it is written to its own file before the native runs (the report
// is buffered in arrays and written in one go, so this file never cuts into it)
function wc3mcpProbe_DialogShown takes nothing returns nothing
    local real t = 0.0
    if wc3mcpProbe_clock != null then
        set t = TimerGetElapsed(wc3mcpProbe_clock)
    endif
    if wc3mcpProbe_dialogs == 0 then
        set wc3mcpProbe_dialogFirst = t
    endif
    set wc3mcpProbe_dialogs = wc3mcpProbe_dialogs + 1
    call PreloadGenClear()
    call PreloadGenStart()
    call Preload("dialog=" + R2S(wc3mcpProbe_dialogFirst))
    call Preload("count=" + I2S(wc3mcpProbe_dialogs))
    call PreloadGenEnd("{dialog}")
endfunction

function wc3mcpProbe_DialogDisplay takes player p, dialog d, boolean flag returns nothing
    if flag and wc3mcpProbe_noDialogs then
        call wc3mcpProbe_Line("dialog=suppressed")
        return
    endif
    if flag then
        call wc3mcpProbe_DialogShown()
    endif
    call DialogDisplay(p, d, flag)
endfunction

function wc3mcpProbe_DialogDisplayBJ takes boolean flag, dialog d, player p returns nothing
    call wc3mcpProbe_DialogDisplay(p, d, flag)
endfunction
"""
# map calls routed through the functions above (the Blizzard.j functions that call each other are left alone)
ROUTED = {"BJDebugMsg": "wc3mcpProbe_Msg", **{name: "wc3mcpProbe_" + name for name in (
    "DisplayTextToPlayer", "DisplayTimedTextToPlayer", "DisplayTextToForce", "DisplayTimedTextToForce",
    "DialogDisplay", "DialogDisplayBJ")}}
JASS = """function Trig_{name}_Hero takes nothing returns boolean
    return IsUnitType(GetFilterUnit(), UNIT_TYPE_HERO)
endfunction

function Trig_{name}_Actions takes nothing returns nothing
    local integer i = 0
    local group g = null
    if wc3mcpProbe_written then
        return
    endif
    set g = CreateGroup()
    call wc3mcpProbe_Line("probe=ok")
    call wc3mcpProbe_Line("seconds={seconds}")
    loop
        exitwhen i > 11
        if GetPlayerSlotState(Player(i)) == PLAYER_SLOT_STATE_PLAYING then
            call GroupEnumUnitsOfPlayer(g, Player(i), null)
            call wc3mcpProbe_Line("player" + I2S(i) + ".units=" + I2S(CountUnitsInGroup(g)))
            call GroupClear(g)
            call GroupEnumUnitsOfPlayer(g, Player(i), Condition(function Trig_{name}_Hero))
            call wc3mcpProbe_Line("player" + I2S(i) + ".heroes=" + I2S(CountUnitsInGroup(g)))
            call GroupClear(g)
            call wc3mcpProbe_Line("player" + I2S(i) + ".gold=" + I2S(GetPlayerState(Player(i), PLAYER_STATE_RESOURCE_GOLD)))
            call wc3mcpProbe_Line("player" + I2S(i) + ".lumber=" + I2S(GetPlayerState(Player(i), PLAYER_STATE_RESOURCE_LUMBER)))
        endif
        set i = i + 1
    endloop
    // game time since the start marker: dialogs pause it, so it can lag the real time the map has run
    call wc3mcpProbe_Line("script.started=" + R2S(TimerGetElapsed(wc3mcpProbe_clock)))
{call_user}    // ProbeFinish() wrote the report while probe_script slept
    if wc3mcpProbe_written then
        call DestroyGroup(g)
        set g = null
        return
    endif
    set wc3mcpProbe_written = true
    // the report file is opened only now, so a PreloadGenClear() in probe code cannot wipe what was reported
    call PreloadGenClear()
    call PreloadGenStart()
    call Preload("handles.start=" + I2S(wc3mcpProbe_handles0))
    call Preload("handles.end=" + I2S(ProbeHandleCount()))
    call Preload("handles.seconds=" + I2S(R2I(TimerGetElapsed(wc3mcpProbe_clock))))
    call Preload("user.clicks=" + I2S(wc3mcpProbe_clicks))
    set i = 0
    loop
        exitwhen i >= wc3mcpProbe_lineCount
        call Preload(wc3mcpProbe_lines[i])
        set i = i + 1
    endloop
    set i = 0
    loop
        exitwhen i >= wc3mcpProbe_count
        call Preload("message" + I2S(i) + "=" + wc3mcpProbe_messages[i])
        call Preload("messageto" + I2S(i) + "=" + wc3mcpProbe_to[i])
        set i = i + 1
    endloop
    call PreloadGenEnd("{report}")
    call DestroyGroup(g)
    set g = null
endfunction

// every 30 s the lines reported so far go to a partial file, which game_status shows while a long run goes
function Trig_{name}_Partial takes nothing returns nothing
    local integer i = 0
    call PreloadGenClear()
    call PreloadGenStart()
    call Preload("partial.seconds=" + I2S(R2I(TimerGetElapsed(wc3mcpProbe_clock))))
    call Preload("user.clicks=" + I2S(wc3mcpProbe_clicks))
    loop
        exitwhen i >= wc3mcpProbe_lineCount
        call Preload(wc3mcpProbe_lines[i])
        set i = i + 1
    endloop
    set i = 0
    loop
        exitwhen i >= wc3mcpProbe_count
        call Preload("message" + I2S(i) + "=" + wc3mcpProbe_messages[i])
        call Preload("messageto" + I2S(i) + "=" + wc3mcpProbe_to[i])
        set i = i + 1
    endloop
    call PreloadGenEnd("{partial}")
endfunction

function Trig_{name}_Started takes nothing returns nothing
    set wc3mcpProbe_clock = CreateTimer()
    call TimerStart(wc3mcpProbe_clock, 1000000.0, false, null)
    set wc3mcpProbe_handles0 = ProbeHandleCount()
    call wc3mcpProbe_WatchUsers()
    call PreloadGenClear()
    call PreloadGenStart()
    call Preload("started")
    call PreloadGenEnd("{started}")
    call DestroyTimer(GetExpiredTimer())
    call TimerStart(CreateTimer(), 30.0, true, function Trig_{name}_Partial)
endfunction

function InitTrig_{name} takes nothing returns nothing
{call_init}    call TimerStart(CreateTimer(), 0.0, false, function Trig_{name}_Started)
    set gg_trg_{name} = CreateTrigger(  )
    call TriggerRegisterTimerEvent(gg_trg_{name}, {seconds}, false)
    call TriggerAddAction(gg_trg_{name}, function Trig_{name}_Actions)
endfunction
"""
LUA = """wc3mcpProbe_messages = {{}}
wc3mcpProbe_lines = {{}}
wc3mcpProbe_noDialogs = false
wc3mcpProbe_handles0 = 0
wc3mcpProbe_clock = nil
wc3mcpProbe_dialogs = 0
wc3mcpProbe_dialogFirst = 0
wc3mcpProbe_userRan = false
wc3mcpProbe_written = false

function wc3mcpProbe_Line(s)
    if #wc3mcpProbe_lines < 8000 then table.insert(wc3mcpProbe_lines, s) end
end

function ProbeHandleCount()
    local l = Location(0, 0)
    local id = GetHandleId(l)
    RemoveLocation(l)
    return id
end

function Trig_{name}_Actions()
    if wc3mcpProbe_written then return end
    wc3mcpProbe_Line("probe=ok")
    wc3mcpProbe_Line("seconds={seconds}")
    for i = 0, 11 do
        if GetPlayerSlotState(Player(i)) == PLAYER_SLOT_STATE_PLAYING then
            local g = CreateGroup()
            GroupEnumUnitsOfPlayer(g, Player(i), nil)
            wc3mcpProbe_Line("player" .. i .. ".units=" .. CountUnitsInGroup(g))
            GroupClear(g)
            GroupEnumUnitsOfPlayer(g, Player(i), Filter(function() return IsUnitType(GetFilterUnit(), UNIT_TYPE_HERO) end))
            wc3mcpProbe_Line("player" .. i .. ".heroes=" .. CountUnitsInGroup(g))
            wc3mcpProbe_Line("player" .. i .. ".gold=" .. GetPlayerState(Player(i), PLAYER_STATE_RESOURCE_GOLD))
            wc3mcpProbe_Line("player" .. i .. ".lumber=" .. GetPlayerState(Player(i), PLAYER_STATE_RESOURCE_LUMBER))
            DestroyGroup(g)
        end
    end
    wc3mcpProbe_Line("script.started=" .. string.format("%.3f", wc3mcpProbe_clock and TimerGetElapsed(wc3mcpProbe_clock) or 0))
{call_user}    if wc3mcpProbe_written then return end   -- ProbeFinish() wrote the report while probe_script slept
    wc3mcpProbe_written = true
    -- the report file is opened only now, so a PreloadGenClear() in probe code cannot wipe what was reported
    PreloadGenClear()
    PreloadGenStart()
    Preload("handles.start=" .. wc3mcpProbe_handles0)
    Preload("handles.end=" .. ProbeHandleCount())
    Preload("handles.seconds=" .. math.floor(TimerGetElapsed(wc3mcpProbe_clock)))
    for _, text in ipairs(wc3mcpProbe_lines) do
        Preload(text)
    end
    for i, text in ipairs(wc3mcpProbe_messages) do
        Preload("message" .. (i - 1) .. "=" .. text)
    end
    PreloadGenEnd("{report}")
end

function InitTrig_{name}()
    -- a dialog pauses a single-player game until it is clicked; ProbeSkipDialogs() in probe_init keeps it shut
    local display = DialogDisplay
    DialogDisplay = function(p, d, flag)
        if flag and wc3mcpProbe_noDialogs then
            wc3mcpProbe_Line("dialog=suppressed")
            return
        end
        if flag then
            local t = wc3mcpProbe_clock and TimerGetElapsed(wc3mcpProbe_clock) or 0
            if wc3mcpProbe_dialogs == 0 then wc3mcpProbe_dialogFirst = t end
            wc3mcpProbe_dialogs = wc3mcpProbe_dialogs + 1
            PreloadGenClear()
            PreloadGenStart()
            Preload("dialog=" .. string.format("%.3f", wc3mcpProbe_dialogFirst))
            Preload("count=" .. wc3mcpProbe_dialogs)
            PreloadGenEnd("{dialog}")
        end
        return display(p, d, flag)
    end
{call_init}    -- the force variants call these two, so wrapping them as well would keep every force message twice
    for _, name in ipairs({{"BJDebugMsg", "DisplayTextToPlayer", "DisplayTimedTextToPlayer"}}) do
        local shown = _G[name]
        _G[name] = function(...)
            local args = table.pack(...)
            if #wc3mcpProbe_messages < {limit} then
                table.insert(wc3mcpProbe_messages, string.sub(tostring(args[args.n]), 1, 200))
            end
            return shown(...)
        end
    end
    TimerStart(CreateTimer(), 0.0, false, function()
        wc3mcpProbe_clock = CreateTimer()
        TimerStart(wc3mcpProbe_clock, 1000000.0, false, nil)
        wc3mcpProbe_handles0 = ProbeHandleCount()
        PreloadGenClear()
        PreloadGenStart()
        Preload("started")
        PreloadGenEnd("{started}")
        DestroyTimer(GetExpiredTimer())
    end)
    gg_trg_{name} = CreateTrigger()
    TriggerRegisterTimerEvent(gg_trg_{name}, {seconds}, false)
    TriggerAddAction(gg_trg_{name}, Trig_{name}_Actions)
end
"""


# probe_script: the caller's code runs as Trig_wc3mcpProbe_User while the report file is open; ProbeReport(text)
# writes text in pieces short enough for Preload (report= then report+= lines, joined again by parse);
# ProbeExpect(name, condition) records a pass/fail check, so a run answers with a verdict instead of text;
# ProbeCamera(x, y, distance, seconds) looks at a place and waits there, for game_test's screenshots;
# ProbeStartAI(player, "human.ai") gives an empty slot a melee AI so a run has an opponent, and
# ProbeGold(player, gold, lumber) pays for what the test wants built;
# ProbeFinish() writes the report at once (a long game that ends by itself), ProbeBool(b) is "true"/"false";
# ProbeMark(name) notes the game time of a moment, ProbeScreenshot(name) also has game_test take a picture then,
# ProbeLearn(hero, abil) is SelectHeroSkill that reports why nothing was learned;
# ProbeCountEvent(playerunitevent, name) counts that event from then on, ProbeEventCount(name) reads the count;
# probe_functions (the caller's own functions) come right before Trig_wc3mcpProbe_User
JASS_USER = """function wc3mcpProbe_Counted takes nothing returns nothing
    local integer key = LoadInteger(wc3mcpProbe_table, 1, GetHandleId(GetTriggeringTrigger()))
    call SaveInteger(wc3mcpProbe_table, 0, key, LoadInteger(wc3mcpProbe_table, 0, key) + 1)
endfunction

function ProbeCountEvent takes playerunitevent e, string name returns nothing
    local trigger t = CreateTrigger()
    if wc3mcpProbe_table == null then
        set wc3mcpProbe_table = InitHashtable()
    endif
    call TriggerRegisterAnyUnitEventBJ(t, e)
    call SaveInteger(wc3mcpProbe_table, 1, GetHandleId(t), StringHash(name))
    call TriggerAddAction(t, function wc3mcpProbe_Counted)
    set t = null
endfunction

function ProbeEventCount takes string name returns integer
    if wc3mcpProbe_table == null then
        return 0
    endif
    return LoadInteger(wc3mcpProbe_table, 0, StringHash(name))
endfunction

function ProbeReport takes string s returns nothing
    local integer i = 200
    call wc3mcpProbe_Line("report=" + SubString(s, 0, 200))
    loop
        exitwhen i >= StringLength(s)
        call wc3mcpProbe_Line("report+=" + SubString(s, i, i + 200))
        set i = i + 200
    endloop
endfunction

function ProbeStartAI takes integer slot, string script returns nothing
    call SetPlayerController(Player(slot), MAP_CONTROL_COMPUTER)
    call StartMeleeAI(Player(slot), script)
    call wc3mcpProbe_Line("ai=" + I2S(slot) + ":" + script)
endfunction

function ProbeGold takes integer slot, integer gold, integer lumber returns nothing
    call SetPlayerState(Player(slot), PLAYER_STATE_RESOURCE_GOLD, gold)
    call SetPlayerState(Player(slot), PLAYER_STATE_RESOURCE_LUMBER, lumber)
endfunction

function ProbeCamera takes real x, real y, real distance, real seconds returns nothing
    call SetCameraPosition(x, y)
    if distance > 0 then
        call SetCameraField(CAMERA_FIELD_TARGET_DISTANCE, distance, 0)
    endif
    call wc3mcpProbe_Line("camera=" + I2S(R2I(x)) + "," + I2S(R2I(y)))
    call TriggerSleepAction(seconds)
endfunction

function ProbeSkipDialogs takes nothing returns nothing
    set wc3mcpProbe_noDialogs = true
endfunction

function ProbeBool takes boolean b returns string
    if b then
        return "true"
    endif
    return "false"
endfunction

// the game time of a named moment, in the result under marks (with the nearest picture of a screenshot series)
function ProbeMark takes string name returns nothing
    call wc3mcpProbe_Line("mark=" + R2S(TimerGetElapsed(wc3mcpProbe_clock)) + ":" + name)
endfunction

// asks game_test for a picture now (it watches this file), and marks the moment
function ProbeScreenshot takes string name returns nothing
    set wc3mcpProbe_shots = wc3mcpProbe_shots + 1
    call ProbeMark(name)
    call PreloadGenClear()
    call PreloadGenStart()
    call Preload("count=" + I2S(wc3mcpProbe_shots))
    call Preload("name=" + name)
    call PreloadGenEnd("{shot}")
endfunction

// SelectHeroSkill that says why nothing was learned (it fails without a word)
function ProbeLearn takes unit hero, integer abil returns boolean
    local integer before = GetUnitAbilityLevel(hero, abil)
    if GetHeroSkillPoints(hero) <= 0 then
        call ProbeReport("ProbeLearn " + GetUnitName(hero) + ": no skill point (a hero has one a level: SetHeroLevel first)")
        return false
    endif
    call SelectHeroSkill(hero, abil)
    if GetUnitAbilityLevel(hero, abil) > before then
        return true
    endif
    call ProbeReport("ProbeLearn " + GetUnitName(hero) + ": not learned - the ability is not in the hero's list, is at its top rank, or its next rank needs a higher hero level")
    return false
endfunction

// writes the report now instead of at probe_seconds (probe_script is skipped when it has not started yet)
function ProbeFinish takes nothing returns nothing
    set wc3mcpProbe_userRan = true
    call TriggerExecute(gg_trg_{name})
endfunction

function ProbeExpect takes string name, boolean ok returns nothing
    if ok then
        call wc3mcpProbe_Line("check=pass:" + name)
    else
        call wc3mcpProbe_Line("check=fail:" + name)
    endif
endfunction

{functions}{init}function Trig_{name}_User takes nothing returns nothing
{body}endfunction

"""
LUA_USER = """wc3mcpProbe_counts = {}

function ProbeCountEvent(e, name)
    local t = CreateTrigger()
    TriggerRegisterAnyUnitEventBJ(t, e)
    TriggerAddAction(t, function() wc3mcpProbe_counts[name] = (wc3mcpProbe_counts[name] or 0) + 1 end)
end

function ProbeEventCount(name)
    return wc3mcpProbe_counts[name] or 0
end

function ProbeReport(s)
    s = tostring(s)
    wc3mcpProbe_Line("report=" .. string.sub(s, 1, 200))
    for i = 201, #s, 200 do
        wc3mcpProbe_Line("report+=" .. string.sub(s, i, i + 199))
    end
end

function ProbeStartAI(slot, script)
    SetPlayerController(Player(slot), MAP_CONTROL_COMPUTER)
    StartMeleeAI(Player(slot), script)
    wc3mcpProbe_Line("ai=" .. slot .. ":" .. script)
end

function ProbeGold(slot, gold, lumber)
    SetPlayerState(Player(slot), PLAYER_STATE_RESOURCE_GOLD, gold)
    SetPlayerState(Player(slot), PLAYER_STATE_RESOURCE_LUMBER, lumber or 0)
end

function ProbeCamera(x, y, distance, seconds)
    SetCameraPosition(x, y)
    if distance and distance > 0 then
        SetCameraField(CAMERA_FIELD_TARGET_DISTANCE, distance, 0)
    end
    wc3mcpProbe_Line("camera=" .. math.floor(x) .. "," .. math.floor(y))
    TriggerSleepAction(seconds or 3)
end

function ProbeSkipDialogs()
    wc3mcpProbe_noDialogs = true
end

function ProbeBool(b)
    return tostring(b and true or false)
end

wc3mcpProbe_shots = 0

function ProbeMark(name)
    wc3mcpProbe_Line("mark=" .. string.format("%.3f", wc3mcpProbe_clock and TimerGetElapsed(wc3mcpProbe_clock) or 0) .. ":" .. tostring(name))
end

function ProbeScreenshot(name)
    wc3mcpProbe_shots = wc3mcpProbe_shots + 1
    ProbeMark(name)
    PreloadGenClear()
    PreloadGenStart()
    Preload("count=" .. wc3mcpProbe_shots)
    Preload("name=" .. tostring(name))
    PreloadGenEnd("{shot}")
end

function ProbeLearn(hero, abil)
    local before = GetUnitAbilityLevel(hero, abil)
    if GetHeroSkillPoints(hero) <= 0 then
        ProbeReport("ProbeLearn " .. GetUnitName(hero) .. ": no skill point (a hero has one a level: SetHeroLevel first)")
        return false
    end
    SelectHeroSkill(hero, abil)
    if GetUnitAbilityLevel(hero, abil) > before then return true end
    ProbeReport("ProbeLearn " .. GetUnitName(hero) .. ": not learned - the ability is not in the hero's list, is at its top rank, or its next rank needs a higher hero level")
    return false
end

function ProbeFinish()
    wc3mcpProbe_userRan = true
    Trig_{name}_Actions()
end

function ProbeExpect(name, ok)
    wc3mcpProbe_Line("check=" .. (ok and "pass:" or "fail:") .. tostring(name))
end

{functions}{init}function Trig_{name}_User()
{body}end

"""


def _indent(code: str) -> str:
    return "".join(f"    {line}\n" if line.strip() else "\n" for line in code.splitlines())


def script(language: str, seconds: float, user: str | None = None, functions: str | None = None,
           init: str | None = None) -> str:
    """The probe trigger. `init` runs inside map initialization - before the map's own initialization triggers and
    before any timer - so it can set what a dialog would have asked for, or call ProbeSkipDialogs()."""
    lua = language == "lua"
    template = LUA if lua else JASS
    if (functions is not None or init is not None) and user is None:
        user = ""
    call = ("" if user is None else
            f"    if not wc3mcpProbe_userRan then\n        wc3mcpProbe_userRan = true\n        Trig_{NAME}_User()\n    end\n"
            if lua else
            f"    if not wc3mcpProbe_userRan then\n        set wc3mcpProbe_userRan = true\n"
            f"        call Trig_{NAME}_User()\n    endif\n")
    call_init = ("" if init is None else f"    Trig_{NAME}_Init()\n" if lua else f"    call Trig_{NAME}_Init()\n")
    text = template.format(name=NAME, seconds=f"{float(seconds):.2f}", report=REPORT.replace("\\", "\\\\"),
                           started=STARTED.replace("\\", "\\\\"), partial=PARTIAL.replace("\\", "\\\\"),
                           dialog=DIALOG.replace("\\", "\\\\"), limit=MAX_MESSAGES, call_user=call,
                           call_init=call_init)
    if user is None:
        return text
    own = functions.strip("\n") + "\n\n" if functions else ""
    init_fn = "" if init is None else (f"function Trig_{NAME}_Init()\n{_indent(init)}end\n\n" if lua else
                                       f"function Trig_{NAME}_Init takes nothing returns nothing\n{_indent(init)}"
                                       "endfunction\n\n")
    return ((LUA_USER if lua else JASS_USER).replace("{name}", NAME).replace("{shot}", SHOT.replace("\\", "\\\\"))
            .replace("{functions}", own)
            .replace("{init}", init_fn).replace("{body}", _indent(user)) + text)


def route_messages(script_text: str, mouse: bool = True) -> str:
    """war3map.j with the probe's message globals, and every BJDebugMsg call of the map going through
    wc3mcpProbe_Msg (declared first, so any function may call it)."""
    head, sep, body = script_text.partition("endglobals")
    if not sep:
        raise ToolError("probe_script_failed", "the map script has no globals block", hint="script_validate")
    body = re.sub(r"\b(" + "|".join(ROUTED) + r")\b", lambda m: ROUTED[m.group(1)], body)
    # classic 1.27 has 16 player slots (Player(0..15)); Player(16..23) crashes the game
    extra = JASS_MESSAGES.format(limit=MAX_MESSAGES, dialog=DIALOG.replace("\\", "\\\\"),
                                 players=23 if mouse else 15)
    if not mouse:   # classic 1.27 JASS has no EVENT_PLAYER_MOUSE_DOWN
        extra = extra.replace(
            "            call TriggerRegisterPlayerEvent(click, Player(i), EVENT_PLAYER_MOUSE_DOWN)\n", "")
    return head + JASS_GLOBALS + sep + extra + body


JASS_MAIN = re.compile(r"^[ \t]*function[ \t]+main[ \t]+takes\b[^\n]*\n(?:[ \t]*(?:local\b[^\n]*|//[^\n]*|\r?)\n)*",
                       re.M)
LUA_MAIN = re.compile(r"\bfunction\s+main\s*\(\s*\)")


def inject(script_text: str, language: str, code: str) -> str:
    """A script without war3map.wtg (protected or script-only map) with the probe code right before main and its
    InitTrig called first thing in main (after main's locals): there is no trigger list to add it to."""
    lua = language == "lua"
    head, sep, rest = ("", "", script_text) if lua else script_text.partition("endglobals")
    if not lua and not sep:
        raise ToolError("probe_script_failed", "the map script has no globals block", hint="script_validate")
    m = (LUA_MAIN if lua else JASS_MAIN).search(rest)
    if m is None:
        raise ToolError("probe_script_failed", "the map script has no main function", hint="map_file_read the script")
    if lua:
        return rest[:m.start()] + code + "\n" + rest[m.start():m.end()] + f" InitTrig_{NAME}() " + rest[m.end():]
    # the banners let script_validate tell errors in the probe code from errors in the map
    rest = (rest[:m.start()] + f"{validate.BAR}\n// Trigger: {NAME}\n{code}\n//*\n//*  main\n" + rest[m.start():m.end()]
            + f"call InitTrig_{NAME}()\n" + rest[m.end():])
    return head + f"    trigger gg_trg_{NAME} = null\n" + sep + rest


def _mouse_event_available(catalog) -> bool:
    """EVENT_PLAYER_MOUSE_DOWN is a Reforged-era constant; classic 1.27 common.j does not declare it."""
    try:
        header = (validate.tool_dir(catalog) / "common.j").read_text("utf-8", "replace")
    except Exception:
        return True   # let script_validate report whatever is wrong with the tools
    return "EVENT_PLAYER_MOUSE_DOWN" in header


def build(source, dest, catalog, project=None, seconds: float = 10.0, user: str | None = None,
          functions: str | None = None, init: str | None = None) -> Path:
    """Write a copy of the map (the open working copy when `project` is given) with the probe trigger in it, running
    the caller's `user` code (JASS or Lua statements, as the map's language) when given, after the caller's own
    `functions`."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if project is not None:
        project.save(dest=dest, format="mpq" if dest.suffix else "folder")
    else:
        shutil.copyfile(Path(source), dest)
    copy = MapProject.open(dest)
    try:
        language = script_ops.language(copy)
        mouse = _mouse_event_available(catalog)
        code = script(language, seconds, user, functions, init)
        if _read(copy, "war3map.wtg") is None:   # protected or script-only: no trigger list, straight into the script
            name = script_ops._script_file(copy, language)
            text = inject(copy.read(name).decode("utf-8", "surrogateescape"), language, code)
        else:
            # in its own last category: trigger code is emitted in tree order, so probe_script can call any map
            # function
            triggers_edit(copy, catalog, [{"op": "category", "name": NAME},
                                          {"op": "trigger", "name": NAME, "category": NAME, "script": code}])
            name = script_ops.script_build(copy, catalog)["file"]
            text = copy.read(name).decode("utf-8", "surrogateescape")
        if language != "lua":
            text = route_messages(text, mouse=mouse)
        copy.write(name, text.encode("utf-8", "surrogateescape"))
        checked = script_ops.script_validate(copy, catalog)
        if not checked["ok"]:
            first = checked["errors"][0]
            mine = (user is not None or functions is not None or init is not None) and first.get("trigger") == NAME
            raise ToolError("probe_script_failed", f"the probed map's script does not compile: {first['message']}",
                            hint="fix probe_script (it runs as the body of Trig_wc3mcpProbe_User; declare locals "
                            "first) or probe_functions (whole functions, placed before it)" if mine
                            else "fix the map script (script_validate)", errors=checked["errors"][:5])
        if not any(f["name"].lower() == "war3mapmap.blp" for f in copy.list_files()):
            copy.write("war3mapMap.blp", terrain_ops.minimap(copy, catalog))   # the game quits on a map without one
        copy.save()
    finally:
        copy.close(discard=True)
    return dest


def parse(lines: list[str]) -> dict:
    """"key=value" report lines as a dict, numbers as numbers; message<n> lines (BJDebugMsg text) as messages;
    ProbeReport text as reports."""
    out: dict = {"messages": [], "reports": []}
    for line in lines:
        key, sep, value = line.partition("=")
        if re.fullmatch(r"message\d+", key) and sep:
            out["messages"].append(value)
        elif re.fullmatch(r"messageto\d+", key) and sep:
            out.setdefault("message_to", []).append(value)   # "all", a player id, or the ids of a force
        elif key == "report" and sep:
            out["reports"].append(value)
        elif key == "report+" and sep and out["reports"]:
            out["reports"][-1] += value
        elif key == "userchat" and sep:   # "<player id>:<text>" a person typed during the run
            out.setdefault("user_input", {}).setdefault("chat", []).append(value)
        elif key == "user.clicks" and sep:
            if int(value):
                out.setdefault("user_input", {})["clicks"] = int(value)
        elif key == "camera" and sep:
            out.setdefault("camera", []).append(value)
        elif key == "ai" and sep:
            out.setdefault("ai", []).append(value)
        elif key == "script.started" and sep:   # game seconds at which the probe script began
            out["script_started"] = float(value)
        elif key == "mark" and sep:   # "<game seconds>:<name>" of ProbeMark / ProbeScreenshot
            at, _, name = value.partition(":")
            out.setdefault("marks", []).append({"name": name, "time": round(float(at), 2)})
        elif key == "check" and sep:
            verdict, _, name = value.partition(":")
            out.setdefault("checks", {})[name] = verdict == "pass"
        else:
            out[key] = (int(value) if sep and value.lstrip("-").isdigit() else value if sep else True)
    if "handles.start" in out and "handles.end" in out:
        start, end, seconds = out.pop("handles.start"), out.pop("handles.end"), out.pop("handles.seconds", 0)
        growth = end - start
        out["handles"] = {"start": start, "end": end, "growth": growth, "seconds": seconds,
                          "per_minute": round(growth / (seconds / 60), 1) if seconds else None}
    if "checks" in out:   # ProbeExpect: the run's own verdict, so a caller reads pass/fail instead of text
        failed = sorted(name for name, ok in out["checks"].items() if not ok)
        out["checks_failed"] = failed
        out["checks_passed"] = len(out["checks"]) - len(failed)
    return out
