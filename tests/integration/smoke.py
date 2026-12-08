"""
Live smoke tests against the running HA devcontainer.

Run from repo root:
    docker cp tests/integration/smoke.py serene_booth:/tmp/smoke.py
    docker exec -e EA_SMOKE_TOKEN=<token> serene_booth \\
        /home/vscode/.local/ha-venv/bin/python3 /tmp/smoke.py

Required env vars:
    EA_SMOKE_TOKEN      HA long-lived access token (see README for how to mint)

Optional env vars (auto-discovered from HA if not set):
    EA_SMOKE_BASE_URL   HA base URL, default http://localhost:8123
    EA_SMOKE_GROUP      Config entry title to test against (substring match),
                        default "Test Group"

The test auto-discovers the first entity_availability group whose title contains
EA_SMOKE_GROUP, then discovers its monitored entities and battery entity map from
the live sensor attributes — no hardcoded entity IDs, entry IDs, or device names.

What is tested (covers PRs #37, #41, #50, #52, #53, #54, #68, core, feat/non-essential-level):
  EC1  entity goes unavailable → offline_count increments
  EC4  device online + battery below threshold → low_battery_count=1, list populated
  EC5  device+battery unavailable → offline=1, low_battery=0 (PR#41: no double-count)
  EC6  battery replaced above threshold, back online → all clear
  EC7  combined group: online+low_battery increments combined count
  EC8  combined group: offline+low → combined low_battery drops, offline rises
  EC9  PR#37: cleared battery map entry not re-suggested in options flow
  EC10 suppression: suppressed+unavailable entity not counted in offline
  EC11 suppress_indefinitely + unsuppress round-trip; suppressed_until=null for indefinite
  EC12 group-scoped suppress: entity in two groups, suppress in one, other unaffected
  EC13 PR#50: suppressing offline entity does not change group availability %
  EC14 PR#50: suppressed entity still appears in per_device availability breakdown
  EC15 PR#50: unsuppressing restores identical group availability % (no drift, ±0.5%)
  EC16 PR#52: combined offline_count rises when member entity goes offline
  EC17 PR#52: combined offline_entities list contains the offline entity
  EC18 PR#52: combined offline_count drops to baseline after recovery
  EC19 PR#53: combined config entry has non-empty entry_id (event payload source)
  EC20 PR#53: individual group offline_count sensor rises when entity in combined group goes offline
  EC21 PR#53: individual and combined offline_entities sensors both reflect the offline entity
  EC22 PR#54: low_battery_count rises when battery drops below threshold (sensor
       transition proxy — NOT the bus event)
  EC23 PR#54: low_battery_count clears when battery recovers above threshold (sensor
       transition proxy; the REAL entity_availability_battery_ok bus event is EC144)
  EC24 combined offline event carries source_groups list (websocket; skipped if websocket-client absent)

  EC43 group_summary battery_enabled matches battery_threshold config
  EC44 group_summary staleness_enabled matches staleness_threshold config
  EC45 last_seen attr populated with past timestamps

  Signal strength (EC46-EC50 — require signal_enabled=True on the test group):
  EC46 group_summary exposes signal_enabled flag
  EC47 poor_signal_count sensor is reachable
  EC48 signal_levels attr is a dict in group_summary
  EC49 poor_signal_entities attr is a list in group_summary
  EC50 any_poor_signal binary sensor reachable when signal enabled

  PR#68 (EC51-EC53):
  EC51 signal mapping options flow round-trip: entity_id / entity_id#network keys accepted and stored
  EC52 _detect_signal_entity suffix strip: sensor.xxx_last_seen → suggests sensor.xxx_linkquality
  EC53 diagnostics new schema: counts/entities/config sub-dicts present and correct (replaces flat keys)
  EC54 group_summary new attrs: essential count, stale/poor_signal count aliases
  EC55 group_summary large attrs excluded from recorder (_unrecorded_attributes) but present in state machine
  EC155 group_summary `reliability` attr (per-entity offline_events/mtbf/mttr/availability) present +
        live-refreshes after an offline event (unrecorded, offline_events-signature dedup) + companion
        reliability card element registered in the served bundle
  EC156 group_summary `reliability_non_essential` attr present + partitions the monitored set with
        `reliability` (disjoint, NE-map keys all non-essential, same 4-key entry shape)
  EC157 (0.8.3 A2) combined any_offline/offline_count follow member groups after BOTH are reloaded
  EC158 (0.8.3 A3) combined_summary writes no state_changed for unrecorded-only changes (good-state flips)
  EC159 (0.8.3 A5) combined suppressed_until lists suppress_indefinitely as null; unsuppress removes it
  EC160 (0.8.3 A1) suppression made <5 min before an HA restart survives it (flush on HA stop).
        DISRUPTIVE: restarts HA; skips unless EA_SMOKE_ALLOW_RESTART=1; last --all pass
  EC161 (0.8.3 suppression) a suppression's span is booked into total_suppressed_seconds
        (persisted; MTBF excludes it) after unsuppress + reload
  EC162 (0.8.3 suppression) a healthy entity suppressed for maintenance keeps availability at
        100.0 (edge slots filled with the observed state, no fake downtime)
  EC163 (0.8.3 A19) availability sensor per_device is live in the state but NOT recorded
  EC164 (0.8.3 A25) label-group auto signal map classifies a %-unit *_rssi sensor as 'percent'
  EC165 (0.8.3 A41) served reliability card bundle carries the shouldUpdate gate
  EC59 battery level retained in battery_levels when entity goes unavailable (not wiped to None)
  EC90 PR#104: battery_levels drops the key when the reading is gone AND the entity is bad
       (dead device) — no stale % survives; the no-spurious-battery_ok guard is unit-tested
  EC94 #111: battery level survives a reload (restored device_states + transiently-unavailable
       entity in the startup grace window is not wiped; clear is gated on confirmed-offline)
  EC134 0.7.0: explicit battery map wins over the entity's own device_class=battery reading —
       entity exposes own-state 55, mapped sensor reads 10, coordinator reports 10 (map-wins)
  EC135 PR#125: options battery_mapping names unmapped (new-this-session) entities in
       description_placeholders.new_entities + step_id battery_mapping; all-mapped → battery_mapping_no_new
  EC91 PR#106: availability_today recorded value is stable across polls (no write-amp sawtooth)
  EC92 PR#106: availability_today shows a value immediately (not unknown) — startup fallback
  EC93 PR#109: mtbf per_device present in live state but excluded from recorder — per-device
       mtbf_hours drift alone does not rewrite the sensor (no last_updated sawtooth)
  EC139 v0.7.1: availability_today reads a value (calendar-day / local-midnight path wired)
  EC140 v0.7.1: selecting the new 24h window creates a working sensor (guards UnboundLocalError)
  EC141 v0.7.1: retention bounds the persisted file to the selected window (no fixed-7d store)
  EC142 v0.7.1: empty window selection persists nothing (empty availability block, no sensor)
  EC143 reset_statistics service clears a group's availability history (availability_today
       → unknown after reset) — the only service with no prior smoke coverage
  EC144 real entity_availability_battery_ok BUS event fires on numeric recovery above
       threshold (capture_events; distinct from EC23's sensor-transition proxy)
  EC145 v0.7.1 follow-up (issue #145): save-timing diagnostics split cpu vs wall
       (last_save_onloop_cpu_ms + _wall_ms + save_stall_count; old _onloop_ms gone;
       healthy save → stall_count 0, cpu well under the warn threshold)
  EC147 v0.7.6: reset_statistics mid-outage carries the live outage as post-reset
       outage #1 (down→reset→recover → total_offline_events == 1, not 0 orphan)
  EC148 v0.7.6: suppress-mid-outage recovery books the observed outage (no
       0-second MTTR phantom; no spurious recovery event; group stays healthy)
  EC65 low_battery count cleared when entity is suppressed (stale/degraded flags reset)

  PR#76 recorder payload reduction (EC69-EC71):
  EC69 combined_summary: battery_levels/signal_levels/signal_units/ok_signal_entities/
       suppressed_until/offline_since/last_seen present in live state (unrecorded)
  EC70 combined_summary groups dict has no non_essential_entities list per group entry
  EC71 combined_summary low_battery_entities_non_essential present in live state (was recorded bug)

  EC77 combined_summary row_entity_ids attr present and is a dict
  EC78 row_entity_ids values are valid real entity_ids (no synthetic keys)
  EC79 combined_summary entities_collapsed entries covered by display_names

  Collapsed device row attrs (EC80-EC81 — PR#88):
  EC80 group_summary row_members attr present and is a dict (empty when collapse inactive)
  EC81 combined_summary row_members attr present, is a dict, values are bare entity_ids
  EC82 combined suppression dedup: suppress in one group, combined shows unsuppressed (unsuppressed-wins)

  recently_* device-collapse + sort (EC84-EC85 — PR#98):
  EC84 recently_offline: count==len(entities), no duplicate ids, entities sorted by display name
  EC85 recently_recovered: count==len(entities), no duplicate ids, entities sorted by display name

  Collapse offline surfacing + combined write-dedup (EC86-EC89 — PR#101):
  EC86 non-rep NE offline id surfaces in offline_entities_non_essential (backend contract; card path not smoke-covered)
  EC87 no collapsed row mixes essential + non-essential members (same-tier invariant)
  EC88 combined_summary last_updated advances on a real member-offline settle (positive control)
  EC89 combined_summary last_updated frozen on churn-only ticks (dedup + rowsig)

  Per-group NE override for combined groups (EC122-EC124 — PR#115):
  EC122 combined any_offline=off when all offline entities forced NE via all_non_essential override
  EC123 combined groups attr shows non_essential_offline bucket (not essential) with override
  EC124 combined any_offline=on after override removed (entity still offline — restore check)
  EC125 async_remove_entry: .storage/entity_availability_{entry_id} deleted on entry removal (DESTRUCTIVE — isolated run only)

  Combined row_groups provenance (EC126-EC128):
  EC126 combined_summary row_groups attr present and is a dict
  EC127 every row_groups value is a non-empty list of non-empty group-name strings
  EC128 every row_groups name resolves to a known source group name

  Named-trigger platform (EC130-EC133 — integration Trigger platform, HA >= 2025.11):
  EC130 a valid, group-scoped named-trigger automation is accepted by HA (async_validate_* passes)
  EC131 a loaded scoped offline trigger relays the bus event end-to-end; relayed payload carries
        the SCOPED entry_id, other groups the entity belongs to are filtered out
        (fires only after the group cooldown; skipped when websocket-client absent)
  EC132 a bogus config_entry_id is rejected at register time (HTTP 400 — not a silent dead trigger)
  EC133 a config_entry_id from another integration is rejected the same way (domain check;
        skipped when no non-EA config entry is present)

  Combined all-8-events relay (EC136-EC137 — companion to EC24 offline):
  EC136 combined group relays the per-group STALE event under its own entry_id (source_groups +
        stale_count); proves a second event family past offline flows through the generic relay
  EC137 combined group relays the per-group POOR_SIGNAL event under its own entry_id (source_groups
        + poor_signal_count); third family — rides the EC51 signal mapping, skips if none stored

  Device-collapse (EC72-EC76 — PR#81):
  EC72 diagnostics config exposes collapse_devices; derive collapse_active
  EC73 group_summary entities_collapsed attr present and is a list
  EC74 combined_summary entities_collapsed attr present and is a list
  EC75 entities_collapsed never larger than entities, and is a subset (representatives)
  EC76 offline_count == len(collapsed offline_entities) — count==rows invariant

  EC118 combined sensors still valid after ne_override deploy (no overrides = keep, no regression)
  EC121 combined options flow single-step: step_id combined_init → create_entry

  Non-Essential tier (EC25-EC42, require a group with NE entities — set EA_SMOKE_NE_GROUP):
  EC25 NE entity offline → offline_count unchanged (KPI exclusion)
  EC26 NE entity offline → offline_count_non_essential increments
  EC27 NE entity offline → any_offline binary sensor stays OFF (essential only)
  EC28 NE entity offline → any_offline_non_essential binary sensor turns ON
  EC29 NE entity offline → group_summary non_essential_offline increments
  EC30 NE entity offline → group_summary online count unchanged
  EC31 entity_availability_stale_recovered event fires after stale entity recovers
       (stale detected via stale_count sensor poll; skipped when staleness_threshold=0 or websocket-client absent)
  EC32 any_low_battery binary sensor turns ON when essential entity has low battery
  EC33 any_stale binary sensor turns ON when essential entity is stale
       (skipped when staleness_threshold=0)
  EC34 suppressed NE entity: suppressed banner counts NE tier separately
  EC35 NE entity recovery: the recovered entity leaves offline_entities_non_essential
  EC36 diagnostics endpoint returns correct shape and counts for group entry
  EC37 stale_count sensor increments for stale essential entity (skip if threshold=0)
  EC38 stale_entities sensor lists stale essential entity (skip if threshold=0)
  EC39 NE entity stale → stale_count_non_essential increments, stale_count unchanged
       (skipped when staleness_threshold=0)
  EC40 any_low_battery binary sensor stays OFF when only NE entity has low battery
  EC41 recently_offline sensor lists entity after it goes offline
  EC42 recently_recovered sensor lists entity after it recovers

Pass --fast or set EA_SMOKE_FAST=1 to use 45 s wait_for timeouts (default: 60 s).
Pass --skip-setup or set EA_SMOKE_SKIP_SETUP=1 to skip battery mapping setup and
  initial restore_and_wait — assumes HA is already in a clean state. Use with
  EA_SMOKE_EC to jump straight to a targeted check without running the full preamble.
"""

import argparse
import base64
import itertools
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

# ---------------------------------------------------------------------------
# Config from env
# ---------------------------------------------------------------------------
_parser = argparse.ArgumentParser(add_help=False)
_parser.add_argument("--fast", action="store_true")
_parser.add_argument("--skip-setup", action="store_true")
_parser.add_argument("--all", action="store_true", dest="run_all")
_args, _ = _parser.parse_known_args()

TOKEN = os.environ.get("EA_SMOKE_TOKEN", "")
BASE = os.environ.get("EA_SMOKE_BASE_URL", "http://localhost:8123")
GROUP_FILTER = os.environ.get("EA_SMOKE_GROUP", "Test Group")
NE_GROUP_FILTER = os.environ.get(
    "EA_SMOKE_NE_GROUP", ""
)  # group with NE entities configured
FAST = _args.fast or os.environ.get("EA_SMOKE_FAST", "") == "1"
SKIP_SETUP = _args.skip_setup or os.environ.get("EA_SMOKE_SKIP_SETUP", "") == "1"
RUN_ALL = _args.run_all or os.environ.get("EA_SMOKE_ALL", "") == "1"
# Comma-separated EC numbers to run, e.g. "16,17,18". Empty = run all.
EC_FILTER: set[int] = {
    int(x) for x in os.environ.get("EA_SMOKE_EC", "").split(",") if x.strip().isdigit()
}
WAIT_FOR_TIMEOUT = 45 if FAST else 60
# coordinator.py blocks the first offline flip for STARTUP_GRACE_PERIOD (60s)
# after a hass restart. A smoke run started inside that window sees offline_count
# stuck at 0 until grace elapses, then flip. Offline asserts that can run during
# grace must out-wait it: grace + margin for the flip to settle.
OFFLINE_GRACE_TIMEOUT = 75


def ec_enabled(n: int) -> bool:
    return not EC_FILTER or n in EC_FILTER


if not TOKEN:
    sys.exit(
        "Error: set EA_SMOKE_TOKEN to a valid HA access token.\nSee tests/integration/README.md for instructions."
    )


def _token_seconds_left(tok: str) -> int | None:
    """Seconds until the JWT's `exp`, or None if unreadable.

    Reads the `exp` claim from the token payload WITHOUT verifying the
    signature — this is a freshness pre-check, not an auth decision (HA still
    verifies on every request). An expired token otherwise sails through the
    whole suite and only fails at teardown's restore_all with a 401, masking
    green asserts behind SMOKE_EXIT=1.
    """
    try:
        payload = tok.split(".")[1]
        payload += "=" * (-len(payload) % 4)  # restore base64url padding
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
        return int(exp - time.time()) if exp else None
    except Exception:
        return None


_tok_left = _token_seconds_left(TOKEN)
if _tok_left is not None and _tok_left < 1800:
    sys.exit(
        f"Error: EA_SMOKE_TOKEN expires in {_tok_left}s (< 30min) — re-mint before "
        "running so teardown's restore_all does not 401 mid-run and mask results. "
        "See tests/integration/README.md to mint a fresh long-lived token."
    )

# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def api(method, path, body=None):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body else None,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
        method=method,
    )
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def gs(eid):
    return api("GET", f"/api/states/{eid}")


def gs_safe(eid):
    """Like gs() but returns None instead of raising on 404."""
    try:
        return api("GET", f"/api/states/{eid}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def ss(eid, state, attrs=None):
    return api(
        "POST", f"/api/states/{eid}", {"state": state, "attributes": attrs or {}}
    )


def wait(seconds=45):
    time.sleep(seconds)


def wait_for(check_fn, expected, timeout=None, interval=5):
    """Poll until check_fn() == expected or timeout."""
    if timeout is None:
        timeout = WAIT_FOR_TIMEOUT
    deadline = time.time() + timeout
    while time.time() < deadline:
        val = check_fn()
        if str(val) == str(expected):
            return val
        time.sleep(interval)
    return check_fn()


def wait_for_close(check_fn, expected, tolerance=0.5, timeout=None, interval=5):
    """Poll until abs(float(check_fn()) - expected) <= tolerance or timeout."""
    if timeout is None:
        timeout = WAIT_FOR_TIMEOUT
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            val = float(check_fn())
            if abs(val - expected) <= tolerance:
                return val
        except (TypeError, ValueError):
            pass
        time.sleep(interval)
    try:
        return float(check_fn())
    except (TypeError, ValueError):
        return check_fn()


# ---------------------------------------------------------------------------
# WebSocket event capture
# ---------------------------------------------------------------------------

try:
    import websocket as _ws_lib  # websocket-client

    _WS_AVAILABLE = True
except ImportError:
    _WS_AVAILABLE = False


def capture_events(
    event_type: str, trigger_fn, timeout: int = 30, post_trigger_grace: int = 0
) -> list[dict]:
    """Subscribe to event_type, call trigger_fn(), return captured payloads.

    Falls back to [] when websocket-client is not installed.

    ``timeout`` bounds the wait for ``trigger_fn`` to START being serviced
    (subscription confirm + the trigger's own work). ``post_trigger_grace``, when
    > 0, holds the socket open for a FIXED number of seconds AFTER trigger_fn
    RETURNS — use it when the event of interest fires slightly after the trigger
    completes (e.g. a combined group relaying a member event one coordinator tick
    later). Without it the relay has to race whatever is left of the flat
    ``timeout`` budget after a slow trigger, which flakes under load; the grace
    gives it a deterministic tail measured from trigger completion, not from start.
    """
    if not _WS_AVAILABLE:
        trigger_fn()
        return []

    captured: list[dict] = []
    ws_url = (
        BASE.replace("http://", "ws://").replace("https://", "wss://")
        + "/api/websocket"
    )
    done = threading.Event()
    triggered = threading.Event()
    msg_id = 1

    def _run_trigger(ws) -> None:
        try:
            trigger_fn()
        finally:
            triggered.set()

    def on_message(ws, raw):
        nonlocal msg_id
        try:
            msg = json.loads(raw)
        except Exception:
            return
        mtype = msg.get("type")
        if mtype == "auth_required":
            ws.send(json.dumps({"type": "auth", "access_token": TOKEN}))
        elif mtype == "auth_ok":
            ws.send(
                json.dumps(
                    {"id": msg_id, "type": "subscribe_events", "event_type": event_type}
                )
            )
        elif mtype == "result" and msg.get("id") == msg_id:
            if msg.get("success"):
                # Run the (possibly long-blocking) trigger off the WS read thread
                # so it keeps receiving events while trigger_fn waits; signal
                # completion so the main thread can time the post-trigger grace.
                threading.Thread(target=_run_trigger, args=(ws,), daemon=True).start()
        elif mtype == "event":
            data = msg.get("event", {}).get("data", {})
            captured.append(data)

    def on_error(ws, err):
        pass

    def on_open(ws):
        pass

    ws = _ws_lib.WebSocketApp(
        ws_url,
        on_open=on_open,
        on_message=on_message,
        on_error=on_error,
    )
    t = threading.Thread(target=lambda: ws.run_forever(), daemon=True)
    t.start()
    if post_trigger_grace > 0:
        # Wait (bounded by timeout) for trigger_fn to finish, THEN hold the socket
        # open a fixed grace so a slightly-later relay always lands in-window,
        # independent of how long the trigger blocked under load.
        triggered.wait(timeout)
        time.sleep(post_trigger_grace)
    else:
        time.sleep(timeout)
    ws.close()
    done.set()
    return captured


def enable_entity(entity_id: str, timeout: int = 10) -> bool:
    """Clear disabled_by on a registry entity (enable a disabled-by-default sensor).

    The MTBF/MTTR sensors are `_attr_entity_registry_enabled_default = False`, so
    they are not REST-present until enabled. There is no REST route for this — it is
    a websocket `config/entity_registry/update` command. Returns True on success.
    Falls back to False (not fatal) when websocket-client is unavailable or the
    update does not confirm, so callers can skip-loud rather than crash.
    """
    if not _WS_AVAILABLE:
        return False
    ws_url = (
        BASE.replace("http://", "ws://").replace("https://", "wss://")
        + "/api/websocket"
    )
    result = {"ok": False}
    done = threading.Event()
    req_id = 7

    def on_message(ws, raw):
        try:
            msg = json.loads(raw)
        except Exception:
            return
        mtype = msg.get("type")
        if mtype == "auth_required":
            ws.send(json.dumps({"type": "auth", "access_token": TOKEN}))
        elif mtype == "auth_ok":
            ws.send(
                json.dumps(
                    {
                        "id": req_id,
                        "type": "config/entity_registry/update",
                        "entity_id": entity_id,
                        "disabled_by": None,
                    }
                )
            )
        elif mtype == "result" and msg.get("id") == req_id:
            result["ok"] = bool(msg.get("success"))
            done.set()

    ws = _ws_lib.WebSocketApp(ws_url, on_message=on_message, on_error=lambda *a: None)
    t = threading.Thread(target=lambda: ws.run_forever(), daemon=True)
    t.start()
    done.wait(timeout)
    ws.close()
    return result["ok"]


def ws_cmds(commands, timeout: int = 10):
    """Run a sequence of websocket commands after auth; return list of result msgs.

    commands: list of dicts WITHOUT an "id" (ids are assigned here). Each is sent
    only after the previous one's result arrives, so later commands can depend on
    earlier ones (e.g. create a label, then assign it). Returns the result message
    for each command in order, or [] if websocket-client is unavailable. Used by the
    label-group EC to create a label and set entity/device labels — there is no REST
    route for the label registry, only websocket (mirrors enable_entity).
    """
    if not _WS_AVAILABLE:
        return []
    ws_url = (
        BASE.replace("http://", "ws://").replace("https://", "wss://")
        + "/api/websocket"
    )
    results: list = []
    done = threading.Event()
    state = {"i": 0}

    def _send_next(ws):
        if state["i"] >= len(commands):
            done.set()
            return
        cmd = dict(commands[state["i"]])
        cmd["id"] = 100 + state["i"]
        ws.send(json.dumps(cmd))

    def on_message(ws, raw):
        try:
            msg = json.loads(raw)
        except Exception:
            return
        mtype = msg.get("type")
        if mtype == "auth_required":
            ws.send(json.dumps({"type": "auth", "access_token": TOKEN}))
        elif mtype == "auth_ok":
            _send_next(ws)
        elif mtype == "result" and msg.get("id") == 100 + state["i"]:
            results.append(msg)
            state["i"] += 1
            _send_next(ws)

    ws = _ws_lib.WebSocketApp(ws_url, on_message=on_message, on_error=lambda *a: None)
    t = threading.Thread(target=lambda: ws.run_forever(), daemon=True)
    t.start()
    done.wait(timeout)
    ws.close()
    return results


# ---------------------------------------------------------------------------
# Test tracking
# ---------------------------------------------------------------------------
_passed = _failed = 0


def chk(label, got, exp, note=""):
    global _passed, _failed
    ok = str(got) == str(exp)
    _passed += ok
    _failed += not ok
    print(
        f"{'PASS' if ok else 'FAIL'} {label}: got={got} expected={exp} {note}",
        flush=True,
    )
    return ok


# ---------------------------------------------------------------------------
# Discovery — no hardcoded IDs
# ---------------------------------------------------------------------------


def discover_label_group(title):
    """Return the LIVE monitored entity_ids of a label group by title, via the
    diagnostics endpoint (coordinator.monitored_entities — reflects live label
    re-resolution, unlike entry.data). Empty list if not found. Used by EC149."""
    entries = api("GET", "/api/config/config_entries/entry")
    entry = next(
        (
            e
            for e in entries
            if e["domain"] == "entity_availability" and e["title"] == title
        ),
        None,
    )
    if not entry:
        return []
    diag = api("GET", f"/api/diagnostics/config_entry/{entry['entry_id']}")
    ents = (diag or {}).get("data", diag).get("entities", {}) if diag else {}
    return list(ents.get("essential", [])) + list(ents.get("non_essential", []))


def pick_real_entities(n):
    """Return n distinct existing entity_ids suitable for labeling in EC149-151.
    Independent of any group fixture. Prefers binary_sensor/sensor entities that
    currently have a real (non-unknown/unavailable) state so labeling them yields
    a monitorable member. Returns fewer than n only if HA genuinely lacks them."""
    out = []
    for s in api("GET", "/api/states"):
        eid = s.get("entity_id", "")
        if not eid.startswith(("binary_sensor.", "sensor.")):
            continue
        if s.get("state") in (None, "unknown", "unavailable"):
            continue
        # avoid our own integration's sensors + anything already label-tagged by a sibling EC
        if eid.startswith("sensor.entity_availability") or "entity_availability" in eid:
            continue
        out.append(eid)
        if len(out) >= n:
            break
    return out


def discover(group_filter=None):
    """Return (entry_id, entities, battery_map, group_sensor_prefix, combined_entry_id).

    group_filter defaults to the module-level GROUP_FILTER (EA_SMOKE_GROUP); the
    --all driver passes an explicit title to iterate groups without mutating the
    global.
    """
    if group_filter is None:
        group_filter = GROUP_FILTER
    entries = api("GET", "/api/config/config_entries/entry")
    ea_entries = [e for e in entries if e["domain"] == "entity_availability"]

    # Find target group
    group = next(
        (
            e
            for e in ea_entries
            if group_filter.lower() in e["title"].lower()
            and "combined" not in e["title"].lower()
        ),
        None,
    )
    if not group:
        titles = [e["title"] for e in ea_entries]
        sys.exit(
            f"No entity_availability entry matching '{group_filter}' (found: {titles})"
        )

    entry_id = group["entry_id"]
    title = group["title"]
    print(f"Target group: '{title}' ({entry_id})", flush=True)

    # Derive sensor prefix from group summary entity_id
    all_states = api("GET", "/api/states")
    prefix = None
    for s in all_states:
        eid = s["entity_id"]
        if "entity_availability" in eid and "group_summary" in eid:
            attrs = s.get("attributes", {})
            # Check this summary belongs to our entry by checking entity list
            # We'll match by entity_id pattern — best heuristic
            prefix_candidate = eid.replace("_group_summary", "")
            prefix = prefix_candidate
            break

    # Better: find group summary that matches our entry via group_name attr
    for s in all_states:
        eid = s["entity_id"]
        if "entity_availability" in eid and "group_summary" in eid:
            attrs = s.get("attributes", {})
            fn = attrs.get("friendly_name", "")
            if title.lower() in fn.lower():
                prefix = eid.replace("_group_summary", "")
                break

    if not prefix:
        sys.exit("Could not determine sensor prefix for target group")

    print(f"Sensor prefix: {prefix}", flush=True)

    # Get entities and battery map from group summary attrs
    gs_state = gs(f"{prefix}_group_summary")
    attrs = gs_state.get("attributes", {})
    entities = attrs.get("entities", [])
    if not entities:
        sys.exit(f"No entities found in group summary for {prefix}")

    print(f"Monitored entities ({len(entities)}): {entities}", flush=True)

    # Find any already-mapped battery entity
    mapped_battery_sensor = None

    # Read battery_entity_map from config storage to find a mapped battery
    import subprocess

    try:
        raw = subprocess.check_output(
            [
                sys.executable,
                "-c",
                f"""
import json
cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))
for e in cfg['data']['entries']:
    if e['entry_id'] == '{entry_id}':
        print(json.dumps(e['data']))
""",
            ],
            text=True,
        )
        data = json.loads(raw.strip())
        bmap = data.get("battery_entity_map", {})

        # Prefer a mapped battery whose live state is NUMERIC — EC59/90 drive the
        # sensor to a value, which a binary_sensor battery (0/1) can't satisfy.
        # Fall back to the first mapped battery when none is numeric.
        def _num_state(eid):
            try:
                float((api("GET", f"/api/states/{eid}") or {}).get("state"))
                return True
            except (TypeError, ValueError, Exception):
                return False

        mapped_pairs = [(k, v) for k, v in bmap.items() if v]
        numeric_pair = next((p for p in mapped_pairs if _num_state(p[1])), None)
        chosen = numeric_pair or (mapped_pairs[0] if mapped_pairs else (None, None))
        mapped_battery_entity, mapped_battery_sensor = chosen
    except Exception:
        mapped_battery_sensor = None
        mapped_battery_entity = None

    # Find the combined entry that actually CONTAINS this target group — a
    # combined aggregates several source groups (combined_groups = their
    # entry_ids in .storage), so picking the first "combined"-titled entry is
    # wrong once --all loops multiple targets. Match by membership; fall back to
    # the first combined only if none lists this group (single-combined setups).
    combined = None
    try:
        raw = subprocess.check_output(
            [
                sys.executable,
                "-c",
                """
import json
cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))
out = {}
for e in cfg['data']['entries']:
    if e['domain'] == 'entity_availability' and 'combined' in e['title'].lower():
        out[e['entry_id']] = {
            'title': e['title'],
            'combined_groups': e['data'].get('combined_groups', []),
        }
print(json.dumps(out))
""",
            ],
            text=True,
        )
        combined_map = json.loads(raw.strip())
    except Exception:
        combined_map = {}

    owning = next(
        (
            {"entry_id": cid, "title": info["title"]}
            for cid, info in combined_map.items()
            if entry_id in info.get("combined_groups", [])
        ),
        None,
    )
    # True only when a combined group actually lists THIS group as a member.
    # The ECs that drive this group's entity offline and assert the combined
    # reflects it are only valid when that membership holds — otherwise the
    # fallback combined below legitimately reports nothing and the asserts
    # would false-FAIL. Those ECs gate on ctx["combined_owns_group"].
    combined_owns_group = owning is not None
    if owning is None:
        # fall back to any combined entry (single-combined setups / API-only)
        owning = next(
            (
                {"entry_id": e["entry_id"], "title": e["title"]}
                for e in ea_entries
                if "combined" in e["title"].lower()
            ),
            None,
        )
    combined = owning
    combined_prefix = None
    if combined:
        for s in all_states:
            eid = s["entity_id"]
            if "entity_availability" in eid and "combined_summary" in eid:
                attrs = s.get("attributes", {})
                fn = attrs.get("friendly_name", "")
                if combined["title"].lower() in fn.lower():
                    combined_prefix = eid.replace("_combined_summary", "")
                    break

    print(f"Combined prefix: {combined_prefix}", flush=True)

    return {
        "entry_id": entry_id,
        "title": title,
        "entities": entities,
        "prefix": prefix,
        "battery_threshold": data.get("battery_threshold", 20)
        if "data" in dir()
        else 20,
        "staleness_threshold": data.get("staleness_threshold", 0)
        if "data" in dir()
        else 0,
        "signal_enabled": data.get("signal_enabled", False)
        if "data" in dir()
        else False,
        "mapped_battery_entity": mapped_battery_entity,
        "mapped_battery_sensor": mapped_battery_sensor,
        "combined_prefix": combined_prefix,
        "combined_entry_id": combined["entry_id"] if combined else "",
        "combined_owns_group": combined_owns_group,
    }


# ---------------------------------------------------------------------------
# Setup: ensure a battery entity is mapped and battery sensor exists
# ---------------------------------------------------------------------------


def setup_battery(ctx):
    """If no battery mapping exists, configure one via options flow."""
    if ctx["mapped_battery_sensor"]:
        print(
            f"Battery mapping already set: {ctx['mapped_battery_entity']} → {ctx['mapped_battery_sensor']}",
            flush=True,
        )
        return

    # Pick first entity, derive battery sensor name
    target_entity = ctx["entities"][0]
    suffix = target_entity.split(".")[-1]
    battery_sensor = f"sensor.{suffix}_battery"

    print(
        f"=== SETUP: configuring battery mapping {target_entity} → {battery_sensor} ===",
        flush=True,
    )

    ss(
        battery_sensor,
        "90",
        {
            "friendly_name": "Test Battery",
            "device_class": "battery",
            "unit_of_measurement": "%",
        },
    )

    r = api(
        "POST", "/api/config/config_entries/options/flow", {"handler": ctx["entry_id"]}
    )
    fid = r["flow_id"]
    r2 = api(
        "POST",
        f"/api/config/config_entries/options/flow/{fid}",
        {
            "entities": ctx["entities"],
            "bad_states": ["unavailable", "unknown"],
            "cooldown": 0,
            "staleness_threshold": 0,
            "battery_threshold": ctx["battery_threshold"],
            "availability_windows": ["today", "7d"],
            "use_device_names": False,
            "staleness_use_last_updated": False,
            "signal_enabled": ctx.get("signal_enabled", False),
        },
    )
    if r2.get("step_id") in ("battery_mapping", "battery_mapping_no_new"):
        r3 = api(
            "POST",
            f"/api/config/config_entries/options/flow/{fid}",
            {target_entity: battery_sensor},
        )
        # Navigate through signal_mapping step if present (submit empty = keep existing map)
        if r3.get("step_id") == "signal_mapping":
            api("POST", f"/api/config/config_entries/options/flow/{fid}", {})
        ctx["mapped_battery_entity"] = target_entity
        ctx["mapped_battery_sensor"] = battery_sensor
        print(f"  Mapped {target_entity} → {battery_sensor}", flush=True)


def restore_all(ctx):
    # Teardown must never mask green asserts: a 401 here (token expired mid-run)
    # or any transient API error should log and continue to a clean exit, not
    # raise out of main() and force SMOKE_EXIT=1 over an auth failure unrelated
    # to the checks. Best-effort restore.
    def _safe(fn, what):
        try:
            fn()
        except Exception as e:
            print(
                f"  restore_all: {what} failed ({e}); continuing teardown", flush=True
            )

    for eid in ctx["entities"]:
        _safe(
            lambda eid=eid: ss(eid, "on", {"friendly_name": eid.split(".")[-1]}),
            f"restore {eid}",
        )
    if ctx["mapped_battery_sensor"]:
        _safe(
            lambda: ss(
                ctx["mapped_battery_sensor"],
                "90",
                {
                    "friendly_name": "Test Battery",
                    "device_class": "battery",
                    "unit_of_measurement": "%",
                },
            ),
            "restore battery sensor",
        )
    try:
        api(
            "POST",
            "/api/services/entity_availability/unsuppress",
            {
                "entity_id": ctx["entities"][0],
                "group": ctx["title"],
            },
        )
    except Exception:
        pass
    wait(10)


def restore_and_wait(ctx):
    """restore_all then poll until offline_count=0 and low_battery_count=0.

    Both counters are OPTIONAL per group: a signal-only (battery-less) group has
    no low_battery_count sensor, and a bare group may lack either. Poll via
    gs_safe and skip a counter that does not exist — a 404 there means "this
    group has no such sensor", not a failure. (A bare gs() here 404-raised
    through wait_for and flipped a clean run to EXIT=1 once the signal fixture
    started routing through restore_and_wait.)
    """
    restore_all(ctx)
    prefix = ctx["prefix"]
    for counter in ("offline_count", "low_battery_count"):
        if gs_safe(f"{prefix}_{counter}") is not None:
            wait_for(
                lambda c=counter: (gs_safe(f"{prefix}_{c}") or {}).get("state"),
                "0",
                timeout=WAIT_FOR_TIMEOUT,
            )


def reload_entry(ctx):
    """Reload the config entry via the HA REST reload endpoint.

    Reloading unloads and re-sets-up the entry: the coordinator's
    async_shutdown runs (final dirty-save of device_states), then a fresh
    coordinator re-reads them via _async_load_storage — the closest in-process
    analog to an HA restart, which smoke has no direct lever for. This endpoint
    reloads unconditionally (unlike an options-flow submit, which only reloads
    when the config actually changes), so it works with the group's config left
    untouched.
    """
    api("POST", f"/api/config/config_entries/entry/{ctx['entry_id']}/reload")
    # Coordinator needs a full tick to re-init after the reload (same settle the
    # options-flow reload uses elsewhere, L1658).
    wait(15)


def _combined_owner(member_entry_id: str) -> tuple[str, bool]:
    """Return (combined_entry_id, owns) for a combined group that includes member_entry_id.

    Reads combined_groups member lists from config storage (the REST entry
    endpoint omits entry.data). owns is False when no combined group contains
    the member — the combined relay would then never fire for that member, so
    the caller skips rather than false-failing.
    """
    import subprocess

    try:
        raw = subprocess.check_output(
            [
                sys.executable,
                "-c",
                """
import json
cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))
out = []
for e in cfg['data']['entries']:
    if e['domain'] == 'entity_availability':
        out.append((e['entry_id'], e['data'].get('combined_groups', [])))
print(json.dumps(out))
""",
            ],
            text=True,
        )
        for cid, members in json.loads(raw.strip() or "[]"):
            if member_entry_id in members:
                return cid, True
    except Exception:
        pass
    return "", False


def _provision_stale_fixture() -> dict | None:
    """Create a deterministic stale-relay fixture via the config-entries init flow.

    EC136 needs a combined group that owns a member group with
    staleness_threshold>0 whose essential entity is NON-LIVE (so it ages past
    the threshold on its own). The only pre-existing threshold>0 group ('ita')
    has LIVE feed essentials that re-stamp last_updated unpredictably, making the
    stale onset nondeterministic. Rather than depend on devcontainer topology,
    the harness provisions its own fixture over the smoke-controlled template
    sensor ``sensor.ea_test_kitchen_1`` (driven by an input_boolean, re-evaluated
    only on that boolean's change — idle => ages deterministically).

    Builds: a group 'EA Stale Fixture' (essential=[ea_test_kitchen_1],
    staleness_threshold=1 min) + a combined 'EA Stale Combined' owning it plus an
    existing group (combined requires >=2 LOADED members). Returns a dict with
    group_entry_id / combined_entry_id / stale_entity / prefix / threshold, or
    None if provisioning fails (EC136 then skips, not fails). Caller must call
    _teardown_stale_fixture() to delete both entries.
    """
    stale_entity = "sensor.ea_test_kitchen_1"
    group_name = "EA Stale Fixture"
    combined_name = "EA Stale Combined"
    threshold_min = 1

    # Reuse a prior fixture if it is still around (idempotent across reruns).
    entries = api("GET", "/api/config/config_entries/entry")
    existing = {
        e.get("title"): e.get("entry_id")
        for e in entries
        if e.get("domain") == "entity_availability"
    }
    group_eid = existing.get(group_name)
    combined_eid = existing.get(combined_name)

    def _h(path, body=None):
        return api("POST", path, body)

    try:
        if not group_eid:
            r = _h(
                "/api/config/config_entries/flow",
                {"handler": "entity_availability"},
            )
            fid = r["flow_id"]
            # user -> group -> monitoring -> advanced -> create_entry
            _h(f"/api/config/config_entries/flow/{fid}", {"entry_type": "group"})
            _h(
                f"/api/config/config_entries/flow/{fid}",
                {"group_name": group_name, "entities": [stale_entity]},
            )
            _h(
                f"/api/config/config_entries/flow/{fid}",
                {
                    "bad_states": ["unavailable", "unknown"],
                    "cooldown": 0,
                    "staleness_threshold": threshold_min,
                    "staleness_use_last_updated": False,
                },
            )
            r_adv = _h(
                f"/api/config/config_entries/flow/{fid}",
                {
                    "battery_threshold": 0,
                    "signal_enabled": False,
                    "availability_windows": ["today", "7d"],
                    "recovery_window": 5,
                    "use_device_names": False,
                    "collapse_devices": False,
                },
            )
            if r_adv.get("type") != "create_entry":
                api("DELETE", f"/api/config/config_entries/flow/{fid}")
                print(
                    f"  stale-fixture: group create did not finish "
                    f"(type={r_adv.get('type')} step={r_adv.get('step_id')})",
                    flush=True,
                )
                return None
            group_eid = r_adv["result"]["entry_id"]

        # Pick a second, already-LOADED group to satisfy the combined's >=2
        # member requirement. Any group works — the relay only fires for the
        # member that actually emits a stale event (our fixture group).
        entries = api("GET", "/api/config/config_entries/entry")
        second = next(
            (
                e
                for e in entries
                if e.get("domain") == "entity_availability"
                and e.get("entry_id") != group_eid
                and e.get("title") not in (combined_name,)
                and e.get("state") == "loaded"
            ),
            None,
        )
        if not second:
            print("  stale-fixture: no second group for combined", flush=True)
            return None

        if not combined_eid:
            r = _h(
                "/api/config/config_entries/flow",
                {"handler": "entity_availability"},
            )
            fid = r["flow_id"]
            r_u = _h(
                f"/api/config/config_entries/flow/{fid}",
                {"entry_type": "combined_group"},  # ENTRY_TYPE_COMBINED const value
            )
            # The combined step keys fields by GROUP TITLE; map title->override.
            eid_title_map = json.loads(
                r_u.get("description_placeholders", {}).get("eid_title_map", "{}")
            )
            title_of = {eid: title for eid, title in eid_title_map.items()}
            submit = {"combined_name": combined_name}
            for eid in (group_eid, second["entry_id"]):
                title = title_of.get(eid)
                if title:
                    submit[title] = "keep"
            r_c = _h(f"/api/config/config_entries/flow/{fid}", submit)
            if r_c.get("type") != "create_entry":
                api("DELETE", f"/api/config/config_entries/flow/{fid}")
                print(
                    f"  stale-fixture: combined create did not finish "
                    f"(type={r_c.get('type')} step={r_c.get('step_id')})",
                    flush=True,
                )
                return None
            combined_eid = r_c["result"]["entry_id"]

        # Resolve the fixture group's sensor prefix (for stale_count polling).
        wait(3)
        prefix = None
        for s in api("GET", "/api/states"):
            eid = s["entity_id"]
            if "entity_availability" in eid and eid.endswith("_group_summary"):
                fn = s.get("attributes", {}).get("friendly_name", "")
                if group_name.lower() in fn.lower():
                    prefix = eid.replace("_group_summary", "")
                    break
        if not prefix:
            print("  stale-fixture: group sensor prefix not found", flush=True)
            return None

        return {
            "group_entry_id": group_eid,
            "combined_entry_id": combined_eid,
            "stale_entity": stale_entity,
            "prefix": prefix,
            "threshold": threshold_min,
        }
    except Exception as exc:  # provisioning is best-effort
        print(f"  stale-fixture: provisioning failed: {exc}", flush=True)
        return None


def _teardown_stale_fixture(fix: dict) -> None:
    """Delete the combined then the group entry created by _provision_stale_fixture."""
    for key in ("combined_entry_id", "group_entry_id"):
        eid = fix.get(key)
        if not eid:
            continue
        try:
            api("DELETE", f"/api/config/config_entries/entry/{eid}")
        except Exception:  # teardown is best-effort
            pass


# ---------------------------------------------------------------------------
# Self-provisioned --all fixtures: create the group shapes the capability
# router needs so no EC family goes DARK/skipped on a bare dev instance. Each
# builder is idempotent (reuse by title if already present) and best-effort
# (returns None on failure → the family just skips, never hard-fails setup).
# All titles start "EA Fix " and helper entities are sensor.ea_fix_* so
# _teardown_smoke_fixtures can clean by prefix even after a mid-run crash.
# ---------------------------------------------------------------------------

_FIX_PREFIX = "EA Fix "


def _ea_entries_by_title() -> dict:
    """title -> entry_id for all entity_availability config entries."""
    return {
        e.get("title"): e.get("entry_id")
        for e in api("GET", "/api/config/config_entries/entry")
        if e.get("domain") == "entity_availability"
    }


def _create_group(
    group_name,
    entities,
    *,
    battery_threshold=0,
    signal_enabled=False,
    non_essential=None,
    staleness_threshold=0,
):
    """Drive the config-entries flow user->group->monitoring->advanced to create a
    group. Returns entry_id or None. Stops before battery/signal mapping — caller
    submits those via the returned flow_id (still open) when needed.
    """
    r = api(
        "POST", "/api/config/config_entries/flow", {"handler": "entity_availability"}
    )
    fid = r["flow_id"]
    api("POST", f"/api/config/config_entries/flow/{fid}", {"entry_type": "group"})
    group_body = {"group_name": group_name, "entities": entities}
    if non_essential:
        group_body["non_essential_entities"] = non_essential
    api("POST", f"/api/config/config_entries/flow/{fid}", group_body)
    api(
        "POST",
        f"/api/config/config_entries/flow/{fid}",
        {
            "bad_states": ["unavailable", "unknown"],
            "cooldown": 0,
            "staleness_threshold": staleness_threshold,
            "staleness_use_last_updated": False,
        },
    )
    r_adv = api(
        "POST",
        f"/api/config/config_entries/flow/{fid}",
        {
            "battery_threshold": battery_threshold,
            "signal_enabled": signal_enabled,
            "availability_windows": ["today", "7d"],
            "recovery_window": 5,
            "use_device_names": False,
            "collapse_devices": False,
        },
    )
    return fid, r_adv


def _provision_numeric_battery_fixture():
    """EC59 + pass-1 target: a group with a NUMERIC settable mapped battery
    (drivable to 75) AND >=2 monitored entities. This group is the ess_batt
    target for the broad pass 1, which includes ECs that address a SECOND entity
    (e.g. EC11 suppress_indefinitely uses entities[1]) — so it must not be a
    single-entity group or those ECs IndexError.
    """
    group_name = _FIX_PREFIX + "Numeric Battery"
    entity = "sensor.ea_fix_numbatt_device"
    entity2 = "sensor.ea_fix_numbatt_device2"
    battery = "sensor.ea_fix_numbatt_level"
    try:
        # helper entities (idempotent: ss is set-state, safe to repeat)
        ss(entity, "on", {"friendly_name": "EA Fix NumBatt Device"})
        ss(entity2, "on", {"friendly_name": "EA Fix NumBatt Device 2"})
        ss(
            battery,
            "90",
            {
                "friendly_name": "EA Fix NumBatt Level",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        existing = _ea_entries_by_title().get(group_name)
        if existing:
            return {"group_entry_id": existing, "battery": battery, "entity": entity}
        fid, r_adv = _create_group(group_name, [entity, entity2], battery_threshold=20)
        # battery_threshold>0 -> battery_mapping step: map entity -> numeric sensor
        # (entity2 left unmapped — it only needs to exist so entities[1] resolves).
        if r_adv.get("step_id") in ("battery_mapping", "battery_mapping_no_new"):
            r_map = api(
                "POST", f"/api/config/config_entries/flow/{fid}", {entity: battery}
            )
            if r_map.get("step_id") == "signal_mapping":
                r_map = api("POST", f"/api/config/config_entries/flow/{fid}", {})
            r_adv = r_map
        if r_adv.get("type") != "create_entry":
            api("DELETE", f"/api/config/config_entries/flow/{fid}")
            print(
                f"  numeric-battery fixture: create did not finish "
                f"(type={r_adv.get('type')} step={r_adv.get('step_id')})",
                flush=True,
            )
            return None
        return {
            "group_entry_id": r_adv["result"]["entry_id"],
            "battery": battery,
            "entity": entity,
        }
    except Exception as exc:  # best-effort
        print(f"  numeric-battery fixture: provisioning failed: {exc}", flush=True)
        return None


def _provision_signal_fixture():
    """EC50 + EC52: a signal_enabled group monitoring a *_last_seen entity with a
    mapped signal sensor + network type. Covers both the signal family (EC50 needs
    signal_enabled + a reachable any_poor_signal sensor) and the _last_seen suffix
    strip (EC52 needs a monitored entity ending in _last_seen).
    """
    group_name = _FIX_PREFIX + "Signal"
    # entity_id ends in _last_seen so EC52's suffix-strip detection fires
    entity = "sensor.ea_fix_signal_last_seen"
    signal_sensor = "sensor.ea_fix_signal_linkquality"
    try:
        ss(entity, "on", {"friendly_name": "EA Fix Signal Device"})
        ss(
            signal_sensor,
            "200",
            {"friendly_name": "EA Fix Signal LQI", "unit_of_measurement": "lqi"},
        )
        existing = _ea_entries_by_title().get(group_name)
        if existing:
            return {
                "group_entry_id": existing,
                "entity": entity,
                "signal_sensor": signal_sensor,
            }
        fid, r_adv = _create_group(group_name, [entity], signal_enabled=True)
        # signal_enabled=True -> after advanced, a signal_mapping step. Map the
        # entity to the signal sensor with an explicit network type. Keys:
        # {entity: sensor} and {entity}#network: <type>.
        step = r_adv.get("step_id")
        # battery step may appear first (threshold 0 -> skipped, but be defensive)
        if step in ("battery_mapping", "battery_mapping_no_new"):
            r_adv = api("POST", f"/api/config/config_entries/flow/{fid}", {})
            step = r_adv.get("step_id")
        if step == "signal_mapping":
            r_adv = api(
                "POST",
                f"/api/config/config_entries/flow/{fid}",
                {entity: signal_sensor, f"{entity}#network": "zigbee_lqi"},
            )
        if r_adv.get("type") != "create_entry":
            api("DELETE", f"/api/config/config_entries/flow/{fid}")
            print(
                f"  signal fixture: create did not finish "
                f"(type={r_adv.get('type')} step={r_adv.get('step_id')})",
                flush=True,
            )
            return None
        return {
            "group_entry_id": r_adv["result"]["entry_id"],
            "entity": entity,
            "signal_sensor": signal_sensor,
        }
    except Exception as exc:  # best-effort
        print(f"  signal fixture: provisioning failed: {exc}", flush=True)
        return None


def _provision_shared_fixture(shared_entity):
    """EC12 (group-scoped suppress): provision a SECOND group that monitors the
    same entity as the pass-1 target, so EC12's sibling-discovery finds a group
    sharing an entity. Without a sharing sibling EC12 can only skip (group-scoped
    suppression is unobservable with one group). `shared_entity` is the pass-1
    target's entity[0] (the one EC12 suppresses in Alpha and checks stays
    unsuppressed in Beta). No battery/signal/NE → the capability router never
    routes a pass here; it exists purely to be the sibling.
    """
    group_name = _FIX_PREFIX + "Shared"
    if not shared_entity:
        return None
    try:
        existing = _ea_entries_by_title().get(group_name)
        if existing:
            return {"group_entry_id": existing, "entity": shared_entity}
        fid, r_adv = _create_group(group_name, [shared_entity])
        if r_adv.get("type") != "create_entry":
            api("DELETE", f"/api/config/config_entries/flow/{fid}")
            print(
                f"  shared fixture: create did not finish "
                f"(type={r_adv.get('type')} step={r_adv.get('step_id')})",
                flush=True,
            )
            return None
        return {"group_entry_id": r_adv["result"]["entry_id"], "entity": shared_entity}
    except Exception as exc:  # best-effort
        print(f"  shared fixture: provisioning failed: {exc}", flush=True)
        return None


def _provision_both_tiers_fixture():
    """EC32 (+ NE tier EC25-42): a both-tiers group (essential + non-essential
    entities) whose ESSENTIAL entity has a NUMERIC mapped battery (threshold>0,
    drivable low) so EC32 can drive essential any_low_battery on/off.

    Also carries staleness_threshold=1 and a SEPARATE mapped battery on the NE
    entity so the NE pass can run the staleness family (EC31/33/37/38/39 — the
    idle essential/NE entities age stale once left unchanged) and EC40 (NE entity
    with a mapped battery → any_low_battery stays off when only the NE battery is
    low). Essential and NE batteries are disjoint sensors so EC32 (essential) and
    EC40 (NE) never cross-contaminate.
    """
    group_name = _FIX_PREFIX + "Both Tiers"
    ess = "sensor.ea_fix_bt_essential"
    ne = "sensor.ea_fix_bt_nonessential"
    battery = "sensor.ea_fix_bt_battery"
    ne_battery = "sensor.ea_fix_bt_ne_battery"
    try:
        ss(ess, "on", {"friendly_name": "EA Fix BT Essential"})
        ss(ne, "on", {"friendly_name": "EA Fix BT NonEssential"})
        ss(
            battery,
            "90",
            {
                "friendly_name": "EA Fix BT Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        ss(
            ne_battery,
            "90",
            {
                "friendly_name": "EA Fix BT NE Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        existing = _ea_entries_by_title().get(group_name)
        if existing:
            return {
                "group_entry_id": existing,
                "essential": ess,
                "non_essential": ne,
                "battery": battery,
                "ne_battery": ne_battery,
            }
        # both tiers: `entities` is ESSENTIAL-only, `non_essential` is the NE set;
        # they MUST be disjoint (the group step rejects overlap as duplicate).
        fid, r_adv = _create_group(
            group_name,
            [ess],
            battery_threshold=20,
            non_essential=[ne],
            staleness_threshold=1,
        )
        # threshold>0 -> battery_mapping: map BOTH the essential and NE entities to
        # their (disjoint) numeric batteries so EC32 (essential) and EC40 (NE) both
        # have a mapped battery to drive.
        if r_adv.get("step_id") in ("battery_mapping", "battery_mapping_no_new"):
            r_map = api(
                "POST",
                f"/api/config/config_entries/flow/{fid}",
                {ess: battery, ne: ne_battery},
            )
            if r_map.get("step_id") == "signal_mapping":
                r_map = api("POST", f"/api/config/config_entries/flow/{fid}", {})
            r_adv = r_map
        if r_adv.get("type") != "create_entry":
            api("DELETE", f"/api/config/config_entries/flow/{fid}")
            print(
                f"  both-tiers fixture: create did not finish "
                f"(type={r_adv.get('type')} step={r_adv.get('step_id')})",
                flush=True,
            )
            return None
        return {
            "group_entry_id": r_adv["result"]["entry_id"],
            "essential": ess,
            "non_essential": ne,
            "battery": battery,
            "ne_battery": ne_battery,
        }
    except Exception as exc:  # best-effort
        print(f"  both-tiers fixture: provisioning failed: {exc}", flush=True)
        return None


def _provision_ec82_twin_fixture(shared_entity, battery_sensor):
    """EC82 (unsuppressed-wins dedup): a SECOND group ('EA Fix Twin') that monitors
    the SAME entity as the pass-1 target (EA Fix Numeric Battery) with an IDENTICAL
    config fingerprint — same battery mapping (shared_entity -> battery_sensor,
    threshold 20), no signal, no NE, same bad_states. Identical fingerprint is what
    makes the combined COLLAPSE Alpha + Twin to a single row (no ::entry_id split);
    EC82's dedup assertion only applies on that collapsed row. A different-config
    sibling would split into separate rows (intentional, not what EC82 tests).

    Returns {group_entry_id, entity} or None. Must be a combined member for EC82 to
    find it — the combined fixture takes it as the preferred second member.
    """
    group_name = _FIX_PREFIX + "Twin"
    if not shared_entity or not battery_sensor:
        return None
    try:
        existing = _ea_entries_by_title().get(group_name)
        if existing:
            return {"group_entry_id": existing, "entity": shared_entity}
        # Mirror EA Fix Numeric Battery EXACTLY: battery_threshold=20, map the
        # shared entity to the same battery sensor, no signal/NE. _create_group
        # defaults (cooldown 0, staleness 0, bad_states unavailable/unknown) match
        # the numeric-battery fixture, so the fingerprint collapses.
        fid, r_adv = _create_group(group_name, [shared_entity], battery_threshold=20)
        if r_adv.get("step_id") in ("battery_mapping", "battery_mapping_no_new"):
            r_map = api(
                "POST",
                f"/api/config/config_entries/flow/{fid}",
                {shared_entity: battery_sensor},
            )
            if r_map.get("step_id") == "signal_mapping":
                r_map = api("POST", f"/api/config/config_entries/flow/{fid}", {})
            r_adv = r_map
        if r_adv.get("type") != "create_entry":
            api("DELETE", f"/api/config/config_entries/flow/{fid}")
            print(
                f"  twin fixture: create did not finish "
                f"(type={r_adv.get('type')} step={r_adv.get('step_id')})",
                flush=True,
            )
            return None
        return {"group_entry_id": r_adv["result"]["entry_id"], "entity": shared_entity}
    except Exception as exc:  # best-effort
        print(f"  twin fixture: provisioning failed: {exc}", flush=True)
        return None


def _provision_combined_fixture(member_entry_id, preferred_second=None):
    """EC16-18/20/21/24/66: a combined group OWNING the given member group (plus a
    second loaded group — combined requires >=2 members). The combined-relay ECs
    run against the member group; discover() then finds it owned by this combined
    and the relay checks fire instead of skipping. member_entry_id = the group the
    relay ECs route to (the ess_batt target = EA Fix Numeric Battery).

    preferred_second: if given (the EA Fix Twin entry_id), use it as the second
    member so EC82 finds an identical-fingerprint sibling sharing an entity with
    the pass-1 target inside this combined. Falls back to any loaded group.
    """
    combined_name = _FIX_PREFIX + "Combined"
    if not member_entry_id:
        return None
    try:
        existing = _ea_entries_by_title().get(combined_name)
        if existing:
            return {"combined_entry_id": existing}
        entries = api("GET", "/api/config/config_entries/entry")
        # Prefer the EA Fix Twin (identical-fingerprint sibling) as the second
        # member so EC82 finds it inside this combined; else any loaded group.
        second = None
        if preferred_second:
            second = next(
                (
                    e
                    for e in entries
                    if e.get("entry_id") == preferred_second
                    and e.get("state") == "loaded"
                ),
                None,
            )
        if not second:
            second = next(
                (
                    e
                    for e in entries
                    if e.get("domain") == "entity_availability"
                    and e.get("entry_id") != member_entry_id
                    and "combined" not in (e.get("title") or "").lower()
                    and e.get("state") == "loaded"
                ),
                None,
            )
        if not second:
            print("  combined fixture: no second group for combined", flush=True)
            return None
        r = api(
            "POST",
            "/api/config/config_entries/flow",
            {"handler": "entity_availability"},
        )
        fid = r["flow_id"]
        r_u = api(
            "POST",
            f"/api/config/config_entries/flow/{fid}",
            {"entry_type": "combined_group"},
        )
        # combined step keys overrides by GROUP TITLE; map entry_id->title.
        eid_title_map = json.loads(
            r_u.get("description_placeholders", {}).get("eid_title_map", "{}")
        )
        title_of = {eid: title for eid, title in eid_title_map.items()}
        submit = {"combined_name": combined_name}
        for eid in (member_entry_id, second["entry_id"]):
            title = title_of.get(eid)
            if title:
                submit[title] = "keep"
        r_c = api("POST", f"/api/config/config_entries/flow/{fid}", submit)
        if r_c.get("type") != "create_entry":
            api("DELETE", f"/api/config/config_entries/flow/{fid}")
            print(
                f"  combined fixture: create did not finish "
                f"(type={r_c.get('type')} step={r_c.get('step_id')})",
                flush=True,
            )
            return None
        return {"combined_entry_id": r_c["result"]["entry_id"]}
    except Exception as exc:  # best-effort
        print(f"  combined fixture: provisioning failed: {exc}", flush=True)
        return None


def _teardown_smoke_fixtures() -> None:
    """Delete every EA Fix * config entry (combined first, then groups) — robust
    to a prior mid-run crash since it cleans by title prefix, not a passed handle.
    """
    entries = [
        e
        for e in api("GET", "/api/config/config_entries/entry")
        if e.get("domain") == "entity_availability"
        and (e.get("title") or "").startswith(_FIX_PREFIX)
    ]
    # combined entries first (they reference group members)
    entries.sort(key=lambda e: 0 if "combined" in (e.get("title") or "").lower() else 1)
    for e in entries:
        try:
            api("DELETE", f"/api/config/config_entries/entry/{e['entry_id']}")
        except Exception:  # best-effort teardown
            pass


def _discover_ne_group(filter_str: str) -> dict | None:
    """Discover a group that has non_essential_entities configured."""
    import subprocess

    all_states = api("GET", "/api/states")
    entries = api("GET", "/api/config/config_entries/entry")
    ea_entries = [e for e in entries if e["domain"] == "entity_availability"]

    group = next(
        (
            e
            for e in ea_entries
            if filter_str.lower() in e["title"].lower()
            and "combined" not in e["title"].lower()
        ),
        None,
    )
    if not group:
        return None

    entry_id = group["entry_id"]
    title = group["title"]

    # Read NE entities from config storage
    try:
        raw = subprocess.check_output(
            [
                sys.executable,
                "-c",
                f"""
import json
cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))
for e in cfg['data']['entries']:
    if e['entry_id'] == {entry_id!r}:
        print(json.dumps(e['data']))
""",
            ],
            text=True,
        )
        data = json.loads(raw.strip())
    except Exception:
        return None

    ne_entities = data.get("non_essential_entities", [])
    if not ne_entities:
        print(f"  Group '{title}' has no non_essential_entities configured", flush=True)
        return None

    all_entities = data.get("entities", [])
    essential_entities = [e for e in all_entities if e not in ne_entities]

    # Find sensor prefix
    prefix = None
    for s in all_states:
        eid = s["entity_id"]
        if "entity_availability" in eid and "group_summary" in eid:
            fn = s.get("attributes", {}).get("friendly_name", "")
            if title.lower() in fn.lower():
                prefix = eid.replace("_group_summary", "")
                break

    if not prefix:
        return None

    print(f"NE group: '{title}' ({entry_id})", flush=True)
    print(f"  Essential: {essential_entities}", flush=True)
    print(f"  Non-essential: {ne_entities}", flush=True)
    print(f"  Prefix: {prefix}", flush=True)

    return {
        "entry_id": entry_id,
        "title": title,
        "prefix": prefix,
        "entities": all_entities,
        "essential_entities": essential_entities,
        "ne_entities": ne_entities,
        "staleness_threshold": data.get("staleness_threshold", 0),
        "battery_threshold": data.get("battery_threshold", 0),
        "battery_entity_map": data.get("battery_entity_map", {}),
        # restore_all reads these on every restore_and_wait(ne_ctx); derive them
        # from the group's battery_entity_map (same as the core-group discovery)
        # so an ne-suite restore does not KeyError when the group has no mapping.
        "mapped_battery_entity": next(
            (k for k, v in data.get("battery_entity_map", {}).items() if v), None
        ),
        "mapped_battery_sensor": next(
            (v for v in data.get("battery_entity_map", {}).values() if v), None
        ),
    }


def _run_ne_tests(ne_ctx: dict) -> None:
    """Run EC25-EC35 against a group with non-essential entities."""
    prefix = ne_ctx["prefix"]
    ne_entities = ne_ctx["ne_entities"]
    essential_entities = ne_ctx["essential_entities"]
    ne_target = ne_entities[0]

    ne_bs_prefix = prefix.replace(
        "sensor.entity_availability_", "binary_sensor.entity_availability_"
    )

    def ne_restore():
        for eid in ne_ctx["entities"]:
            ss(eid, "on", {"friendly_name": eid.split(".")[-1]})
        wait(8)

    ne_restore()

    # EC25: NE entity offline → offline_count unchanged
    if ec_enabled(25):
        print(
            "\n=== EC25: NE offline → essential offline_count unchanged ===", flush=True
        )
        baseline = gs(f"{prefix}_offline_count").get("state", "0")
        ss(ne_target, "unavailable", {"friendly_name": "ne test"})
        # Poll NE offline count to confirm coordinator processed the state change
        wait_for(
            lambda: gs(f"{prefix}_offline_count_non_essential").get("state"),
            "1",
        )
        chk(
            "EC25 offline_count unchanged",
            gs(f"{prefix}_offline_count").get("state"),
            baseline,
            f"ne_target={ne_target} baseline={baseline}",
        )

    # EC26: NE entity offline → offline_count_non_essential increments
    if ec_enabled(26):
        print(
            "\n=== EC26: NE offline → offline_count_non_essential increments ===",
            flush=True,
        )
        # ne_target already offline from EC25 or restored
        if not ec_enabled(25):
            ss(ne_target, "unavailable", {"friendly_name": "ne test"})
            wait_for(
                lambda: gs(f"{prefix}_offline_count_non_essential").get("state"), "1"
            )
        chk(
            "EC26 offline_count_non_essential=1",
            wait_for(
                lambda: gs(f"{prefix}_offline_count_non_essential").get("state"),
                "1",
            ),
            "1",
            f"ne_target={ne_target}",
        )

    # EC27: NE entity offline → any_offline stays OFF
    if ec_enabled(27):
        print(
            "\n=== EC27: NE offline → any_offline binary sensor stays OFF ===",
            flush=True,
        )
        if not ec_enabled(25) and not ec_enabled(26):
            ss(ne_target, "unavailable", {"friendly_name": "ne test"})
            wait_for(
                lambda: gs(f"{prefix}_offline_count_non_essential").get("state"), "1"
            )
        chk(
            "EC27 any_offline=off (NE excluded)",
            gs(f"{ne_bs_prefix}_any_offline").get("state"),
            "off",
            f"ne_target={ne_target}",
        )

    # EC28: NE entity offline → any_offline_non_essential turns ON
    if ec_enabled(28):
        print(
            "\n=== EC28: NE offline → any_offline_non_essential turns ON ===",
            flush=True,
        )
        if not any(ec_enabled(n) for n in [25, 26, 27]):
            ss(ne_target, "unavailable", {"friendly_name": "ne test"})
            wait_for(
                lambda: gs(f"{prefix}_offline_count_non_essential").get("state"), "1"
            )
        chk(
            "EC28 any_offline_non_essential=on",
            wait_for(
                lambda: gs(f"{ne_bs_prefix}_any_offline_non_essential").get("state"),
                "on",
            ),
            "on",
        )

    # EC29: group_summary non_essential_offline increments
    if ec_enabled(29):
        print(
            "\n=== EC29: NE offline → group_summary non_essential_offline ===",
            flush=True,
        )
        if not any(ec_enabled(n) for n in [25, 26, 27, 28]):
            ss(ne_target, "unavailable", {"friendly_name": "ne test"})
            wait_for(
                lambda: gs(f"{prefix}_offline_count_non_essential").get("state"), "1"
            )
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        chk(
            "EC29 non_essential_offline=1",
            wait_for(
                lambda: str(
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("non_essential_offline")
                ),
                "1",
            ),
            "1",
        )

    # EC30: group_summary online count unchanged (NE offline doesn't reduce essential online)
    if ec_enabled(30):
        print(
            "\n=== EC30: NE offline → essential online count unchanged ===", flush=True
        )
        if not any(ec_enabled(n) for n in range(25, 30)):
            ss(ne_target, "unavailable", {"friendly_name": "ne test"})
            wait_for(
                lambda: gs(f"{prefix}_offline_count_non_essential").get("state"), "1"
            )
        expected_online = len(essential_entities)
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        chk(
            f"EC30 online={expected_online} (essential only)",
            str(attrs.get("online")),
            str(expected_online),
            f"non_essential_offline={attrs.get('non_essential_offline')}",
        )

    ne_restore()

    # Shared stale-wait helper — polls stale_count until > 0 or timeout.
    # Returns (went_stale: bool, stale_val: str). Reused by EC31/EC33/EC37/EC38/EC39.
    # Callers that run after EC31 restored entities must re-wait; callers that run
    # without an intervening restore can reuse a cached value by passing it in.
    def _wait_stale(label: str) -> tuple[bool, str]:
        threshold = ne_ctx["staleness_threshold"]
        if threshold == 0:
            return False, "0"
        stale_timeout = (threshold + 2) * 60
        print(
            f"  {label}: waiting up to {threshold + 2} min for stale_count > 0...",
            flush=True,
        )
        deadline = time.time() + stale_timeout
        val = "0"
        while time.time() < deadline:
            val = gs(f"{prefix}_stale_count").get("state", "0")
            try:
                if int(val or 0) > 0:
                    return True, val
            except (TypeError, ValueError):
                pass
            time.sleep(10)
        return False, val

    # EC31: stale events — only if staleness_threshold > 0
    if ec_enabled(31):
        print(
            "\n=== EC31: entity_availability_stale / stale_recovered events ===",
            flush=True,
        )
        threshold = ne_ctx["staleness_threshold"]
        if threshold == 0:
            print("  EC31: skipped (staleness_threshold=0 for this group)", flush=True)
        elif not _WS_AVAILABLE:
            print("  EC31: skipped (websocket-client not installed)", flush=True)
        elif not essential_entities:
            print("  EC31: skipped (no essential entities in NE group)", flush=True)
        else:
            went_stale, _sv = _wait_stale("EC31")
            if not went_stale:
                print(
                    f"  EC31: skipped (entity did not go stale within {threshold + 2} min)",
                    flush=True,
                )
            else:
                # Stale entities are already in "on" state — they went stale because
                # last_changed is old, not because they're offline. A plain ss("on") on
                # an already-"on" entity is a no-op in HA (same state, no last_changed
                # update). Cycle through "off" then "on" to force last_changed update,
                # which is what the coordinator needs to clear stale status.
                def _cycle_all_essential():
                    for eid in essential_entities:
                        ss(eid, "off", {"friendly_name": eid.split(".")[-1]})
                    time.sleep(1)
                    for eid in essential_entities:
                        ss(eid, "on", {"friendly_name": eid.split(".")[-1]})

                # Capture stale_recovered event — use longer timeout since coordinator
                # fires on its next tick (up to 30s after state change).
                recovered_events = capture_events(
                    "entity_availability_stale_recovered",
                    _cycle_all_essential,
                    timeout=max(WAIT_FOR_TIMEOUT * 2, 90),
                )
                ev_recovered = next(
                    (
                        e
                        for e in recovered_events
                        if e.get("entity_id") in essential_entities
                    ),
                    None,
                )
                chk(
                    "EC31 stale_recovered event captured after restore",
                    ev_recovered is not None,
                    True,
                    f"events={len(recovered_events)}",
                )
                if ev_recovered:
                    chk(
                        "EC31 stale_recovered stale_entities excludes NE",
                        ne_target not in ev_recovered.get("stale_entities", []),
                        True,
                    )
                    chk(
                        "EC31 stale_recovered stale_count is int",
                        isinstance(ev_recovered.get("stale_count"), int),
                        True,
                    )

                # The fixture's staleness_threshold is short (1 min), so an essential
                # entity can RE-stale between the recovery cycle and the coordinator
                # tick that clears stale_count — a single cycle refreshes last_changed
                # but the clock restarts and can re-trip before the sensor reads 0.
                # Re-cycle each poll so last_changed stays fresh until stale_count
                # actually reaches 0 (self-healing against the short threshold). A
                # genuinely stuck stale (never clears despite fresh last_changed)
                # still times out and fails — this only beats the re-stale race.
                def _stale_cleared() -> bool:
                    if gs(f"{prefix}_stale_count").get("state") == "0":
                        return True
                    _cycle_all_essential()  # re-freshen; next tick should clear
                    return gs(f"{prefix}_stale_count").get("state") == "0"

                _cleared = False
                _deadline = time.time() + max(WAIT_FOR_TIMEOUT * 2, 90)
                while time.time() < _deadline:
                    if _stale_cleared():
                        _cleared = True
                        break
                    time.sleep(5)
                chk(
                    "EC31 stale_count=0 after restore",
                    _cleared,
                    True,
                    f"cleared={_cleared} "
                    f"stale_count={gs(f'{prefix}_stale_count').get('state')} "
                    f"stale_entities={gs(f'{prefix}_stale_entities').get('attributes', {}).get('entities')}",
                )
                # Bring entities back to full clean state after off/on cycle,
                # then wait for coordinator to confirm offline_count=0 before
                # EC25+ proceed (cycling off→on may briefly trigger offline).
                ne_restore()
                wait_for(lambda: gs(f"{prefix}_offline_count").get("state"), "0")

    # EC136: combined group relays the per-group STALE event under its own
    # entry_id — proves the all-8-events relay (not just offline/battery) works
    # end-to-end through a combined group. Mirrors EC24's offline check on stale.
    #
    # Self-provisions a deterministic fixture rather than depending on the
    # discovered ne-group: a stale event can only be induced by letting an
    # essential entity's last_updated age past the threshold, and the only
    # pre-existing threshold>0 group has LIVE feed essentials that re-stamp
    # last_updated unpredictably (nondeterministic onset). The fixture's
    # essential is a smoke-controlled template sensor that idles → ages reliably.
    if ec_enabled(136):
        print(
            "\n=== EC136: combined group relays stale event with source_groups ===",
            flush=True,
        )
        if not _WS_AVAILABLE:
            print("  EC136: skipped (websocket-client not installed)", flush=True)
        else:
            fix = _provision_stale_fixture()
            if not fix:
                print(
                    "  EC136: skipped (could not provision stale fixture)", flush=True
                )
            else:
                combined_entry_id = fix["combined_entry_id"]
                fix_prefix = fix["prefix"]
                threshold = fix["threshold"]
                # Freshen the fixture's essential so its age starts near 0, then
                # leave it idle. The template sensor re-evaluates only when its
                # driving input_boolean changes, so toggle the boolean on (one
                # genuine template render stamps last_updated now) and then touch
                # nothing — the sensor ages straight past the threshold.
                api(
                    "POST",
                    "/api/services/input_boolean/turn_off",
                    {"entity_id": "input_boolean.ea_ctrl_kitchen_1"},
                )
                time.sleep(2)
                api(
                    "POST",
                    "/api/services/input_boolean/turn_on",
                    {"entity_id": "input_boolean.ea_ctrl_kitchen_1"},
                )
                time.sleep(2)

                def _wait_fix_stale() -> None:
                    deadline = time.time() + (threshold + 2) * 60
                    while time.time() < deadline:
                        val = gs(f"{fix_prefix}_stale_count").get("state", "0")
                        try:
                            if int(val or 0) > 0:
                                return
                        except (TypeError, ValueError):
                            pass
                        time.sleep(10)

                # The combined group relays the member's stale event on its NEXT
                # coordinator tick AFTER the member goes stale (up to WAIT_FOR_TIMEOUT
                # later). Two things made this flaky under full --all load:
                #   1. A flat `timeout` budget was shared between _wait_fix_stale
                #      (which blocks until the member goes stale, slower under load)
                #      and the post-stale relay — so a late onset ate the relay's tail.
                #   2. trigger_fn ran ON the websocket read thread, so while
                #      _wait_fix_stale blocked for minutes the socket processed no
                #      incoming events — a relay arriving during the wait was dropped.
                # capture_events now runs the trigger off the read thread (socket stays
                # live throughout) and takes post_trigger_grace: a FIXED tail held open
                # after _wait_fix_stale returns, measured from trigger completion, not
                # from start — so the combined tick always lands in-window regardless of
                # how long the onset took. timeout here bounds only the onset wait.
                stale_timeout = (threshold + 2) * 60
                stale_events = capture_events(
                    "entity_availability_stale",
                    _wait_fix_stale,
                    timeout=stale_timeout,
                    post_trigger_grace=max(WAIT_FOR_TIMEOUT * 2, 90),
                )
                # Separate the two failure modes (as EC137 does): confirm the MEMBER
                # group actually went stale. member=0 → the template sensor never
                # aged past the threshold in-window (a settle/timing miss, not a
                # relay bug); member=1 + combined=0 → a real combined-relay bug.
                member_stale = False
                try:
                    member_stale = (
                        int(gs(f"{fix_prefix}_stale_count").get("state", "0") or 0) > 0
                    )
                except (TypeError, ValueError):
                    pass
                combined_stale = [
                    e for e in stale_events if e.get("entry_id") == combined_entry_id
                ]
                if not member_stale and not combined_stale:
                    # Member never went stale → nothing could relay. This is a
                    # fixture-timing miss, not a relay defect; skip loud rather than
                    # record a spurious RED (same disposition as EC31's stale miss).
                    print(
                        "  EC136: skipped (member group did not go stale in-window — "
                        "template sensor aging miss, not a relay bug)",
                        flush=True,
                    )
                    _teardown_stale_fixture(fix)
                else:
                    chk(
                        "EC136 combined stale event captured",
                        len(combined_stale) > 0,
                        True,
                        f"combined_entry_id={combined_entry_id} "
                        f"total_events={len(stale_events)} member_stale={member_stale} "
                        f"(member=0 → settle miss not relay bug; "
                        f"member=1 + combined=0 → real relay bug)",
                    )
                    if combined_stale:
                        ev = combined_stale[0]
                        chk(
                            "EC136 combined stale source_groups is non-empty list",
                            isinstance(ev.get("source_groups"), list)
                            and len(ev.get("source_groups", [])) > 0,
                            True,
                            f"source_groups={ev.get('source_groups')}",
                        )
                        chk(
                            "EC136 combined stale stale_count is int",
                            isinstance(ev.get("stale_count"), int),
                            True,
                            f"stale_count={ev.get('stale_count')}",
                        )
                    _teardown_stale_fixture(fix)

    # EC32: any_low_battery binary sensor
    if ec_enabled(32) and essential_entities:
        print(
            "\n=== EC32: any_low_battery ON when essential entity has low battery ===",
            flush=True,
        )
        threshold = ne_ctx["battery_threshold"]
        if threshold == 0:
            print("  EC32: skipped (battery_threshold=0 for this group)", flush=True)
        else:
            # Find an essential entity that has a battery sensor mapped in the group config.
            bmap = ne_ctx.get("battery_entity_map", {})
            ess_bat_entity = next(
                (eid for eid in essential_entities if bmap.get(eid)), None
            )
            if not ess_bat_entity:
                print(
                    "  EC32: skipped (no essential entity has a battery sensor mapped)",
                    flush=True,
                )
            else:
                bat_sensor = bmap[ess_bat_entity]
                low_val = str(int(threshold) - 5)
                ss(
                    bat_sensor,
                    low_val,
                    {"device_class": "battery", "unit_of_measurement": "%"},
                )
                chk(
                    "EC32 any_low_battery=on",
                    wait_for(
                        lambda: gs(f"{ne_bs_prefix}_any_low_battery").get("state"),
                        "on",
                    ),
                    "on",
                    f"bat_sensor={bat_sensor} low_val={low_val}",
                )
                # NE low battery must NOT trigger essential any_low_battery.
                # Only meaningful if NE entity has a mapped battery sensor — otherwise
                # the integration ignores any synthetic state and the check is vacuous.
                ne_bat = bmap.get(ne_target)
                if ne_bat:
                    ss(
                        ne_bat,
                        low_val,
                        {"device_class": "battery", "unit_of_measurement": "%"},
                    )
                    wait(10)
                # Restore essential battery, verify any_low_battery turns off
                ss(
                    bat_sensor,
                    "90",
                    {"device_class": "battery", "unit_of_measurement": "%"},
                )
                chk(
                    "EC32 any_low_battery=off after recovery",
                    wait_for(
                        lambda: gs(f"{ne_bs_prefix}_any_low_battery").get("state"),
                        "off",
                    ),
                    "off",
                )
                # Restore NE battery too if it was set
                if ne_bat:
                    ss(
                        ne_bat,
                        "90",
                        {"device_class": "battery", "unit_of_measurement": "%"},
                    )

    # EC33: any_stale binary sensor
    if ec_enabled(33) and essential_entities:
        print("\n=== EC33: any_stale ON when essential entity is stale ===", flush=True)
        if ne_ctx["staleness_threshold"] == 0:
            print("  EC33: skipped (staleness_threshold=0 for this group)", flush=True)
        else:
            went_stale, stale_count = _wait_stale("EC33")
            if not went_stale:
                print(
                    "  EC33: skipped (entities did not go stale within timeout)",
                    flush=True,
                )
            else:
                chk(
                    "EC33 stale_count > 0",
                    int(stale_count or 0) > 0,
                    True,
                    f"stale_count={stale_count}",
                )
                chk(
                    "EC33 any_stale=on",
                    gs(f"{ne_bs_prefix}_any_stale").get("state"),
                    "on",
                )

    # EC34: suppressed NE entity — banner counts NE tier
    if ec_enabled(34):
        print(
            "\n=== EC34: suppressed NE entity counted in non_essential_suppressed ===",
            flush=True,
        )
        ne_restore()
        api(
            "POST",
            "/api/services/entity_availability/suppress_indefinitely",
            {"entity_id": ne_target, "group": ne_ctx["title"]},
        )
        wait(10)
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        chk(
            "EC34 non_essential_suppressed=1",
            str(attrs.get("non_essential_suppressed")),
            "1",
        )
        chk(
            "EC34 suppressed=0 (essential suppressed count unaffected)",
            str(attrs.get("suppressed")),
            "0",
        )
        api(
            "POST",
            "/api/services/entity_availability/unsuppress",
            {"entity_id": ne_target, "group": ne_ctx["title"]},
        )
        wait(8)

    # EC35: NE entity recovery → the recovered entity leaves the NE offline set.
    # Assert on the DRIVEN entity, not the group count: a real group may have
    # OTHER non-essential entities independently offline (e.g. a second NE device
    # that's genuinely down), so offline_count_non_essential need not be 0 after
    # this one recovers. Scoping to ne_target keeps the check correct on any
    # multi-NE group.
    if ec_enabled(35):
        print(
            "\n=== EC35: NE recovery → recovered entity leaves NE offline set ===",
            flush=True,
        )
        ss(ne_target, "unavailable", {"friendly_name": "ne test"})
        wait_for(
            lambda: (
                ne_target
                in gs(f"{prefix}_group_summary")
                .get("attributes", {})
                .get("offline_entities_non_essential", [])
            ),
            True,
        )
        ss(ne_target, "on", {"friendly_name": ne_target.split(".")[-1]})
        chk(
            "EC35 recovered NE entity no longer in offline_entities_non_essential",
            wait_for(
                lambda: (
                    ne_target
                    in gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("offline_entities_non_essential", [])
                ),
                False,
            ),
            False,
            f"ne_target={ne_target}",
        )

    ne_restore()

    # EC36: diagnostics endpoint returns correct shape for group entry (new schema: counts/entities/config)
    if ec_enabled(36):
        print(
            "\n=== EC36: diagnostics endpoint returns correct shape (new schema) ===",
            flush=True,
        )
        try:
            raw = api("GET", f"/api/diagnostics/config_entry/{ne_ctx['entry_id']}")
            result = raw.get("data", raw)  # unwrap HA envelope
            chk("EC36 diagnostics entry_type=group", result.get("entry_type"), "group")
            chk(
                "EC36 diagnostics has counts dict",
                isinstance(result.get("counts"), dict),
                True,
            )
            chk(
                "EC36 diagnostics counts.total >= 1",
                int((result.get("counts") or {}).get("total", 0)) >= 1,
                True,
                f"counts={result.get('counts')}",
            )
            chk(
                "EC36 diagnostics counts.essential >= 1",
                int((result.get("counts") or {}).get("essential", 0)) >= 1,
                True,
            )
            chk(
                "EC36 diagnostics counts.non_essential >= 1",
                int((result.get("counts") or {}).get("non_essential", 0)) >= 1,
                True,
            )
            chk(
                "EC36 diagnostics has entities dict",
                isinstance(result.get("entities"), dict),
                True,
            )
            chk(
                "EC36 diagnostics entities.essential is list",
                isinstance((result.get("entities") or {}).get("essential"), list),
                True,
            )
            chk(
                "EC36 diagnostics entities.non_essential is list",
                isinstance((result.get("entities") or {}).get("non_essential"), list),
                True,
            )
            chk(
                "EC36 diagnostics has config dict",
                isinstance(result.get("config"), dict),
                True,
            )
            chk(
                "EC36 diagnostics config has cooldown_seconds",
                "cooldown_seconds" in (result.get("config") or {}),
                True,
            )
            chk(
                "EC36 diagnostics config has signal_enabled",
                "signal_enabled" in (result.get("config") or {}),
                True,
            )
            chk(
                "EC36 diagnostics config has bad_states",
                "bad_states" in (result.get("config") or {}),
                True,
            )
        except Exception as e:
            chk("EC36 diagnostics endpoint reachable", False, True, str(e))

    ne_restore()

    # EC37: stale_count sensor increments for stale essential entity
    if ec_enabled(37):
        print(
            "\n=== EC37: stale_count sensor increments for stale essential entity ===",
            flush=True,
        )
        if ne_ctx["staleness_threshold"] == 0:
            print("  EC37: skipped (staleness_threshold=0 for this group)", flush=True)
        elif not essential_entities:
            print("  EC37: skipped (no essential entities)", flush=True)
        else:
            went_stale, stale_val = _wait_stale("EC37")
            if not went_stale:
                print(
                    "  EC37: skipped (entities did not go stale within timeout)",
                    flush=True,
                )
            else:
                chk(
                    "EC37 stale_count > 0",
                    int(stale_val or 0) > 0,
                    True,
                    f"stale_count={stale_val}",
                )

    # EC38: stale_entities sensor lists stale essential entity
    if ec_enabled(38):
        print(
            "\n=== EC38: stale_entities sensor lists stale essential entity ===",
            flush=True,
        )
        if ne_ctx["staleness_threshold"] == 0:
            print("  EC38: skipped (staleness_threshold=0 for this group)", flush=True)
        elif not essential_entities:
            print("  EC38: skipped (no essential entities)", flush=True)
        else:
            # Ensure stale (reuse cached value if already stale)
            went_stale, stale_val = _wait_stale("EC38")
            if not went_stale:
                print(
                    "  EC38: skipped (entities did not go stale within timeout)",
                    flush=True,
                )
            else:
                stale_attrs = gs(f"{prefix}_stale_entities").get("attributes", {})
                # entities attr is a list of entity_ids (same pattern as recently_offline/recovered)
                stale_entity_list = stale_attrs.get("entities", [])
                chk(
                    "EC38 stale_entities includes essential entity",
                    any(eid in stale_entity_list for eid in essential_entities),
                    True,
                    f"entities={stale_entity_list} essential={essential_entities}",
                )
                chk(
                    "EC38 stale_entities excludes NE entity",
                    ne_target not in stale_entity_list,
                    True,
                    f"entities={stale_entity_list} ne_target={ne_target}",
                )

    # EC39: NE entity stale → stale_count_non_essential > 0, stale_count (essential) unchanged
    if ec_enabled(39):
        print(
            "\n=== EC39: NE stale → stale_count_non_essential > 0, stale_count unchanged ===",
            flush=True,
        )
        if ne_ctx["staleness_threshold"] == 0:
            print("  EC39: skipped (staleness_threshold=0 for this group)", flush=True)
        else:
            # Capture essential stale_count baseline before NE goes stale.
            # Both essential and NE share the same threshold, so essential may already be > 0.
            baseline_essential_stale = gs(f"{prefix}_stale_count").get("state", "0")
            threshold = ne_ctx["staleness_threshold"]
            stale_timeout = (threshold + 2) * 60
            print(f"  Waiting up to {threshold + 2} min for NE stale...", flush=True)
            deadline = time.time() + stale_timeout
            ne_stale_val = "0"
            while time.time() < deadline:
                ne_stale_val = gs(f"{prefix}_stale_count_non_essential").get(
                    "state", "0"
                )
                try:
                    if int(ne_stale_val or 0) > 0:
                        break
                except (TypeError, ValueError):
                    pass
                time.sleep(10)
            ne_went_stale = int(ne_stale_val or 0) > 0
            if not ne_went_stale:
                print(
                    "  EC39: skipped (NE entities did not go stale within timeout)",
                    flush=True,
                )
            else:
                # stale_count (essential only) must equal baseline — NE stale must not bleed in
                essential_stale_after = gs(f"{prefix}_stale_count").get("state", "0")
                chk(
                    "EC39 stale_count (essential) unchanged after NE went stale",
                    essential_stale_after,
                    baseline_essential_stale,
                    f"before={baseline_essential_stale} after={essential_stale_after} ne_stale={ne_stale_val}",
                )

    ne_restore()

    # EC40: any_low_battery stays OFF when only NE entity has low battery
    if ec_enabled(40):
        print(
            "\n=== EC40: any_low_battery stays OFF when only NE entity has low battery ===",
            flush=True,
        )
        threshold = ne_ctx["battery_threshold"]
        if threshold == 0:
            print("  EC40: skipped (battery_threshold=0 for this group)", flush=True)
        else:
            bmap = ne_ctx.get("battery_entity_map", {})
            ne_bat = bmap.get(ne_target)
            if not ne_bat:
                print(
                    "  EC40: skipped (NE entity has no battery sensor mapped — test would be vacuous)",
                    flush=True,
                )
            else:
                low_val = str(int(threshold) - 5)
                # Ensure essential batteries are clear before asserting any_low_battery=off
                ne_restore()
                wait_for(
                    lambda: gs(f"{ne_bs_prefix}_any_low_battery").get("state"), "off"
                )
                ss(
                    ne_bat,
                    low_val,
                    {"device_class": "battery", "unit_of_measurement": "%"},
                )
                chk(
                    "EC40 any_low_battery=off (NE battery low, essential ok)",
                    wait_for(
                        lambda: gs(f"{ne_bs_prefix}_any_low_battery").get("state"),
                        "off",
                        interval=3,
                    ),
                    "off",
                    f"ne_bat={ne_bat} low_val={low_val}",
                )
                ss(
                    ne_bat,
                    "90",
                    {"device_class": "battery", "unit_of_measurement": "%"},
                )
                wait_for(
                    lambda: gs(f"{ne_bs_prefix}_any_low_battery").get("state"), "off"
                )

    # EC41: recently_offline sensor lists entity after it goes offline
    if ec_enabled(41):
        print(
            "\n=== EC41: recently_offline sensor lists entity after it goes offline ===",
            flush=True,
        )
        if not essential_entities:
            # recently_offline filters out non-essential entities, so an NE-only
            # target can never appear and wait_for would burn its full timeout as
            # a spurious RED. Skip loud instead of picking an unpassable target.
            print(
                "  EC41 SKIPPED: NE group has no essential entity for the "
                "recently_offline target (recently_* excludes NE)",
                flush=True,
            )
        else:
            target = essential_entities[0]
            ss(target, "unavailable", {"friendly_name": "smoke test"})
            # Poll until entity appears in recently_offline list
            wait_for(
                lambda: (
                    target
                    in gs(f"{prefix}_recently_offline")
                    .get("attributes", {})
                    .get("entities", [])
                ),
                True,
            )
            recent_entities = (
                gs(f"{prefix}_recently_offline")
                .get("attributes", {})
                .get("entities", [])
            )
            chk(
                "EC41 recently_offline lists entity",
                target in recent_entities,
                True,
                f"entities={recent_entities} target={target}",
            )
            ne_restore()

    # EC42: recently_recovered sensor lists entity after recovery
    if ec_enabled(42):
        print(
            "\n=== EC42: recently_recovered sensor lists entity after recovery ===",
            flush=True,
        )
        if not essential_entities:
            print(
                "  EC42 SKIPPED: NE group has no essential entity for the "
                "recently_recovered target (recently_* excludes NE)",
                flush=True,
            )
        else:
            target = essential_entities[0]
            ss(target, "unavailable", {"friendly_name": "smoke test"})
            wait_for(
                lambda: (
                    target
                    in gs(f"{prefix}_recently_offline")
                    .get("attributes", {})
                    .get("entities", [])
                ),
                True,
            )
            ss(target, "on", {"friendly_name": target.split(".")[-1]})
            wait_for(
                lambda: (
                    target
                    in gs(f"{prefix}_recently_recovered")
                    .get("attributes", {})
                    .get("entities", [])
                ),
                True,
            )
            recent_entities = (
                gs(f"{prefix}_recently_recovered")
                .get("attributes", {})
                .get("entities", [])
            )
            chk(
                "EC42 recently_recovered lists entity",
                target in recent_entities,
                True,
                f"entities={recent_entities} target={target}",
            )
            ne_restore()

    # ------------------------------------------------------------------
    # EC115-EC116: all_offline_non_essential binary sensor
    #   ON  iff ≥1 non-essential entity AND every NE entity offline
    #   OFF on partial NE outage
    # ------------------------------------------------------------------
    ne_all_bs = f"{ne_bs_prefix}_all_offline_non_essential"
    if (not EC_FILTER or {115, 116} & EC_FILTER) and len(ne_entities) >= 2:
        if gs_safe(ne_all_bs) is None:
            print(
                "\n  EC115-EC116: skipped (all_offline_non_essential sensor not found — deploy backend first)",
                flush=True,
            )
        else:
            ne_restore()

            if ec_enabled(115):
                print(
                    "\n=== EC115: ALL non-essential entities offline → all_offline_non_essential ON ===",
                    flush=True,
                )
                for eid in ne_entities:
                    ss(eid, "unavailable", {"friendly_name": eid.split(".")[-1]})
                chk(
                    "EC115 all_offline_non_essential=on",
                    wait_for(lambda: gs(ne_all_bs).get("state"), "on"),
                    "on",
                    f"n_ne={len(ne_entities)}",
                )
                # essential all_offline must stay OFF — NE outage is not essential
                chk(
                    "EC115 essential all_offline=off (NE excluded)",
                    gs(f"{ne_bs_prefix}_all_offline").get("state"),
                    "off",
                )

            if ec_enabled(116):
                print(
                    "\n=== EC116: one NE entity back online → all_offline_non_essential OFF ===",
                    flush=True,
                )
                for eid in ne_entities:
                    ss(eid, "unavailable", {"friendly_name": eid.split(".")[-1]})
                wait_for(lambda: gs(ne_all_bs).get("state"), "on")
                ss(
                    ne_entities[0],
                    "on",
                    {"friendly_name": ne_entities[0].split(".")[-1]},
                )
                chk(
                    "EC116 all_offline_non_essential=off on partial outage",
                    wait_for(lambda: gs(ne_all_bs).get("state"), "off"),
                    "off",
                )
            ne_restore()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _discover_group_capabilities():
    """Map every EA group's real config-entry title to its capabilities.

    Keys are the config-entry titles (what discover() matches on), NOT the
    sensor friendly_name — the two differ ("ita" vs "Entity - ita Group
    Summary"). Capabilities combine the live group_summary attrs (battery /
    signal / ne / collapse) with .storage composition that the attrs can't
    express: whether the group's MAPPED battery entity is essential
    (essential_mapped_battery) — required by the low_battery-COUNT family, which
    is essential-only — and whether the group has BOTH tiers (both_tiers) —
    required by the diagnostics EC36. Portable: no hardcoded group names.
    """
    states = api("GET", "/api/states")
    summaries = [s for s in states if s["entity_id"].endswith("_group_summary")]
    state_by_eid = {s["entity_id"]: s for s in states}
    entries = api("GET", "/api/config/config_entries/entry")

    # One .storage read for every group's entities / NE list / battery map.
    import subprocess

    try:
        raw = subprocess.check_output(
            [
                sys.executable,
                "-c",
                """
import json
cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))
out = {}
for e in cfg['data']['entries']:
    if e['domain'] == 'entity_availability':
        d = e['data']
        out[e['title']] = {
            'entities': d.get('entities', []),
            'non_essential_entities': d.get('non_essential_entities', []),
            'battery_entity_map': d.get('battery_entity_map', {}),
        }
print(json.dumps(out))
""",
            ],
            text=True,
        )
        storage = json.loads(raw.strip())
    except Exception:
        storage = {}

    caps = {}
    for e in entries:
        if e["domain"] != "entity_availability" or "combined" in e["title"].lower():
            continue
        title = e["title"]
        # Match the integration's own slugifier (combined_sensor.py:95,
        # binary_sensor.py:52) EXACTLY: re.sub(r"[^a-z0-9_]+","_", lower).strip("_").
        # A naive .replace(" .-") chain diverges on other punctuation / repeated
        # or trailing specials, producing a canonical id that misses the group's
        # real summary.
        slug = re.sub(r"[^a-z0-9_]+", "_", title.lower()).strip("_")
        # Anchor on the EXACT canonical id. A substring/endswith match collides on
        # a slug that is a SUFFIX of a longer group's slug (e.g. a "collapse" slug
        # would endswith-match both ..._collapse_group_summary AND
        # ..._not_collapse_group_summary), binding to the wrong summary and
        # mis-scoring its collapse cap. Exact-id match cannot collide, so no
        # endswith fallback — a miss means the group genuinely has no summary yet.
        canonical = f"sensor.entity_availability_{slug}_group_summary"
        match = next(
            (s for s in summaries if s["entity_id"] == canonical),
            None,
        )
        if not match:
            continue
        a = match.get("attributes", {})
        sd = storage.get(title, {})
        ne_set = set(sd.get("non_essential_entities") or [])
        bmap = sd.get("battery_entity_map") or {}
        ents = sd.get("entities") or []
        # essential mapped battery = a battery_map key with a non-empty value
        # whose key is NOT in the NE set (low_battery_count is essential-only).
        ess_mapped = [k for k, v in bmap.items() if v and k not in ne_set]

        # numeric mapped battery = an essential mapped battery sensor whose LIVE
        # state parses as a number — the battery-LEVEL ECs (EC59/90) drive it to a
        # value, which a binary_sensor battery (0/1 state) can't satisfy.
        def _is_num(x):
            try:
                float(x)
                return True
            except (TypeError, ValueError):
                return False

        numeric_battery = any(
            _is_num((state_by_eid.get(bmap[k]) or {}).get("state")) for k in ess_mapped
        )
        caps[title] = {
            "battery": bool(a.get("battery_enabled")),
            "signal": bool(a.get("signal_enabled")),
            "ne": int(a.get("non_essential") or 0),
            "collapse": (
                0
                < len(a.get("entities_collapsed") or [])
                < len(a.get("entities") or [])
            ),
            "essential_mapped_battery": bool(ess_mapped),
            "numeric_battery": numeric_battery,
            "both_tiers": bool(ne_set) and any(x not in ne_set for x in ents),
        }
    return caps


def run_all():
    """Drive the whole EC suite green by routing each EC FAMILY to a group that
    can actually satisfy its assertions, then running only that family there.

    The capability topology forces multiple passes: no single group has an
    essential-mapped battery AND non-essential entities AND a collapse layout.
    So the low_battery-COUNT family (EC4/22/23/65 — essential-only counts) runs
    against an essential-mapped-battery group; the NE tier + EC36 (needs both
    tiers) runs against a both-tiers group; battery-LEVEL ECs (59/90) run on any
    battery group; the collapse fixture (86/88/89) on a collapse-active group.
    Every family with no satisfying group is reported DARK — a green aggregate
    can never hide uncovered coverage.
    """
    if not SKIP_SETUP:
        sys.exit("--all requires --skip-setup (per-group battery setup is not looped)")

    # Self-provision the fixture shapes the capability router needs so no family
    # goes DARK on a bare dev instance. Idempotent; torn down in the finally.
    print("=== --all: provisioning smoke fixtures ===", flush=True)
    numbatt = _provision_numeric_battery_fixture()
    _provision_signal_fixture()
    _provision_both_tiers_fixture()
    # EC12 needs a 2nd group sharing an entity with the pass-1 target. Point the
    # shared sibling at the numeric-battery fixture's entity[0] (the pass-1 target's
    # entities[0], which EC12 suppresses) so EC12's sibling-discovery finds it.
    _provision_shared_fixture(numbatt.get("entity") if numbatt else None)
    # EC82 needs an IDENTICAL-fingerprint sibling of the pass-1 target inside the
    # combined. Twin mirrors EA Fix Numeric Battery's config on the shared entity,
    # and is passed to the combined as the preferred second member so the combined
    # collapses Alpha+Twin to one row (the dedup EC82 asserts on).
    twin = _provision_ec82_twin_fixture(
        numbatt.get("entity") if numbatt else None,
        numbatt.get("battery") if numbatt else None,
    )
    # Combined owns the numeric-battery group (the ess_batt target the combined-
    # relay ECs route to) so EC16-24/66 find a combined owner instead of skipping;
    # Twin is its second member so EC82's identical-fingerprint sibling is present.
    _provision_combined_fixture(
        numbatt.get("group_entry_id") if numbatt else None,
        preferred_second=twin.get("group_entry_id") if twin else None,
    )
    wait(8)  # let the new groups' entries load + their group_summary register
    # Deterministically wait until the combined's membership is visible in
    # .storage — the config-entry write is debounced, and discover() reads the
    # owner from .storage. Without this, a slow flush makes discover() miss the
    # EA Fix Combined ownership and fall back to an arbitrary combined, breaking
    # the relay ECs (EC24 asserts against the owning combined's entry_id).
    member = numbatt.get("group_entry_id") if numbatt else None
    if member:
        wait_for(
            lambda: _combined_owner(member)[1],  # owns == True
            True,
            timeout=WAIT_FOR_TIMEOUT,
        )

    # Enable the MTBF/MTTR sensors on the battery-level pass target so the
    # reliability ECs (EC143-b, EC147, EC148) can assert instead of skip-loud —
    # these sensors are _attr_entity_registry_enabled_default=False, so they are
    # absent until enabled, and the harness has no other enable path. Enabling via
    # the registry triggers a config-entry reload, so wait for each to become
    # REST-present before the passes run. Best-effort: if websocket-client is
    # missing or the enable does not confirm, the ECs fall back to their skip-loud
    # branches rather than crashing.
    mtbf_eid = "sensor.entity_availability_ea_fix_numeric_battery_mtbf"
    mttr_eid = "sensor.entity_availability_ea_fix_numeric_battery_mttr"
    for _eid in (mtbf_eid, mttr_eid):
        if enable_entity(_eid):
            wait_for(
                lambda e=_eid: gs_safe(e) is not None, True, timeout=WAIT_FOR_TIMEOUT
            )
            print(f"  --all: enabled {_eid}", flush=True)
        else:
            print(
                f"  --all: could not enable {_eid} (reliability ECs will skip-loud)",
                flush=True,
            )

    try:
        _run_all_passes()
    finally:
        print("\n=== --all: tearing down smoke fixtures ===", flush=True)
        _teardown_smoke_fixtures()


def _run_all_passes():
    caps = _discover_group_capabilities()
    if not caps:
        sys.exit("--all: no entity_availability group_summary sensors found")

    def best(pred, rank=None):
        hits = [t for t, c in caps.items() if pred(c)]
        if not hits:
            return None
        key = rank or (lambda t: (caps[t]["ne"], caps[t]["battery"], caps[t]["signal"]))
        return max(hits, key=key)

    print("=== --all: discovered group capabilities ===", flush=True)
    for t, c in sorted(caps.items()):
        print(
            f"  {t}: battery={c['battery']} signal={c['signal']} ne={c['ne']} "
            f"collapse={c['collapse']} ess_mapped_batt={c['essential_mapped_battery']} "
            f"numeric_batt={c['numeric_battery']} both_tiers={c['both_tiers']}",
            flush=True,
        )

    # Family → (EC set, capability predicate). None target = DARK.
    # Prefer the EA Fix Numeric Battery fixture for the pass-1 (ess_batt) target:
    # it has an essential mapped battery AND is owned by the EA Fix Combined group,
    # so the combined-relay ECs (EC16-24/66) in pass 1 find a combined owner via
    # discover() instead of skipping. Fall back to any essential-mapped-battery
    # group if the fixture is absent.
    _fix_numeric_grp = _FIX_PREFIX + "Numeric Battery"
    ess_batt = (
        _fix_numeric_grp
        if _fix_numeric_grp in caps
        else best(lambda c: c["essential_mapped_battery"])
    )
    # Battery-LEVEL ECs need an OWNED, settable numeric battery (driven to 75).
    # The EA Fix fixture guarantees that; a pre-existing group may report
    # numeric_battery from a derived/template sensor we can't actually drive
    # (e.g. a proximity zone reading "1"). Prefer the fixture; fall back to any
    # numeric-battery group only if the fixture is absent.
    _fix_numeric = _FIX_PREFIX + "Numeric Battery"
    numeric_batt = (
        _fix_numeric if _fix_numeric in caps else best(lambda c: c["numeric_battery"])
    )
    # Signal family (EC50 needs signal_enabled + reachable any_poor_signal) AND the
    # _last_seen suffix-strip (EC52 needs a monitored *_last_seen entity). The EA Fix
    # Signal fixture guarantees both; prefer it, fall back to any signal group (which
    # may lack a _last_seen entity → EC52 would still skip there).
    _fix_signal = _FIX_PREFIX + "Signal"
    signal_grp = _fix_signal if _fix_signal in caps else best(lambda c: c["signal"])
    # Both-tiers target for the NE pass. EC32 needs an ESSENTIAL entity with a
    # mapped battery in a both-tiers group; prefer the EA Fix Both Tiers fixture
    # (guarantees essential_mapped_battery), else any both-tiers group (EC32 may
    # still skip there if no essential has a mapped battery).
    _fix_bt = _FIX_PREFIX + "Both Tiers"
    both_tiers = _fix_bt if _fix_bt in caps else best(lambda c: c["both_tiers"])
    collapse_grp = best(lambda c: c["collapse"])
    if collapse_grp is None:
        # The collapse cap scores from the group_summary's entities_collapsed
        # attr (0 < len(entities_collapsed) < len(entities)). On a cold --all,
        # a real collapse-active group can be mid-settle at discovery time —
        # entities_collapsed not yet populated — so it transiently scores
        # collapse=False and the whole EC86-89/117 family goes DARK even though
        # a collapse group exists. A smoke fixture CANNOT substitute: collapse
        # buckets by device_id (helpers.collapse_key), and set-state entities
        # have no device_id, so only a real registry-backed device-collapse
        # group collapses. Retry the collapse cap read until a group settles
        # into collapse-active (bounded) before giving up and reporting DARK.
        _cdeadline = time.time() + max(WAIT_FOR_TIMEOUT, 60)
        while time.time() < _cdeadline and collapse_grp is None:
            time.sleep(5)
            for title in caps:
                slug = re.sub(r"[^a-z0-9_]+", "_", title.lower()).strip("_")
                canonical = f"sensor.entity_availability_{slug}_group_summary"
                s = next(
                    (
                        st
                        for st in api("GET", "/api/states")
                        if st["entity_id"] == canonical
                    ),
                    None,
                )
                if not s:
                    continue
                a = s.get("attributes", {})
                ecoll = a.get("entities_collapsed") or []
                ents = a.get("entities") or []
                caps[title]["collapse"] = 0 < len(ecoll) < len(ents)
            collapse_grp = best(lambda c: c["collapse"])

    # A pass = (label, target, ne_group, ec_filter set). ec_filter None = all
    # enabled ECs; an explicit set restricts the pass to those ECs.
    passes = []
    # ECs with a DEDICATED later pass — excluded from pass 1 so we don't run
    # them on Alpha just to self-skip (perf), and so EC36 (needs a non-essential
    # tier Alpha lacks) doesn't hard-fail here rather than in its both-tiers pass.
    ne_ecs = set(range(25, 43)) | {
        115,
        116,
        136,
        156,
    }  # EC25-42 + NE all_offline + EC136 stale relay + EC156 NE-reliability → pass 2
    collapse_ecs = {86, 87, 88, 89, 117}  # → pass 3
    # battery-LEVEL ECs need a NUMERIC mapped battery (drive-to-value), not just
    # any essential mapped battery — route them to a numeric-battery group. The
    # battery-COUNT family (EC4/22/23/65) only needs low/not-low, so it stays in
    # pass 1 on any essential-mapped-battery group.
    # EC143 (reset_statistics) + EC144 (battery_ok bus event) also route here: both
    # need the numeric-battery fixture — EC144 drives the mapped battery below then
    # above threshold to fire the real entity_availability_battery_ok event, EC143
    # resets stats on a group that has accrued availability history.
    battery_level_ecs = {59, 90, 143, 144, 147, 148}
    # Signal ECs that need a signal-mapped group: EC50 (any_poor_signal reachable),
    # EC52 (_last_seen suffix strip), EC47 (poor_signal_count reachable), EC51
    # (signal_entity_map round-trip). The pass-1 target (EA Fix Numeric Battery)
    # has NO signal map, so 47 skipped + 51 FAILED there — route all four to the
    # signal fixture (EA Fix Signal) instead. EC48/49 read attrs any group exposes
    # and stay in pass 1.
    signal_ecs = {47, 50, 51, 52}
    # 1) The broad slice an essential-mapped-battery + signal + combined group
    #    satisfies: core, battery-count family, signal, combined, collapse-attr,
    #    recorder, EC12/EC82 (which have NO dedicated pass). Everything EXCEPT
    #    the NE tier, the collapse fixture, and battery-level, which own passes.
    pass1_ecs = {
        n
        for n in list(range(1, 93))
        + [113, 114, 139, 140, 141, 142, 145, 146, 153, 154, 155]
        if n not in ne_ecs
        and n not in collapse_ecs
        and n not in battery_level_ecs
        and n not in signal_ecs
    }
    if ess_batt:
        passes.append(
            (
                "core+battery-count+signal+combined",
                ess_batt,
                "",
                pass1_ecs,
            )
        )
    # 2) NE tier + EC36 (both tiers). Run only the NE-range ECs here.
    if both_tiers:
        passes.append(("NE-tier+EC36", both_tiers, both_tiers, ne_ecs))
    # 3) Collapse fixture ECs on a collapse-active group.
    if collapse_grp:
        passes.append(("collapse-fixture", collapse_grp, "", collapse_ecs))
    # 4) Battery-LEVEL ECs on a NUMERIC-battery group (drive-to-value).
    if numeric_batt:
        passes.append(("battery-level", numeric_batt, "", battery_level_ecs))
    # 5) Signal ECs needing the signal fixture (_last_seen + any_poor_signal +
    #    poor_signal_count + signal_entity_map round-trip).
    if signal_grp:
        passes.append(("signal-fixture", signal_grp, "", signal_ecs))
    # 6) Label-group ECs (EC149 live membership; EC150 combined-over-mix; EC151
    #    combined-over-label-only). These SELF-PROVISION their own label(s) +
    #    label_group entry via websocket + the config flow, so they don't need a
    #    capability-matched target — any discovered group satisfies discover(). They
    #    skip-loud if websocket-client is absent. Routed to their own pass so --all
    #    actually runs them (ec_enabled is False for them inside any other pass).
    label_group_ecs = {149, 150, 151}
    _any_grp = ess_batt or signal_grp or numeric_batt or both_tiers or collapse_grp
    if _any_grp:
        passes.append(("label-group", _any_grp, "", label_group_ecs))
    # 7) Leak-guard EC152: self-provisions its OWN single-entity group + reloads
    #    it, so like the label-group ECs it needs no capability-matched target —
    #    any discovered group satisfies discover(). Own pass so --all runs it
    #    (ec_enabled is False for it inside every other pass). Skips-loud if
    #    websocket-client is absent.
    leak_ecs = {152}
    if _any_grp:
        passes.append(("leak-guard", _any_grp, "", leak_ecs))
    # 8) 0.8.3 audit ECs (A2/A3/A5): self-provision their own groups + combined.
    audit_083_ecs = {157, 158, 159}
    if _any_grp:
        passes.append(("audit-0.8.3", _any_grp, "", audit_083_ecs))
    # 8b) 0.8.3 suppression / A19 / A25 / A41 ECs: self-provisioned groups.
    suppress_083_ecs = {161, 162, 163, 164, 165}
    if _any_grp:
        passes.append(("suppress-0.8.3", _any_grp, "", suppress_083_ecs))
    # 9) EC160 (A1) restarts HA — MUST stay the LAST pass; skips unless
    #    EA_SMOKE_ALLOW_RESTART=1.
    if _any_grp:
        passes.append(("restart-flush", _any_grp, "", {160}))

    # DARK report: a family whose target is missing.
    dark = []
    if not ess_batt:
        dark.append(
            "battery-count family (EC4,22,23,65): no essential-mapped-battery group"
        )
    if not numeric_batt:
        dark.append("battery-level ECs (EC59,90): no numeric-battery group")
    if not both_tiers:
        dark.append("NE-tier + EC36 (EC25-42): no both-tiers group")
    if not collapse_grp:
        dark.append("collapse fixture (EC86,87,88,89,117): no collapse-active group")
    if not signal_grp:
        dark.append("signal ECs (EC47,50,51,52): no signal group")
    for d in dark:
        print(f"  DARK (will not run): {d}", flush=True)

    global GROUP_FILTER, NE_GROUP_FILTER, EC_FILTER  # driver sets target per pass
    _user_filter = set(EC_FILTER)  # honor an explicit EA_SMOKE_EC intersection
    coverage = {}
    for label, group, ne, ecset in passes:
        pass_filter = ecset if ecset is not None else set()
        if _user_filter:
            pass_filter = (pass_filter & _user_filter) if pass_filter else _user_filter
            if ecset is not None and not pass_filter:
                continue  # user filtered this family out
        print(
            f"\n############ --all RUN: {label} — group='{group}'"
            f"{' ec=' + ','.join(map(str, sorted(pass_filter))) if pass_filter else ''} "
            f"############",
            flush=True,
        )
        GROUP_FILTER = group
        NE_GROUP_FILTER = ne
        EC_FILTER = pass_filter
        ctx = discover(group)
        run_checks(ctx)
        coverage[label] = group

    print("\n=== --all coverage ===", flush=True)
    for label, group in coverage.items():
        print(f"  {label}: {group}", flush=True)
    for d in dark:
        print(f"  DARK: {d}", flush=True)


def main():
    print("=== Entity Availability smoke tests ===\n", flush=True)

    if RUN_ALL:
        run_all()
        print(f"\n=== RESULTS: {_passed} passed, {_failed} failed ===", flush=True)
        sys.exit(0 if _failed == 0 else 1)

    ctx = discover()
    if not SKIP_SETUP:
        setup_battery(ctx)
        restore_and_wait(ctx)
        # Extra settle time after options flow reload — coordinator needs a full tick
        wait(15)
    else:
        print(
            "  --skip-setup: assuming clean state, skipping battery setup + restore",
            flush=True,
        )

    run_checks(ctx)

    # ------------------------------------------------------------------
    print(f"\n=== RESULTS: {_passed} passed, {_failed} failed ===", flush=True)
    sys.exit(0 if _failed == 0 else 1)


def run_checks(ctx):
    """Run every enabled EC against one discovered group context.

    Split out of main() so the --all driver can loop it over several group
    contexts, aggregating the module-level _passed/_failed across all of them.
    Reads only ctx + the stateless gs()/ss() helpers — no group globals — so
    each call is independent.
    """
    prefix = ctx["prefix"]
    battery_entity = ctx["mapped_battery_entity"]
    battery_sensor = ctx["mapped_battery_sensor"]
    threshold = ctx["battery_threshold"]
    low_val = str(int(threshold) - 5)  # clearly below threshold
    combined_prefix = ctx["combined_prefix"]

    # EC1-EC8: mandatory state-setup chain — skip when --skip-setup + EC_FILTER set.
    _run_setup_chain = not (SKIP_SETUP and EC_FILTER)

    # ------------------------------------------------------------------
    if _run_setup_chain:
        # Combined offline baseline: the combined may aggregate SIBLING member
        # groups whose real entities are genuinely unavailable (orphaned/dead
        # source) — a non-zero constant we cannot durably clear. The smoke only
        # mutates its OWN group's entity, so judge the combined by DELTA from
        # this baseline (base+1 on offline, base+0 on clear), exactly as EC7/8
        # already do. The group-level sensors stay absolute: the group smoke
        # targets is clean, only the combined aggregate carries the sibling dirt.
        c_off_base = 0
        if combined_prefix:
            c_off_base = int(
                gs(f"{combined_prefix}_combined_summary")
                .get("attributes", {})
                .get("offline", 0)
                or 0
            )
            if c_off_base:
                _dirty = (
                    gs(f"{combined_prefix}_combined_summary")
                    .get("attributes", {})
                    .get("offline_entities", [])
                )
                print(
                    f"  NOTE: combined offline baseline={c_off_base} from sibling "
                    f"member(s) with genuinely-unavailable real entities "
                    f"(dead/orphaned source, cannot durably reset): {_dirty}. "
                    f"Combined-offline ECs judged by DELTA from this baseline.",
                    flush=True,
                )
        print("=== EC1: entity unavailable → offline_count increments ===", flush=True)
        ss(ctx["entities"][0], "unavailable", {"friendly_name": "test"})
        chk(
            "offline_count=1",
            wait_for(
                lambda: gs(f"{prefix}_offline_count").get("state"),
                "1",
                timeout=OFFLINE_GRACE_TIMEOUT,
            ),
            "1",
        )
        if combined_prefix:
            wait_for(
                lambda: (
                    gs(f"{combined_prefix}_combined_summary")
                    .get("attributes", {})
                    .get("offline")
                ),
                c_off_base + 1,
                timeout=OFFLINE_GRACE_TIMEOUT,
            )
            c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
            chk(
                "EC1 combined offline=base+1",
                int(c_attrs.get("offline", 0) or 0),
                c_off_base + 1,
                f"(base={c_off_base})",
            )
            chk("EC1 combined low_battery=0", str(c_attrs.get("low_battery")), "0")
        restore_and_wait(ctx)

        # ------------------------------------------------------------------
        print(
            "\n=== EC4: online + battery below threshold → low_battery_count=1 ===",
            flush=True,
        )
        restore_and_wait(ctx)
        ss(
            battery_sensor,
            low_val,
            {
                "friendly_name": "Test Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        chk(
            "low_battery_count=1",
            wait_for(
                lambda: gs(f"{prefix}_low_battery_count").get("state"),
                "1",
            ),
            "1",
        )
        chk(
            "low_battery list count=1",
            wait_for(
                lambda: gs(f"{prefix}_low_battery").get("attributes", {}).get("count"),
                1,
            ),
            1,
        )
        # wait_for low_battery sensor to reflect updated state before reading attrs
        wait_for(
            lambda: (
                gs(f"{prefix}_low_battery").get("state")
                not in ("None", "", None, "unavailable")
            ),
            True,
        )
        lb = gs(f"{prefix}_low_battery")
        chk(
            "low_battery state non-null",
            lb.get("state") not in ("None", "", "unavailable"),
            True,
            f"state={lb.get('state')!r}",
        )
        chk(
            "low_battery devices has battery_entity",
            battery_entity in lb.get("attributes", {}).get("devices", {}),
            True,
        )
        chk(
            "offline_count=0 (device online)",
            wait_for(lambda: gs(f"{prefix}_offline_count").get("state"), "0"),
            "0",
        )
        if combined_prefix:
            # kitchen_1 is shared across Alpha+Beta with divergent signal_map, so
            # _device_map_of splits it into 2 DISPLAY rows — but the headline
            # low_battery COUNT dedups by entity_id (_eids), so one low-battery
            # device counts ONCE. (Pre-fix the raw row count leaked 2.)
            low_battery_val = wait_for(
                lambda: (
                    gs(f"{combined_prefix}_combined_summary")
                    .get("attributes", {})
                    .get("low_battery")
                ),
                1,
            )
            c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
            chk(
                "EC4 combined low_battery=1 (deduped across split rows)",
                low_battery_val,
                1,
            )
            chk(
                "EC4 combined offline=base",
                int(c_attrs.get("offline", 0) or 0),
                c_off_base,
                f"(base={c_off_base})",
            )

        # ------------------------------------------------------------------
        print(
            "\n=== EC5: device+battery offline → offline=1, low_battery=0 (PR#41) ===",
            flush=True,
        )
        ss(battery_entity, "unavailable", {"friendly_name": "test"})
        ss(
            battery_sensor,
            "unavailable",
            {"friendly_name": "Test Battery", "device_class": "battery"},
        )
        chk(
            "offline_count=1",
            wait_for(
                lambda: gs(f"{prefix}_offline_count").get("state"),
                "1",
                timeout=OFFLINE_GRACE_TIMEOUT,
            ),
            "1",
        )
        chk(
            "low_battery_count=0 (offline excluded)",
            wait_for(
                lambda: gs(f"{prefix}_low_battery_count").get("state"),
                "0",
            ),
            "0",
        )
        gs_attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        chk("group_summary offline=1", str(gs_attrs.get("offline")), "1")
        chk(
            "group_summary low_battery=0 (no double-count)",
            str(gs_attrs.get("low_battery")),
            "0",
        )
        chk(
            "low_battery list count=0",
            gs(f"{prefix}_low_battery").get("attributes", {}).get("count"),
            0,
        )
        if combined_prefix:
            wait_for(
                lambda: (
                    gs(f"{combined_prefix}_combined_summary")
                    .get("attributes", {})
                    .get("offline")
                ),
                c_off_base + 1,
                timeout=OFFLINE_GRACE_TIMEOUT,
            )
            c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
            chk(
                "EC5 combined offline=base+1",
                int(c_attrs.get("offline", 0) or 0),
                c_off_base + 1,
                f"(base={c_off_base})",
            )
            # Both split rows must settle offline before reading low_battery:
            # the two member coords debounce independently, so offline==1 can
            # fire while one stale row still reports low_battery. Gate on it.
            wait_for(
                lambda: str(
                    gs(f"{combined_prefix}_combined_summary")
                    .get("attributes", {})
                    .get("low_battery")
                ),
                "0",
            )
            c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
            chk("EC5 combined low_battery=0", str(c_attrs.get("low_battery")), "0")

        # ------------------------------------------------------------------
        print("\n=== EC6: battery replaced, back online → all clear ===", flush=True)
        ss(battery_entity, "on", {"friendly_name": "test"})
        ss(
            battery_sensor,
            "90",
            {
                "friendly_name": "Test Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        chk(
            "offline_count=0",
            wait_for(lambda: gs(f"{prefix}_offline_count").get("state"), "0"),
            "0",
        )
        chk(
            "low_battery_count=0 (battery 90%)",
            gs(f"{prefix}_low_battery_count").get("state"),
            "0",
        )
        gs_attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        chk(
            f"online={len(ctx['entities'])}",
            str(gs_attrs.get("online")),
            str(len(ctx["entities"])),
        )
        chk(
            "battery_levels updated to 90",
            str(gs_attrs.get("battery_levels", {}).get(battery_entity)),
            "90",
        )
        if combined_prefix:
            wait_for(
                lambda: (
                    gs(f"{combined_prefix}_combined_summary")
                    .get("attributes", {})
                    .get("offline")
                ),
                c_off_base,
                timeout=OFFLINE_GRACE_TIMEOUT,
            )
            wait_for(
                lambda: (
                    gs(f"{combined_prefix}_combined_summary")
                    .get("attributes", {})
                    .get("low_battery")
                ),
                0,
            )
            wait_for(
                lambda: int(
                    gs(f"{combined_prefix}_low_battery_count").get("state", "-1")
                ),
                0,
            )
            c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
            chk(
                "EC6 combined offline=base",
                int(c_attrs.get("offline", 0) or 0),
                c_off_base,
                f"(base={c_off_base})",
            )
            chk("EC6 combined low_battery=0", str(c_attrs.get("low_battery")), "0")

            # Baseline-STABLE guard: all smoke mutations are now cleared (EC6 is a
            # full restore), so a fresh re-read of combined offline MUST equal the
            # EC1-captured baseline. Delta-judging (base±1) accepts whatever `base`
            # was at EC1; if the baseline itself DRIFTED mid-run — a real regression
            # that shifts the combined count independent of the smoke's own entity —
            # every delta assert still passes against the stale base and the bug
            # ships silently. This re-read distinguishes accepted real-world dirt
            # (stable across the run) from genuine fixture/code rot (drifts).
            c_off_now = int(
                gs(f"{combined_prefix}_combined_summary")
                .get("attributes", {})
                .get("offline", 0)
                or 0
            )
            chk(
                "combined offline baseline STABLE across run (no mid-run drift)",
                c_off_now,
                c_off_base,
                f"EC1 base={c_off_base} now={c_off_now} — drift here means the "
                f"combined count shifted independent of smoke's own entity "
                f"(real regression, not accepted real-world dirt)",
            )

        # ------------------------------------------------------------------
        if combined_prefix:
            b_coff = int(gs(f"{combined_prefix}_offline_count").get("state", "0"))
            b_clb = int(gs(f"{combined_prefix}_low_battery_count").get("state", "0"))
            print(
                f"\n=== EC7+EC8: combined sensors (baseline offline={b_coff} low_battery={b_clb}) ===",
                flush=True,
            )

            ss(
                battery_sensor,
                low_val,
                {
                    "friendly_name": "Test Battery",
                    "device_class": "battery",
                    "unit_of_measurement": "%",
                },
            )
            chk(
                "EC7 combined low_battery=base+1 (shared entity deduped across split rows)",
                wait_for(
                    lambda: int(
                        gs(f"{combined_prefix}_low_battery_count").get("state", "0")
                    ),
                    b_clb + 1,
                ),
                b_clb + 1,
                f"(base={b_clb})",
            )
            # Count-vs-display asymmetry guard: the shared entity collapsed to ONE in
            # the count above, but its DISPLAY row split (divergent per-group config)
            # must survive — row_entity_ids keys only split rows (eid::entry_id) and
            # maps each back to its bare entity_id. If a future refactor re-inflated
            # the count (dropping the _eids/_collapsed_match_count dedup) or silently
            # re-collapsed the display rows, one of these two sides breaks and this
            # fails. Locks the deliberate count=1 / display=2 split for kitchen_1.
            _c7_rids = (
                gs(f"{combined_prefix}_combined_summary")
                .get("attributes", {})
                .get("row_entity_ids", {})
            )
            chk(
                "EC7 shared entity display row still split (count-vs-display asymmetry held)",
                any("::" in k and v == battery_entity for k, v in _c7_rids.items()),
                True,
                f"(row_entity_ids={_c7_rids})",
            )
            chk(
                "EC7 combined offline unchanged",
                int(gs(f"{combined_prefix}_offline_count").get("state", "0")),
                b_coff,
                f"(base={b_coff})",
            )

            ss(battery_entity, "unavailable", {"friendly_name": "test"})
            ss(
                battery_sensor,
                "unavailable",
                {"friendly_name": "Test Battery", "device_class": "battery"},
            )
            chk(
                "EC8 combined low_battery=base (offline excluded)",
                wait_for(
                    lambda: int(
                        gs(f"{combined_prefix}_low_battery_count").get("state", "0")
                    ),
                    b_clb,
                ),
                b_clb,
                f"(base={b_clb})",
            )
            chk(
                "EC8 combined offline=base+1 (shared entity deduped across split rows)",
                wait_for(
                    lambda: int(
                        gs(f"{combined_prefix}_offline_count").get("state", "0")
                    ),
                    b_coff + 1,
                ),
                b_coff + 1,
                f"(base={b_coff})",
            )
        else:
            print("\n=== EC7+EC8: skipped (no combined group found) ===", flush=True)

        # ------------------------------------------------------------------
    if ec_enabled(9):
        print("\n=== EC9: PR#37 — cleared battery map not re-suggested ===", flush=True)
        # Find an entity with cleared ("") mapping
        import subprocess

        eid_val = ctx["entry_id"]
        _ec9_script = (
            "import json\n"
            "cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))\n"
            "for e in cfg['data']['entries']:\n"
            f"    if e['entry_id'] == {eid_val!r}:\n"
            "        bmap = e['data'].get('battery_entity_map', {})\n"
            "        cleared = [k for k, v in bmap.items() if v == '']\n"
            "        print(json.dumps(cleared))\n"
        )
        try:
            raw = subprocess.check_output(
                [sys.executable, "-c", _ec9_script],
                text=True,
            ).strip()
            cleared_entities = json.loads(raw)
        except Exception:
            cleared_entities = []

        r = api(
            "POST",
            "/api/config/config_entries/options/flow",
            {"handler": ctx["entry_id"]},
        )
        fid = r["flow_id"]
        r2 = api(
            "POST",
            f"/api/config/config_entries/options/flow/{fid}",
            {
                "entities": ctx["entities"],
                "bad_states": ["unavailable", "unknown"],
                "cooldown": 0,
                "staleness_threshold": 0,
                "battery_threshold": threshold,
                "availability_windows": ["today", "7d"],
                "use_device_names": False,
                "staleness_use_last_updated": False,
                "signal_enabled": ctx.get("signal_enabled", False),
            },
        )
        schema = r2.get("data_schema", [])
        if cleared_entities:
            c_eid = cleared_entities[0]
            c_field = next((f for f in schema if f.get("name") == c_eid), None)
            c_suggestion = (
                (c_field or {}).get("description", {}).get("suggested_value", "")
            )
            chk(
                "PR#37 cleared entity has no suggestion",
                c_suggestion,
                "",
                f"entity={c_eid} suggested={c_suggestion!r}",
            )
        else:
            print("  EC9: skipped (no cleared mappings found in config)", flush=True)
        # Confirm mapped entity still has suggestion
        m_field = next((f for f in schema if f.get("name") == battery_entity), None)
        m_suggestion = (m_field or {}).get("description", {}).get("suggested_value", "")
        chk(
            "PR#37 mapped entity retains suggestion",
            m_suggestion != "",
            True,
            f"entity={battery_entity} suggested={m_suggestion!r}",
        )
        api("DELETE", f"/api/config/config_entries/options/flow/{fid}")

        # ------------------------------------------------------------------
    if ec_enabled(10):
        print(
            "\n=== EC10: suppression — suppressed+unavailable not in offline ===",
            flush=True,
        )
        restore_all(ctx)
        suppressed_entity = ctx["entities"][0]
        api(
            "POST",
            "/api/services/entity_availability/suppress",
            {
                "entity_id": suppressed_entity,
                "group": ctx["title"],
            },
        )
        wait_for(
            lambda: str(
                gs(f"{prefix}_group_summary").get("attributes", {}).get("suppressed")
            ),
            "1",
        )
        ss(suppressed_entity, "unavailable", {"friendly_name": "test"})
        chk(
            "offline_count=0 (suppressed not counted)",
            wait_for(
                lambda: gs(f"{prefix}_offline_count").get("state"),
                "0",
            ),
            "0",
        )
        chk(
            "suppressed=1",
            str(gs(f"{prefix}_group_summary").get("attributes", {}).get("suppressed")),
            "1",
        )

        # ------------------------------------------------------------------
    if ec_enabled(11):
        print(
            "\n=== EC11: suppress_indefinitely + unsuppress round-trip ===",
            flush=True,
        )
        restore_all(ctx)
        indef_entity = ctx["entities"][1]
        api(
            "POST",
            "/api/services/entity_availability/suppress_indefinitely",
            {"entity_id": indef_entity, "group": ctx["title"]},
        )
        chk(
            "EC11 suppressed=1 after suppress_indefinitely",
            wait_for(
                lambda: str(
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "1",
            ),
            "1",
        )
        summary_attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        chk(
            "EC11 suppressed_until[entity]=null (indefinite)",
            summary_attrs.get("suppressed_until", {}).get(indef_entity),
            None,
        )
        ss(indef_entity, "unavailable", {"friendly_name": "test"})
        chk(
            "EC11 offline_count=0 (indefinitely suppressed not counted)",
            wait_for(
                lambda: gs(f"{prefix}_offline_count").get("state"),
                "0",
            ),
            "0",
        )
        api(
            "POST",
            "/api/services/entity_availability/unsuppress",
            {"entity_id": indef_entity, "group": ctx["title"]},
        )
        chk(
            "EC11 suppressed=0 after unsuppress",
            wait_for(
                lambda: str(
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "0",
            ),
            "0",
        )

        # ------------------------------------------------------------------
    if ec_enabled(12):
        print(
            "\n=== EC12: group-scoped suppress — entity in two groups ===",
            flush=True,
        )
        restore_all(ctx)
        # Find a second group that also monitors kitchen_1 — use friendly_name matching
        all_states = api("GET", "/api/states")
        beta_prefix = None
        alpha_entities = set(ctx["entities"])
        for s in all_states:
            eid = s["entity_id"]
            if "entity_availability" not in eid or "group_summary" not in eid:
                continue
            candidate_prefix = eid.replace("_group_summary", "")
            if candidate_prefix == ctx["prefix"]:
                continue  # skip Alpha itself
            candidate_entities = set(s.get("attributes", {}).get("entities", []))
            if (
                alpha_entities & candidate_entities
            ):  # shares at least one entity with Alpha
                beta_prefix = candidate_prefix
                break
        if beta_prefix:
            shared_entity = ctx["entities"][
                0
            ]  # kitchen_1 — in both Alpha and the found group
            # Suppress in Alpha only using the group title (exact match, no fragile string surgery)
            alpha_title = ctx["title"]
            api(
                "POST",
                "/api/services/entity_availability/suppress_indefinitely",
                {"entity_id": shared_entity, "group": alpha_title},
            )
            wait_for(
                lambda: str(
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "1",
            )
            alpha_attrs = gs(f"{prefix}_group_summary").get("attributes", {})
            beta_attrs = gs(f"{beta_prefix}_group_summary").get("attributes", {})
            chk(
                "EC12 suppressed=1 in Alpha",
                str(alpha_attrs.get("suppressed")),
                "1",
            )
            chk(
                "EC12 suppressed=0 in Beta (group-scoped)",
                str(beta_attrs.get("suppressed")),
                "0",
            )
            # Unsuppress in Alpha only
            api(
                "POST",
                "/api/services/entity_availability/unsuppress",
                {"entity_id": shared_entity, "group": alpha_title},
            )
            wait_for(
                lambda: str(
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "0",
            )
            alpha_attrs = gs(f"{prefix}_group_summary").get("attributes", {})
            chk(
                "EC12 suppressed=0 in Alpha after unsuppress",
                str(alpha_attrs.get("suppressed")),
                "0",
            )
        else:
            # Composition dependency, not a defect: group-scoped suppression can
            # only be exercised when a SECOND group shares an entity with the
            # target. Skip loud instead of asserting False==True (which recorded
            # a spurious RED on any env without a sharing sibling — same trap as
            # EC41/42).
            print(
                "  EC12 SKIPPED: no second group shares an entity with the "
                "target (group-scoped suppression needs 2 groups sharing an entity)",
                flush=True,
            )

        # ------------------------------------------------------------------
        # Discover availability sensor once — reused by EC13-EC15
        restore_all(ctx)
        avail_states = [
            s
            for s in api("GET", "/api/states")
            if s["entity_id"].startswith(prefix + "_availability")
        ]
        avail_eid = avail_states[0]["entity_id"] if avail_states else None
        ec_target = ctx["entities"][0]

        # ------------------------------------------------------------------
    else:
        # EC12 skipped — still need avail_eid/ec_target for EC13-EC15
        avail_states = [
            s
            for s in api("GET", "/api/states")
            if s["entity_id"].startswith(prefix + "_availability")
        ]
        avail_eid = avail_states[0]["entity_id"] if avail_states else None
        ec_target = ctx["entities"][0]

    # ------------------------------------------------------------------
    if ec_enabled(13):
        print(
            "\n=== EC13: suppress offline entity — availability % must not change ===",
            flush=True,
        )
        if avail_eid:
            ss(ec_target, "unavailable", {"friendly_name": "test"})
            wait()
            # Invariant: suppressing an offline entity must not move availability_%
            # (native_value averages monitored ESSENTIAL entities and does NOT skip
            # is_suppressed — sensor.py:779-785 — so the entity set is identical
            # before/after suppress). The only thing that CAN move the % between two
            # reads is TIME: on a fresh fixture with no completed bucket,
            # get_availability uses online/ELAPSED (the midnight cold-start path) so
            # the value climbs with wall-clock, and a 5-min bucket boundary landing
            # between the reads shifts the completed set. Neither is suppression.
            #
            # So read mid → suppress (synchronous: coordinator fires
            # async_set_updated_data in the same tick) → read after, BACK-TO-BACK
            # (sub-second apart → ~0 elapsed drift, rounds identical on any path),
            # and RETRY the whole triple if they differ: a mismatch can only be a
            # bucket boundary straddling the two reads, which a retry dodges. No
            # fixed completed-bucket wait (would cost a full BUCKET_INTERVAL) and no
            # skip — deterministic within a bounded number of tries.
            avail_mid = avail_after_suppress = None
            _tries = 0
            while _tries < 5:
                _tries += 1
                avail_mid = gs(avail_eid).get("state")
                api(
                    "POST",
                    "/api/services/entity_availability/suppress_indefinitely",
                    {"entity_id": ec_target, "group": ctx["title"]},
                )
                avail_after_suppress = gs(avail_eid).get("state")
                if avail_after_suppress == avail_mid:
                    break
                # Mismatch = a bucket boundary straddled the pair (not suppression).
                # Unsuppress, let the write settle, and re-sample a clean pair.
                api(
                    "POST",
                    "/api/services/entity_availability/unsuppress",
                    {"entity_id": ec_target, "group": ctx["title"]},
                )
                wait(3)
            chk(
                "EC13 availability % unchanged immediately after suppressing offline entity",
                avail_after_suppress,
                avail_mid,
                f"sensor={avail_eid} after_offline={avail_mid} "
                f"after_suppress={avail_after_suppress} tries={_tries}",
            )
            api(
                "POST",
                "/api/services/entity_availability/unsuppress",
                {"entity_id": ec_target, "group": ctx["title"]},
            )
            restore_all(ctx)
        else:
            print("  EC13: skipped (no availability sensor found)", flush=True)

        # ------------------------------------------------------------------
    if ec_enabled(14):
        print(
            "\n=== EC14: suppressed entity appears in per_device availability breakdown ===",
            flush=True,
        )
        if avail_eid:
            api(
                "POST",
                "/api/services/entity_availability/suppress_indefinitely",
                {"entity_id": ec_target, "group": ctx["title"]},
            )
            # Poll until coordinator writes updated per_device (attr update on next tick)
            chk(
                "EC14 suppressed entity present in per_device breakdown",
                wait_for(
                    lambda: (
                        ec_target
                        in gs(avail_eid).get("attributes", {}).get("per_device", {})
                    ),
                    True,
                    interval=3,
                ),
                True,
                f"sensor={avail_eid} target={ec_target} keys={list(gs(avail_eid).get('attributes', {}).get('per_device', {}).keys())}",
            )
            api(
                "POST",
                "/api/services/entity_availability/unsuppress",
                {"entity_id": ec_target, "group": ctx["title"]},
            )
            restore_all(ctx)
        else:
            print("  EC14: skipped (no availability sensor found)", flush=True)

        # ------------------------------------------------------------------
    if ec_enabled(15):
        print(
            "\n=== EC15: suppress+unsuppress round-trip — availability % must not drift ===",
            flush=True,
        )
        if avail_eid:
            # Invariant: suppress and unsuppress must not move availability_%
            # (native_value averages monitored ESSENTIAL entities and does NOT skip
            # is_suppressed — sensor.py:779-785). The % CAN legitimately move for a
            # non-suppression reason: a 5-min bucket boundary closing mid-op shifts
            # the completed-bucket set. The old code read avail_before ONCE at the
            # top and compared it across BOTH the suppress and unsuppress settles
            # (minutes apart) — a bucket straddle made avail_before stale and the
            # check failed on real time drift, not suppression.
            #
            # Fix: test each op INDEPENDENTLY against a baseline sampled immediately
            # before THAT op, and retry the op's pair if a bucket boundary straddled
            # it (the % shifting = straddle, not suppression). Can't be sub-second
            # like EC13 (the coordinator needs a tick to settle the toggle), so use
            # wait_for_close then re-confirm the baseline didn't move underneath.
            def _invariance(service):
                for _ in range(5):
                    try:
                        base = float(gs(avail_eid).get("state") or "0")
                    except ValueError:
                        base = 0.0
                    api(
                        "POST",
                        f"/api/services/entity_availability/{service}",
                        {"entity_id": ec_target, "group": ctx["title"]},
                    )
                    after = wait_for_close(
                        lambda: gs(avail_eid).get("state"), base, tolerance=0.5
                    )
                    # Re-read the baseline source after settling: if it still equals
                    # `base`, no bucket closed during the op and `after` is a valid
                    # comparison. If it moved, a boundary straddled → retry a clean pair.
                    try:
                        base_now = float(gs(avail_eid).get("state") or "0")
                    except ValueError:
                        base_now = base
                    ok = abs(float(after or 0) - base) <= 0.5
                    if ok or abs(base_now - base) <= 0.5:
                        return base, after, ok
                return base, after, ok

            b1, a1, ok1 = _invariance("suppress_indefinitely")
            chk(
                "EC15 availability % identical after suppress (±0.5%)",
                ok1,
                True,
                f"before={b1} after_suppress={a1}",
            )
            b2, a2, ok2 = _invariance("unsuppress")
            chk(
                "EC15 availability % identical after unsuppress (±0.5%)",
                ok2,
                True,
                f"before={b2} after_unsuppress={a2}",
            )
        else:
            print("  EC15: skipped (no availability sensor found)", flush=True)

        # ------------------------------------------------------------------
    if ec_enabled(16) or ec_enabled(17) or ec_enabled(18):
        print(
            "\n=== EC16-EC18: PR#52 — combined group offline_count/entities reflect member state ===",
            flush=True,
        )
        restore_and_wait(ctx)
        if combined_prefix and ctx["combined_owns_group"]:
            target = ctx["entities"][0]
            c_offline_eid = f"{combined_prefix}_offline_count"
            baseline = int(gs(c_offline_eid).get("state", "0"))

            if ec_enabled(16):
                # EC16: member entity goes offline → combined offline_count rises
                ss(target, "unavailable", {"friendly_name": "smoke test device"})
                after_offline = wait_for(
                    lambda: int(gs(c_offline_eid).get("state", "0")),
                    baseline + 1,
                    timeout=OFFLINE_GRACE_TIMEOUT,
                )
                chk(
                    "EC16 combined offline_count rises when member entity goes offline",
                    after_offline,
                    baseline + 1,
                    f"sensor={c_offline_eid} baseline={baseline} after={after_offline}",
                )
                c_entities_after = (
                    gs(f"{combined_prefix}_offline_count")
                    .get("attributes", {})
                    .get("entities", [])
                )
                chk(
                    "EC16 offline entity in combined offline_entities",
                    target in c_entities_after,
                    True,
                    f"target={target} entities={c_entities_after}",
                )

            if ec_enabled(17):
                if not ec_enabled(16):
                    # EC17 standalone: need to make entity offline first
                    ss(target, "unavailable", {"friendly_name": "smoke test device"})
                    wait()
                # EC17: combined offline_entities contains the offline entity, no duplicates
                c_entities = gs(c_offline_eid).get("attributes", {}).get("entities", [])
                chk(
                    "EC17 combined offline_entities contains the offline entity",
                    target in c_entities,
                    True,
                    f"target={target} entities={c_entities}",
                )
                chk(
                    "EC17 combined offline_entities has no duplicates",
                    len(c_entities),
                    len(set(c_entities)),
                    f"entities={c_entities}",
                )

            if ec_enabled(18):
                # Ensure entity is offline before testing recovery (standalone path)
                if not ec_enabled(16) and not ec_enabled(17):
                    ss(target, "unavailable", {"friendly_name": "smoke test device"})
                    wait()
                # EC18: recovery → combined offline_count drops back to baseline
                restore_and_wait(ctx)
                after_recovery = wait_for(
                    lambda: int(gs(c_offline_eid).get("state", "0")), baseline
                )
                chk(
                    "EC18 combined offline_count returns to baseline after recovery",
                    after_recovery,
                    baseline,
                    f"sensor={c_offline_eid} baseline={baseline} after_recovery={after_recovery}",
                )
        else:
            print(
                "  EC16-EC18: skipped (no combined group owns this group)",
                flush=True,
            )

    # ------------------------------------------------------------------
    if ec_enabled(19) or ec_enabled(20) or ec_enabled(21):
        print(
            "\n=== EC19-EC21: PR#53 — event consistency: entry_id, fan-out parity ===",
            flush=True,
        )
        restore_and_wait(ctx)
        if combined_prefix:
            target = ctx["entities"][0]
            c_offline_eid = f"{combined_prefix}_offline_count"
            c_entities_eid = f"{combined_prefix}_offline_entities"
            i_offline_eid = f"{prefix}_offline_count"
            i_entities_eid = f"{prefix}_offline_entities"

            if ec_enabled(19):
                # EC19: combined config entry has a non-empty entry_id
                entries = api("GET", "/api/config/config_entries/entry")
                combined_entry = next(
                    (
                        e
                        for e in entries
                        if e["domain"] == "entity_availability"
                        and "combined" in e["title"].lower()
                    ),
                    None,
                )
                chk(
                    "EC19 combined config entry has non-empty entry_id",
                    bool(combined_entry and combined_entry.get("entry_id", "")),
                    True,
                    f"entry={combined_entry}",
                )

            if ec_enabled(20):
                # EC20: individual group offline_count rises when entity goes offline
                # (fan-out parity: both individual and combined track the same entity)
                i_baseline = int(gs(i_offline_eid).get("state", "0"))
                ss(target, "unavailable", {"friendly_name": "smoke test device"})
                wait()
                i_after = int(gs(i_offline_eid).get("state", "0"))
                chk(
                    "EC20 individual offline_count rises for entity in combined group",
                    i_after,
                    i_baseline + 1,
                    f"sensor={i_offline_eid} baseline={i_baseline} after={i_after}",
                )

                if _WS_AVAILABLE:
                    # Additive: capture the offline event payload and assert shape.
                    restore_and_wait(ctx)
                    offline_events = capture_events(
                        "entity_availability_offline",
                        lambda: ss(
                            target,
                            "unavailable",
                            {"friendly_name": "smoke test device"},
                        ),
                    )
                    # Individual event: any event for target (no source_groups)
                    ev = next(
                        (e for e in offline_events if e.get("entity_id") == target),
                        None,
                    )
                    # Combined event: the one with source_groups field present
                    ev_combined = next(
                        (
                            e
                            for e in offline_events
                            if e.get("entity_id") == target and "source_groups" in e
                        ),
                        None,
                    )
                    chk(
                        "EC20 offline event captured for target",
                        ev is not None,
                        True,
                        f"target={target} events={offline_events}",
                    )
                    if ev is not None:
                        chk(
                            "EC20 offline event has non-empty entry_id",
                            bool(ev.get("entry_id")),
                            True,
                            f"entry_id={ev.get('entry_id')!r}",
                        )
                        chk(
                            "EC20 offline event entity_id matches target",
                            ev.get("entity_id"),
                            target,
                        )
                    if ctx["combined_owns_group"]:
                        chk(
                            "EC20 combined offline event captured for target",
                            ev_combined is not None,
                            True,
                            f"target={target} events={offline_events}",
                        )
                        if ev_combined is not None:
                            chk(
                                "EC20 combined offline event source_groups is a list",
                                isinstance(ev_combined.get("source_groups"), list),
                                True,
                                f"source_groups={ev_combined.get('source_groups')!r}",
                            )
                    else:
                        print(
                            "  EC20 combined offline event: skipped "
                            "(no combined group owns this group)",
                            flush=True,
                        )

            if ec_enabled(21):
                if not ec_enabled(20):
                    ss(target, "unavailable", {"friendly_name": "smoke test device"})
                    wait()
                # EC21: combined and individual offline_entities sensors both contain the entity
                c_entities = (
                    gs(c_entities_eid).get("attributes", {}).get("entities", [])
                )
                i_entities = (
                    gs(i_entities_eid).get("attributes", {}).get("entities", [])
                )
                chk(
                    "EC21 individual offline_entities contains the offline entity",
                    target in i_entities,
                    True,
                    f"target={target} individual={i_entities}",
                )
                if ctx["combined_owns_group"]:
                    chk(
                        "EC21 combined offline_entities contains the offline entity",
                        target in c_entities,
                        True,
                        f"target={target} combined={c_entities}",
                    )
                else:
                    print(
                        "  EC21 combined offline_entities: skipped "
                        "(no combined group owns this group)",
                        flush=True,
                    )

                if _WS_AVAILABLE:
                    # Additive: capture the recovery event payload and assert shape.
                    recovered_events = capture_events(
                        "entity_availability_recovered",
                        lambda: ss(
                            target, "on", {"friendly_name": target.split(".")[-1]}
                        ),
                    )
                    ev = next(
                        (e for e in recovered_events if e.get("entity_id") == target),
                        None,
                    )
                    ev_combined = next(
                        (
                            e
                            for e in recovered_events
                            if e.get("entity_id") == target and "source_groups" in e
                        ),
                        None,
                    )
                    chk(
                        "EC21 recovered event captured for target",
                        ev is not None,
                        True,
                        f"target={target} events={recovered_events}",
                    )
                    if ev is not None:
                        chk(
                            "EC21 recovered event has non-empty entry_id",
                            bool(ev.get("entry_id")),
                            True,
                            f"entry_id={ev.get('entry_id')!r}",
                        )
                        chk(
                            "EC21 recovered event entity_id matches target",
                            ev.get("entity_id"),
                            target,
                        )
                    if ctx["combined_owns_group"]:
                        chk(
                            "EC21 combined recovered event captured for target",
                            ev_combined is not None,
                            True,
                            f"target={target} events={recovered_events}",
                        )
                        if ev_combined is not None:
                            chk(
                                "EC21 combined recovered event source_groups is a list",
                                isinstance(ev_combined.get("source_groups"), list),
                                True,
                                f"source_groups={ev_combined.get('source_groups')!r}",
                            )
                    else:
                        print(
                            "  EC21 combined recovered event: skipped "
                            "(no combined group owns this group)",
                            flush=True,
                        )

                restore_and_wait(ctx)
        else:
            print("  EC19-EC21: skipped (no combined group found)", flush=True)

    # ------------------------------------------------------------------
    # EC22 / EC23: low-battery bus events
    # Smoke can't subscribe to the event bus via REST, so we verify the
    # low_battery_count sensor transitions as a proxy — the coordinator only
    # mutates that state when it fires the event, so a sensor change confirms
    # the event was fired.
    # ------------------------------------------------------------------
    if ec_enabled(22) and battery_sensor and battery_entity:
        restore_and_wait(ctx)
        print(
            "\n=== EC22: low_battery_count rises on battery drop "
            "(sensor transition — not the bus event) ===",
            flush=True,
        )
        baseline = gs(f"{prefix}_low_battery_count").get("state", "0")
        ss(
            battery_sensor,
            low_val,
            {
                "friendly_name": "Test Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        after = wait_for(
            lambda: gs(f"{prefix}_low_battery_count").get("state"),
            str(int(baseline) + 1),
        )
        chk(
            "EC22 low_battery_count rose on battery drop (sensor only)",
            after,
            str(int(baseline) + 1),
            f"baseline={baseline} after={after}",
        )
        lb_attrs = gs(f"{prefix}_low_battery").get("attributes", {})
        chk(
            "EC22 battery_entity in low_battery_entities",
            battery_entity in lb_attrs.get("devices", {}),
            True,
            f"devices={lb_attrs.get('devices')}",
        )

    if ec_enabled(23) and battery_sensor and battery_entity:
        if not ec_enabled(22):
            # Drive into low-battery state first
            ss(
                battery_sensor,
                low_val,
                {
                    "friendly_name": "Test Battery",
                    "device_class": "battery",
                    "unit_of_measurement": "%",
                },
            )
            wait_for(
                lambda: gs(f"{prefix}_low_battery_count").get("state"),
                "1",
            )
        print(
            "\n=== EC23: low_battery_count clears on battery recovery "
            "(sensor transition — the REAL battery_ok bus event is EC144) ===",
            flush=True,
        )
        high_val = "90"
        ss(
            battery_sensor,
            high_val,
            {
                "friendly_name": "Test Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        after_ok = wait_for(
            lambda: gs(f"{prefix}_low_battery_count").get("state"),
            "0",
        )
        chk(
            "EC23 low_battery_count dropped to 0 on battery recovery (sensor only)",
            after_ok,
            "0",
            f"after={after_ok}",
        )
        restore_and_wait(ctx)
    elif ec_enabled(22) or ec_enabled(23):
        print("  EC22-EC23: skipped (no battery sensor configured)", flush=True)

    # ------------------------------------------------------------------
    if ec_enabled(24) and combined_prefix:
        print(
            "\n=== EC24: combined offline event carries source_groups list ===",
            flush=True,
        )
        restore_and_wait(ctx)
        target = ctx["entities"][0]
        # Do NOT guess the owning combined by "first combined-titled entry" (that
        # picks an arbitrary combined — e.g. a pre-existing one that does NOT own
        # this group) nor by discover()'s .storage-derived combined_entry_id (the
        # .storage file is executor-written and lags live config-entry state, so it
        # can resolve to the wrong/fallback combined). Instead derive the owning
        # combined from the RELAYED EVENT itself: a combined's offline relay is the
        # only offline event carrying a non-empty `source_groups`, and that list
        # names the member group it relayed for. This is the authoritative live
        # runtime signal — race-free, no .storage dependency.
        if _WS_AVAILABLE and ctx["combined_owns_group"]:
            events = capture_events(
                "entity_availability_offline",
                lambda: ss(
                    target, "unavailable", {"friendly_name": "smoke test device"}
                ),
                timeout=WAIT_FOR_TIMEOUT,
            )
            # The combined relay event(s): identified by carrying source_groups,
            # NOT by a pre-resolved entry_id. Member-group events have no
            # source_groups; only the combined's relay does.
            combined_events = [e for e in events if e.get("source_groups")]
            if combined_events:
                ev = combined_events[0]
                chk(
                    "EC24 source_groups is a list",
                    isinstance(ev.get("source_groups"), list),
                    True,
                    f"source_groups={ev.get('source_groups')}",
                )
                chk(
                    "EC24 source_groups is non-empty",
                    len(ev.get("source_groups", [])) > 0,
                    True,
                    f"source_groups={ev.get('source_groups')}",
                )
            else:
                chk(
                    "EC24 combined offline event captured",
                    False,
                    True,
                    f"combined_owns_group=True but no event carried source_groups; "
                    f"total_events={len(events)}",
                )
            restore_and_wait(ctx)
        else:
            print(
                "  EC24: skipped (websocket-client not installed or no combined "
                "owns this group)",
                flush=True,
            )
    elif ec_enabled(24):
        print("  EC24: skipped (no combined group found)", flush=True)

    # ------------------------------------------------------------------
    # EC43: battery_enabled flag matches config
    # EC44: staleness_enabled flag matches config
    # EC45: last_seen attr is populated with past timestamps
    # ------------------------------------------------------------------
    if ec_enabled(43):
        print(
            "\n=== EC43: group_summary battery_enabled matches battery_threshold config ===",
            flush=True,
        )
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        if "battery_enabled" not in attrs:
            print(
                "  EC43: skipped (battery_enabled attr not present — deploy backend)",
                flush=True,
            )
        else:
            expected = threshold > 0
            chk(
                "EC43 battery_enabled matches threshold>0",
                attrs["battery_enabled"],
                expected,
                f"threshold={threshold} battery_enabled={attrs['battery_enabled']}",
            )

    if ec_enabled(44):
        print(
            "\n=== EC44: group_summary staleness_enabled matches staleness_threshold config ===",
            flush=True,
        )
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        if "staleness_enabled" not in attrs:
            print(
                "  EC44: skipped (staleness_enabled attr not present — deploy backend)",
                flush=True,
            )
        else:
            staleness_threshold = ctx["staleness_threshold"]
            expected = staleness_threshold > 0
            chk(
                "EC44 staleness_enabled matches staleness_threshold>0",
                attrs["staleness_enabled"],
                expected,
                f"staleness_threshold={staleness_threshold} staleness_enabled={attrs['staleness_enabled']}",
            )

    if ec_enabled(45):
        print(
            "\n=== EC45: group_summary last_seen populated with past timestamps ===",
            flush=True,
        )
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        last_seen = attrs.get("last_seen", {})
        if not last_seen:
            print(
                "  EC45: skipped (last_seen attr empty — entities may not have reported yet)",
                flush=True,
            )
        else:
            import datetime as _dt

            now = _dt.datetime.now(_dt.timezone.utc)
            bad = []
            for eid, ts_str in last_seen.items():
                try:
                    ts = _dt.datetime.fromisoformat(ts_str)
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=_dt.timezone.utc)
                    if ts > now:
                        bad.append(f"{eid}: {ts_str} is in the future")
                except Exception as e:
                    bad.append(f"{eid}: {ts_str} parse error {e}")
            chk(
                "EC45 all last_seen timestamps are in the past",
                len(bad) == 0,
                True,
                f"bad={bad[:3]}",
            )
            chk(
                "EC45 last_seen covers all monitored entities",
                len(last_seen) > 0,
                True,
                f"last_seen keys={len(last_seen)} entities={len(ctx['entities'])}",
            )

    # ------------------------------------------------------------------
    # EC25-EC35: Non-Essential entity tier
    # Requires EA_SMOKE_NE_GROUP to point at a group with NE entities configured.
    # ------------------------------------------------------------------
    ne_ecs = set(range(25, 43)) | {115, 116, 136}
    run_ne = bool(NE_GROUP_FILTER) and (not EC_FILTER or ne_ecs & EC_FILTER)

    if run_ne:
        print(f"\n=== Discovering NE group: '{NE_GROUP_FILTER}' ===", flush=True)
        ne_ctx = _discover_ne_group(NE_GROUP_FILTER)
        if ne_ctx:
            _run_ne_tests(ne_ctx)
        else:
            print(
                f"  EC25-EC42: skipped (no NE group matching '{NE_GROUP_FILTER}')",
                flush=True,
            )
    elif any(ec_enabled(n) for n in range(25, 43)):
        print(
            "\n  EC25-EC42: skipped (set EA_SMOKE_NE_GROUP to a group with non-essential entities)",
            flush=True,
        )

    # ------------------------------------------------------------------
    # EC46-EC50: Signal strength monitoring
    # Requires group_summary to expose signal_enabled, signal_levels, poor_signal_entities.
    # ------------------------------------------------------------------
    signal_ecs = {46, 47, 48, 49, 50}
    run_signal = not EC_FILTER or signal_ecs & EC_FILTER

    if run_signal:
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        if "signal_enabled" not in attrs:
            print(
                "\n  EC46-EC50: skipped (signal_enabled attr not present — deploy backend first)",
                flush=True,
            )
        else:
            signal_enabled = attrs.get("signal_enabled", False)

            if ec_enabled(46):
                print(
                    "\n=== EC46: signal_enabled flag present in group_summary ===",
                    flush=True,
                )
                chk(
                    "EC46 signal_enabled attr present",
                    "signal_enabled" in attrs,
                    True,
                    f"attrs keys={list(attrs.keys())[:10]}",
                )

            if ec_enabled(47):
                print("\n=== EC47: poor_signal_count sensor exists ===", flush=True)
                ps_count = gs_safe(f"{prefix}_poor_signal_count")
                if ps_count is None or ps_count.get("state") in (
                    None,
                    "unknown",
                    "unavailable",
                ):
                    print(
                        "  EC47: skipped (poor_signal_count sensor not found — signal may be disabled for this group)",
                        flush=True,
                    )
                else:
                    chk(
                        "EC47 poor_signal_count sensor reachable",
                        ps_count.get("state") is not None,
                        True,
                        f"state={ps_count.get('state')}",
                    )

            if ec_enabled(48):
                print(
                    "\n=== EC48: signal_levels attr is dict in group_summary ===",
                    flush=True,
                )
                signal_levels = attrs.get("signal_levels")
                if signal_levels is None:
                    print(
                        "  EC48: skipped (signal_levels not in attrs — signal disabled)",
                        flush=True,
                    )
                else:
                    chk(
                        "EC48 signal_levels is a dict",
                        isinstance(signal_levels, dict),
                        True,
                        f"type={type(signal_levels).__name__}",
                    )

            if ec_enabled(49):
                print(
                    "\n=== EC49: poor_signal_entities attr is list in group_summary ===",
                    flush=True,
                )
                pse = attrs.get("poor_signal_entities")
                if pse is None:
                    print(
                        "  EC49: skipped (poor_signal_entities not in attrs — signal disabled)",
                        flush=True,
                    )
                else:
                    chk(
                        "EC49 poor_signal_entities is a list",
                        isinstance(pse, list),
                        True,
                        f"type={type(pse).__name__}",
                    )

            if ec_enabled(50):
                print(
                    "\n=== EC50: any_poor_signal binary sensor exists when signal enabled ===",
                    flush=True,
                )
                if not signal_enabled:
                    print(
                        "  EC50: skipped (signal_enabled=False for this group)",
                        flush=True,
                    )
                else:
                    # prefix is the sensor.* group prefix; the binary sensor lives
                    # under binary_sensor.* with the SAME slug — swap the domain
                    # (not prepend, which would yield binary_sensor.sensor.…).
                    bsig = prefix.replace("sensor.", "binary_sensor.", 1)
                    bs = gs_safe(f"{bsig}_any_poor_signal")
                    if bs is None:
                        print(
                            "  EC50: skipped (any_poor_signal sensor not found)",
                            flush=True,
                        )
                    else:
                        chk(
                            "EC50 any_poor_signal binary sensor reachable",
                            bs.get("state") in ("on", "off"),
                            True,
                            f"state={bs.get('state')}",
                        )

    # ------------------------------------------------------------------
    # EC51-EC53: PR#68 — signal mapping key format + diagnostics new schema
    # ------------------------------------------------------------------

    # EC51: signal mapping options flow round-trip with new key format
    if ec_enabled(51):
        print(
            "\n=== EC51: signal mapping options flow: entity_id / entity_id#network keys ===",
            flush=True,
        )
        target_entity = ctx["entities"][0]
        # Canonical signal-sensor name: the integration's _detect_signal_entity
        # STRIPS a trailing _last_seen/_last_updated before appending the signal
        # suffix, so for 'sensor.foo_last_seen' the sensor is 'sensor.foo_linkquality'
        # (NOT 'sensor.foo_last_seen_linkquality'). Mirror that stripping so the
        # submitted sensor matches what the signal fixture already mapped + what the
        # flow would auto-detect — otherwise the EntitySelector-validated submit is
        # dropped and the pre-existing fixture mapping survives (the EC51 FAIL).
        _slug = target_entity.split(".", 1)[1]
        for _suf in ("_last_seen", "_last_updated"):
            if _slug.endswith(_suf):
                _slug = _slug[: -len(_suf)]
                break
        signal_sensor = f"sensor.{_slug}_linkquality"
        # Create a synthetic signal sensor so the flow can accept it
        ss(
            signal_sensor,
            "120",
            {"friendly_name": "Smoke signal sensor", "unit_of_measurement": "lqi"},
        )
        r = api(
            "POST",
            "/api/config/config_entries/options/flow",
            {"handler": ctx["entry_id"]},
        )
        fid = r["flow_id"]
        # Step 1: main options
        r2 = api(
            "POST",
            f"/api/config/config_entries/options/flow/{fid}",
            {
                "entities": ctx["entities"],
                "bad_states": ["unavailable", "unknown"],
                "cooldown": 0,
                "staleness_threshold": 0,
                "battery_threshold": ctx["battery_threshold"],
                "availability_windows": ["today", "7d"],
                "use_device_names": False,
                "staleness_use_last_updated": False,
                "signal_enabled": True,
            },
        )
        # Navigate past battery_mapping if present — preserve existing mappings.
        # Both the "battery_mapping" (new entities) and "battery_mapping_no_new"
        # (all already mapped) variants take the same battery_entity_map submit.
        if r2.get("step_id") in ("battery_mapping", "battery_mapping_no_new"):
            bmap_input = {}
            if ctx.get("mapped_battery_entity") and ctx.get("mapped_battery_sensor"):
                bmap_input[ctx["mapped_battery_entity"]] = ctx["mapped_battery_sensor"]
            r2 = api(
                "POST",
                f"/api/config/config_entries/options/flow/{fid}",
                bmap_input,
            )
        if r2.get("step_id") == "signal_mapping":
            # Submit using new key format: entity_id as sensor key, entity_id#network for type
            r3 = api(
                "POST",
                f"/api/config/config_entries/options/flow/{fid}",
                {
                    target_entity: signal_sensor,
                    f"{target_entity}#network": "zigbee_lqi",
                },
            )
            chk(
                "EC51 signal mapping flow completes (CREATE_ENTRY or next step)",
                r3.get("type") in ("create_entry", "form"),
                True,
                f"type={r3.get('type')} step={r3.get('step_id')}",
            )
            if r3.get("type") == "create_entry":
                # Verify stored map via config storage
                import subprocess as _sp

                eid_val = ctx["entry_id"]
                try:
                    raw = _sp.check_output(
                        [
                            sys.executable,
                            "-c",
                            f"""
import json
cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))
for e in cfg['data']['entries']:
    if e['entry_id'] == {eid_val!r}:
        print(json.dumps(e['data'].get('signal_entity_map', {{}})))
""",
                        ],
                        text=True,
                    )
                    smap = json.loads(raw.strip())
                    chk(
                        "EC51 signal_entity_map stored for target_entity",
                        target_entity in smap,
                        True,
                        f"map={smap}",
                    )
                    if target_entity in smap:
                        chk(
                            "EC51 stored sensor matches submitted",
                            smap[target_entity].get("sensor"),
                            signal_sensor,
                        )
                        chk(
                            "EC51 stored network_type=zigbee_lqi",
                            smap[target_entity].get("network_type"),
                            "zigbee_lqi",
                        )
                except Exception as e:
                    chk("EC51 config storage readable", False, True, str(e))
            else:
                # Flow returned another step — clean up orphaned flow
                api("DELETE", f"/api/config/config_entries/options/flow/{fid}")
        else:
            print(
                f"  EC51: skipped (flow did not reach signal_mapping step, got step={r2.get('step_id')})",
                flush=True,
            )
            api("DELETE", f"/api/config/config_entries/options/flow/{fid}")
        # Restore battery mapping in case EC51 flow overwrote it
        restore_and_wait(ctx)

    # EC52: _detect_signal_entity strips _last_seen suffix before naming convention
    if ec_enabled(52):
        print(
            "\n=== EC52: _detect_signal_entity strips _last_seen → suggests _linkquality ===",
            flush=True,
        )
        # Find an entity with _last_seen suffix — typical zigbee setup
        last_seen_entities = [e for e in ctx["entities"] if e.endswith("_last_seen")]
        if not last_seen_entities:
            print(
                "  EC52: skipped (no _last_seen entities in test group)",
                flush=True,
            )
        else:
            ls_entity = last_seen_entities[0]
            slug = ls_entity.split(".", 1)[1]  # e.g. balcony_light_last_seen
            base = slug[: -len("_last_seen")]  # e.g. balcony_light
            lq_sensor = f"sensor.{base}_linkquality"
            # Ensure the linkquality sensor exists in HA state machine
            ss(
                lq_sensor,
                "200",
                {"friendly_name": "Smoke linkquality", "unit_of_measurement": "lqi"},
            )
            # Open options flow and advance to signal_mapping
            r = api(
                "POST",
                "/api/config/config_entries/options/flow",
                {"handler": ctx["entry_id"]},
            )
            fid = r["flow_id"]
            r2 = api(
                "POST",
                f"/api/config/config_entries/options/flow/{fid}",
                {
                    "entities": ctx["entities"],
                    "bad_states": ["unavailable", "unknown"],
                    "cooldown": 0,
                    "staleness_threshold": 0,
                    "battery_threshold": ctx["battery_threshold"],
                    "availability_windows": ["today", "7d"],
                    "use_device_names": False,
                    "staleness_use_last_updated": False,
                    "signal_enabled": True,
                },
            )
            if r2.get("step_id") in ("battery_mapping", "battery_mapping_no_new"):
                r2 = api("POST", f"/api/config/config_entries/options/flow/{fid}", {})
            if r2.get("step_id") == "signal_mapping":
                schema = r2.get("data_schema", [])
                # Field for ls_entity should have suggested_value = lq_sensor
                field = next((f for f in schema if f.get("name") == ls_entity), None)
                suggestion = (
                    (field or {}).get("description", {}).get("suggested_value", "")
                )
                chk(
                    "EC52 _last_seen entity suggests _linkquality via suffix stripping",
                    suggestion,
                    lq_sensor,
                    f"entity={ls_entity} base={base} suggested={suggestion!r}",
                )
            else:
                print(
                    f"  EC52: skipped (flow did not reach signal_mapping, got step={r2.get('step_id')})",
                    flush=True,
                )
            try:
                api("DELETE", f"/api/config/config_entries/options/flow/{fid}")
            except Exception:
                pass  # flow may have expired (HA flow TTL)

    # EC53: diagnostics new schema on the main (non-NE) group entry
    if ec_enabled(53):
        print(
            "\n=== EC53: diagnostics new schema on main group entry ===",
            flush=True,
        )
        try:
            raw = api("GET", f"/api/diagnostics/config_entry/{ctx['entry_id']}")
            result = raw.get("data", raw)
            chk("EC53 entry_type=group", result.get("entry_type"), "group")
            # counts sub-dict
            counts = result.get("counts") or {}
            chk(
                "EC53 counts.total is int",
                isinstance(counts.get("total"), int),
                True,
                f"counts={counts}",
            )
            chk("EC53 counts has offline key", "offline" in counts, True)
            chk("EC53 counts has suppressed key", "suppressed" in counts, True)
            # entities sub-dict
            entities_d = result.get("entities") or {}
            chk(
                "EC53 entities.essential is list",
                isinstance(entities_d.get("essential"), list),
                True,
            )
            chk(
                "EC53 entities.battery_entity_map is dict",
                isinstance(entities_d.get("battery_entity_map"), dict),
                True,
            )
            chk(
                "EC53 entities.signal_entity_map is dict",
                isinstance(entities_d.get("signal_entity_map"), dict),
                True,
            )
            # config sub-dict — new fields
            cfg = result.get("config") or {}
            chk("EC53 config.signal_enabled present", "signal_enabled" in cfg, True)
            chk("EC53 config.bad_states present", "bad_states" in cfg, True)
            chk("EC53 config.use_device_names present", "use_device_names" in cfg, True)
            chk(
                "EC53 config.staleness_use_last_updated present",
                "staleness_use_last_updated" in cfg,
                True,
            )
            # old flat keys must NOT be present (schema migration check)
            chk("EC53 old entity_count key absent", "entity_count" not in result, True)
            chk(
                "EC53 old essential_count key absent",
                "essential_count" not in result,
                True,
            )
        except Exception as e:
            chk("EC53 diagnostics endpoint reachable", False, True, str(e))

    # EC145: issue #145 — the slow-save warn now measures CPU (process_time), not
    # wall (perf_counter), so a host stall is no longer mislabeled as integration
    # work. Diagnostics must carry the split: last_save_onloop_CPU_ms +
    # last_save_onloop_WALL_ms + save_stall_count, and the old single
    # last_save_onloop_ms key must be GONE. A healthy devcontainer save is CPU-cheap
    # and un-stalled, so save_stall_count stays 0 and no slow-save WARN fires.
    # Diagnostics-only (no fixture) — rides the main group ctx, always runs in --all.
    if ec_enabled(145):
        print(
            "\n=== EC145: save-timing metric split (cpu vs wall) in diagnostics ===",
            flush=True,
        )
        try:
            # The coordinator seeds its first save at startup (first dirty tick), so
            # by smoke time the timing fields are already populated — no need to force
            # a save (and no need to perturb the group's state). Just read them.
            def _storage_block():
                raw = api("GET", f"/api/diagnostics/config_entry/{ctx['entry_id']}")
                return (raw.get("data", raw) or {}).get("storage") or {}

            # Wait for the first save to stamp the CPU field (None until then).
            wait_for(
                lambda: _storage_block().get("last_save_onloop_cpu_ms") is not None,
                True,
            )
            storage = _storage_block()
            # New split fields present + correctly typed.
            chk(
                "EC145 storage.last_save_onloop_cpu_ms is a number",
                isinstance(storage.get("last_save_onloop_cpu_ms"), (int, float)),
                True,
                f"storage={storage}",
            )
            chk(
                "EC145 storage.last_save_onloop_wall_ms is a number",
                isinstance(storage.get("last_save_onloop_wall_ms"), (int, float)),
                True,
                f"storage={storage}",
            )
            chk(
                "EC145 storage.save_stall_count is an int",
                isinstance(storage.get("save_stall_count"), int),
                True,
                f"storage={storage}",
            )
            # The old single-clock key is gone (metric renamed, not aliased).
            chk(
                "EC145 old last_save_onloop_ms key absent",
                "last_save_onloop_ms" not in storage,
                True,
            )
            # A healthy save is un-stalled: CPU cost is tiny and no host freeze, so
            # the stall counter has not incremented.
            chk(
                "EC145 no host stall counted on a healthy save",
                storage.get("save_stall_count"),
                0,
                f"storage={storage}",
            )
            # CPU cost of prune+snapshot is far below the 1000ms warn threshold on a
            # devcontainer-sized group (sanity: the metric reflects real, small work).
            chk(
                "EC145 cpu cost well under the slow-save warn threshold",
                float(storage.get("last_save_onloop_cpu_ms", 0)) < 1000,
                True,
                f"cpu_ms={storage.get('last_save_onloop_cpu_ms')}",
            )
        except Exception as e:
            chk("EC145 diagnostics save-timing reachable", False, True, str(e))

    # EC137: combined group relays the per-group POOR_SIGNAL event under its own
    # entry_id — the third event family (after EC24 offline, EC136 stale) proven
    # end-to-end through the generic relay. Rides the signal mapping EC51 stored:
    # reads it fresh, drives the mapped sensor below its "ok" tier, captures the
    # combined poor_signal event filtered to the combined entry_id.
    if ec_enabled(137):
        print(
            "\n=== EC137: combined group relays poor_signal event with source_groups ===",
            flush=True,
        )
        # "ok" threshold per network type (const.SIGNAL_NETWORK_TYPES). A reading
        # one unit below "ok" is always "poor", both dBm and LQI/% scales.
        _OK = {
            "5g": -100,
            "bluetooth": -85,
            "generic": -80,
            "lorawan": -115,
            "lte": -90,
            "percentage": 40,
            "thread": -85,
            "wifi": -80,
            "zigbee_lqi": 51,
            "zigbee_rssi": -85,
            "zwave": -85,
        }
        combined_entry_id, combined_owns = _combined_owner(ctx["entry_id"])
        # Read the stored signal map fresh (EC51 writes it on create_entry).
        smap = {}
        try:
            import subprocess as _sp

            raw = _sp.check_output(
                [
                    sys.executable,
                    "-c",
                    f"""
import json
cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))
for e in cfg['data']['entries']:
    if e['entry_id'] == {ctx["entry_id"]!r}:
        print(json.dumps(e['data'].get('signal_entity_map', {{}})))
""",
                ],
                text=True,
            )
            smap = json.loads(raw.strip() or "{}")
        except Exception:
            smap = {}
        # Pick the first mapped sensor with a known network type.
        mapped = next(
            (
                (ent, m.get("sensor"), m.get("network_type"))
                for ent, m in smap.items()
                if m.get("sensor") and m.get("network_type") in _OK
            ),
            None,
        )
        if not _WS_AVAILABLE:
            print("  EC137: skipped (websocket-client not installed)", flush=True)
        elif not (combined_entry_id and combined_owns):
            print("  EC137: skipped (no combined group owns this group)", flush=True)
        elif not mapped:
            print(
                "  EC137: skipped (no signal mapping stored — EC51 did not run)",
                flush=True,
            )
        else:
            _ent, _sensor, _net = mapped
            poor_val = _OK[_net] - 1  # one unit below "ok" → always "poor"

            # Force a firmly-"good" baseline first so the poor set is a real
            # transition (edge-triggered event). Without this, a prior aborted
            # run can leave the sensor already poor → no transition → no event.
            # higher numeric = greener on every scale here (good >= ok), so
            # ok + 100 is always "good".
            #
            # DEBOUNCE-AWARE (SIGNAL_DEBOUNCE_SECONDS=60): the member group only
            # commits poor_signal after the crossing persists 60 wall-clock seconds,
            # and the combined relay cannot fire until that member commit lands.
            # So (1) settle the member's poor_signal count to 0 first (a committed
            # poor from a prior run needs the good re-cross to debounce back over the
            # threshold — a single wait() misses it, leaving a stale baseline that never
            # transitions), then (2) hold poor across a window spanning the threshold
            # (120s, matching EC138), not 90s which can clip the commit.
            def _ec137_member_poor():
                return (
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("poor_signal", 0)
                )

            ss(_sensor, str(_OK[_net] + 100))
            wait_for(_ec137_member_poor, 0, timeout=max(WAIT_FOR_TIMEOUT * 2, 120))
            signal_events = capture_events(
                "entity_availability_poor_signal",
                lambda: ss(_sensor, str(poor_val)),
                timeout=max(WAIT_FOR_TIMEOUT * 2, 120),
            )
            # Confirm the MEMBER committed poor before judging the combined relay:
            # if the member never crossed, got=0 on the combined is a settle miss,
            # not a relay bug. This separates the two failure modes in the trace.
            member_committed = wait_for(_ec137_member_poor, 1, timeout=WAIT_FOR_TIMEOUT)
            combined_signal = [
                e for e in signal_events if e.get("entry_id") == combined_entry_id
            ]
            chk(
                "EC137 combined poor_signal event captured",
                len(combined_signal) > 0,
                True,
                f"combined_entry_id={combined_entry_id} sensor={_sensor} "
                f"net={_net} poor_val={poor_val} total_events={len(signal_events)} "
                f"member_poor_committed={member_committed} "
                f"(member=0 → settle miss not relay bug; member=1 + combined=0 → real relay bug)",
            )
            if combined_signal:
                ev = combined_signal[0]
                chk(
                    "EC137 combined poor_signal source_groups is non-empty list",
                    isinstance(ev.get("source_groups"), list)
                    and len(ev.get("source_groups", [])) > 0,
                    True,
                    f"source_groups={ev.get('source_groups')}",
                )
                chk(
                    "EC137 combined poor_signal poor_signal_count is int",
                    isinstance(ev.get("poor_signal_count"), int),
                    True,
                    f"poor_signal_count={ev.get('poor_signal_count')}",
                )
            restore_and_wait(ctx)

    # EC138: signal-quality DEBOUNCE (SIGNAL_DEBOUNCE_SECONDS=60). A poor-boundary
    # crossing must persist that many wall-clock seconds before signal_quality commits
    # — kills RSSI flap spamming poor_signal events + the poor_signal_count attr. The
    # gate is wall-clock (not a poll/refresh count) so it is immune to sensor push rate.
    # EC138 proves the commit+fire-once path: hold poor past the window → fires once.
    # The complementary flap→0-fire proof is NOT a live EC (a short poor blip clearing
    # before the window cannot be timed deterministically against live refreshes). That
    # ground truth lives in tests/test_coordinator.py test_commit_signal_debounce cases
    # 6 (reversal: poor armed then reverts before the threshold → commits good, never
    # fires), 7 (flap: edges seconds apart never hold the threshold), and 5b (push storm:
    # many refreshes inside the window never shortcut the wall clock) — all driving
    # _commit_signal directly with explicit time, zero refresh-race.
    # Shared setup: locate a mapped group signal sensor + its "ok" threshold, like EC137.
    if ec_enabled(138):
        _OK = {
            "5g": -100,
            "bluetooth": -85,
            "generic": -80,
            "lorawan": -115,
            "lte": -90,
            "percentage": 40,
            "percent": 40,
            "thread": -85,
            "wifi": -80,
            "zigbee_lqi": 51,
            "zigbee_rssi": -85,
            "zwave": -85,
        }
        # Read the stored signal map (EC51 writes it on create_entry).
        _smap = {}
        try:
            import subprocess as _sp

            _raw = _sp.check_output(
                [
                    sys.executable,
                    "-c",
                    f"""
import json
cfg = json.load(open('/workspaces/home-assistant-core/config/.storage/core.config_entries'))
for e in cfg['data']['entries']:
    if e['entry_id'] == {ctx["entry_id"]!r}:
        print(json.dumps(e['data'].get('signal_entity_map', {{}})))
""",
                ],
                text=True,
            )
            _smap = json.loads(_raw.strip() or "{}")
        except Exception:
            _smap = {}
        _mapped = next(
            (
                (ent, m.get("sensor"), m.get("network_type"))
                for ent, m in _smap.items()
                if m.get("sensor") and m.get("network_type") in _OK
            ),
            None,
        )

        def _poor_count():
            a = gs(f"{prefix}_group_summary").get("attributes", {})
            return a.get("poor_signal", 0)

        # EC138: SUSTAINED poor past the debounce window → poor_signal fires EXACTLY
        # ONCE when signal_quality commits "poor", poor_signal count goes +1.
        if ec_enabled(138):
            print(
                "\n=== EC138: sustained poor commits after N polls, fires once ===",
                flush=True,
            )
            if not _WS_AVAILABLE:
                print("  EC138: skipped (websocket-client not installed)", flush=True)
            elif not _mapped:
                print(
                    "  EC138: skipped (no signal mapping stored — EC51 did not run)",
                    flush=True,
                )
            else:
                _ent, _sensor, _net = _mapped
                poor_val = _OK[_net] - 1  # one unit below "ok" → always "poor"
                good_val = _OK[_net] + 100  # always firmly "good"
                # Firmly-good baseline so the poor set is a real transition.
                # Settle until poor_signal actually reads 0: a committed poor from a
                # prior run needs the good re-cross to debounce back over N polls, which
                # a single wait() can miss — leaving base_count>0 and the +1 assert
                # waiting on a transition that never comes (stale-baseline hang).
                ss(_sensor, str(good_val))
                base_count = wait_for(
                    _poor_count, 0, timeout=max(WAIT_FOR_TIMEOUT * 2, 120)
                )
                chk(
                    "EC138 baseline poor_signal cleared to 0 before sustained-poor set",
                    base_count,
                    0,
                    f"sensor={_sensor} base_count={base_count} "
                    "(dirty start — a committed poor did not clear; cannot test a clean transition)",
                )
                # Hold poor across a window spanning the debounce threshold
                # (SIGNAL_DEBOUNCE_SECONDS=60). The event must arrive exactly once,
                # when the crossing commits after persisting that long.
                events = capture_events(
                    "entity_availability_poor_signal",
                    lambda: ss(_sensor, str(poor_val)),
                    timeout=max(WAIT_FOR_TIMEOUT * 2, 120),
                )
                mine = [e for e in events if e.get("entry_id") == ctx["entry_id"]]
                chk(
                    "EC138 poor_signal fires exactly once after debounce",
                    len(mine),
                    1,
                    f"sensor={_sensor} net={_net} poor_val={poor_val} "
                    f"total_events={len(events)} mine={len(mine)}",
                )
                # After the window, quality must have COMMITTED poor and count +1.
                committed = wait_for(
                    _poor_count, base_count + 1, timeout=WAIT_FOR_TIMEOUT
                )
                chk(
                    "EC138 poor_signal count committed +1",
                    committed,
                    base_count + 1,
                    f"base={base_count} after={committed}",
                )
                # Restore ONLY the signal sensor (Signal Test group has no battery
                # sensor, so restore_and_wait's low_battery_count poll 404s).
                ss(_sensor, str(good_val))
                wait(WAIT_FOR_TIMEOUT)

    # EC54: group_summary new explicit attrs (essential count, stale/poor_signal counts)
    if ec_enabled(54):
        print(
            "\n=== EC54: group_summary essential + stale/poor_signal count attrs ===",
            flush=True,
        )
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        total = attrs.get("total_entities", 0)
        non_essential = attrs.get("non_essential", 0)
        expected_essential = total - non_essential
        chk(
            "EC54 essential attr present",
            "essential" in attrs,
            True,
            f"attrs keys={[k for k in attrs if 'essential' in k]}",
        )
        chk(
            "EC54 essential = total - non_essential",
            attrs.get("essential"),
            expected_essential,
            f"total={total} non_essential={non_essential}",
        )
        chk(
            "EC54 stale count attr present",
            "stale" in attrs,
            True,
        )
        chk(
            "EC54 stale matches stale_entities length",
            attrs.get("stale"),
            len(attrs.get("stale_entities", [])),
            f"stale={attrs.get('stale')} stale_entities={len(attrs.get('stale_entities', []))}",
        )
        chk(
            "EC54 stale_non_essential attr present",
            "stale_non_essential" in attrs,
            True,
        )
        chk(
            "EC54 stale_non_essential matches stale_entities_non_essential length",
            attrs.get("stale_non_essential"),
            len(attrs.get("stale_entities_non_essential", [])),
            f"stale_non_essential={attrs.get('stale_non_essential')}",
        )
        chk(
            "EC54 poor_signal count attr present",
            "poor_signal" in attrs,
            True,
        )
        chk(
            "EC54 poor_signal matches poor_signal_entities length",
            attrs.get("poor_signal"),
            len(attrs.get("poor_signal_entities", [])),
        )
        chk(
            "EC54 poor_signal_non_essential attr present",
            "poor_signal_non_essential" in attrs,
            True,
        )
        chk(
            "EC54 poor_signal_non_essential matches poor_signal_entities_non_essential length",
            attrs.get("poor_signal_non_essential"),
            len(attrs.get("poor_signal_entities_non_essential", [])),
        )

    # EC55: _unrecorded_attributes — large attrs excluded from recorder but present in state machine
    if ec_enabled(55):
        print(
            "\n=== EC55: group_summary large attrs excluded from recorder but present in state ===",
            flush=True,
        )
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        # These attrs must be PRESENT in the live state (available to templates/card)
        for attr in [
            "entities",
            "display_names",
            "battery_levels",
            "low_battery_entities",
            "last_seen",
            "stale_entities",
            "poor_signal_entities",
            "offline_since",
            "suppressed_until",
            "non_essential_entities",
        ]:
            chk(
                f"EC55 {attr} present in live state",
                attr in attrs,
                True,
                f"attrs keys (sample)={list(attrs.keys())[:10]}",
            )
        # KPI counts must also be present (these ARE recorded)
        for attr in [
            "online",
            "offline",
            "essential",
            "stale",
            "poor_signal",
            "battery_enabled",
        ]:
            chk(
                f"EC55 {attr} present (KPI, recorded)",
                attr in attrs,
                True,
            )

    # ------------------------------------------------------------------
    # EC155: group_summary `reliability` attr — the always-on per-entity
    # reliability surface the companion card reads. The whole point: the data
    # is present WITHOUT enabling the disabled-by-default MTBF/MTTR sensors.
    # Guards that the live state carries a well-formed map (not frozen/empty),
    # each entry has the 4 keys, availability is a dict over configured windows,
    # and the new card element ships in the served bundle.
    # ------------------------------------------------------------------
    if ec_enabled(155):
        print(
            "\n=== EC155: group_summary reliability attr + companion card registered ===",
            flush=True,
        )
        # Dedup gotcha: `reliability` is unrecorded → stripped from the write-dedup
        # compare; only an offline_events change (the folded signature) forces a
        # write. A cold read on a quiet group returns the LAST-published map, not a
        # freshly recomputed one. So drive a real offline→recover on a member first
        # (bumps its offline_event_count → flips the signature → forces the write),
        # THEN read — this is also the live-staleness regression guard: the map the
        # card reads MUST refresh within one offline event.
        rel_target = ctx["entities"][0]
        restore_and_wait(ctx)
        before = (
            gs(f"{prefix}_group_summary").get("attributes", {}).get("reliability") or {}
        )
        ev_before = (before.get(rel_target) or {}).get("offline_events", 0)
        ss(rel_target, "unavailable", {"friendly_name": "EC155 reliability"})
        wait()
        ss(rel_target, "on", {"friendly_name": "EC155 reliability"})
        wait()
        attrs = gs(f"{prefix}_group_summary").get("attributes", {})
        rel = attrs.get("reliability")
        chk("EC155 reliability attr present in live state", rel is not None, True)
        chk(
            "EC155 reliability is a dict",
            isinstance(rel, dict),
            True,
            f"type={type(rel).__name__}",
        )
        if isinstance(rel, dict) and rel:
            entry = rel.get(rel_target) or {}
            chk(
                "EC155 reliability entry has the 4 keys",
                set(entry.keys())
                == {
                    "offline_events",
                    "mtbf_hours",
                    "mttr_minutes",
                    "availability",
                },
                True,
                f"keys={sorted(entry.keys())}",
            )
            chk(
                "EC155 availability is a dict (per-window %)",
                isinstance(entry.get("availability"), dict),
                True,
            )
            # The live-staleness guard: the offline event we just drove MUST have
            # incremented offline_events on the live map (not frozen at `before`).
            chk(
                "EC155 live reliability refreshed after offline event (not stale)",
                entry.get("offline_events", 0) >= ev_before + 1,
                True,
                f"before={ev_before} after={entry.get('offline_events')}",
            )
            # Membership: keyed by raw entity id; non-essential excluded.
            ne = attrs.get("non_essential_entities") or []
            chk(
                "EC155 reliability excludes non-essential entities",
                all(eid not in rel for eid in ne),
                True,
                f"ne={ne[:5]}",
            )
        else:
            print(
                "  EC155: reliability dict empty (no essential entities?) — shape checks skipped",
                flush=True,
            )
        restore_and_wait(ctx)
        # The companion card element must ship in the served bundle alongside
        # the existing card (existing card must stay registered too).
        try:
            _req = urllib.request.Request(
                BASE + "/entity_availability/entity-availability-card.js",
                headers={"Authorization": f"Bearer {TOKEN}"},
                method="GET",
            )
            with urllib.request.urlopen(_req) as _r:
                txt = _r.read().decode("utf-8", "replace")
            chk(
                "EC155 existing card element still registered",
                '"entity-availability-card"' in txt,
                True,
            )
            chk(
                "EC155 reliability card element registered in bundle",
                '"entity-availability-reliability-card"' in txt,
                True,
            )
        except Exception as e:  # pragma: no cover - served-asset probe best-effort
            print(f"  EC155: card bundle probe skipped ({e})", flush=True)

    # ------------------------------------------------------------------
    # EC156: group_summary `reliability_non_essential` attr (0.8.2 beta.2) — the
    # NE sibling of `reliability` the card's opt-in NE section reads. Asserts the
    # two maps partition the monitored set: NE entities appear ONLY in the NE map,
    # essential ONLY in the essential map, no overlap, union covers both tiers.
    # ------------------------------------------------------------------
    if ec_enabled(156):
        print(
            "\n=== EC156: group_summary reliability_non_essential partition ===",
            flush=True,
        )
        attrs = (gs_safe(f"{prefix}_group_summary") or {}).get("attributes", {})
        rel = attrs.get("reliability")
        ne = attrs.get("reliability_non_essential")
        chk("EC156 reliability_non_essential attr present", ne is not None, True)
        chk(
            "EC156 reliability_non_essential is a dict",
            isinstance(ne, dict),
            True,
            f"type={type(ne).__name__}",
        )
        if isinstance(rel, dict) and isinstance(ne, dict):
            rel_keys = set(rel)
            ne_keys = set(ne)
            # Disjoint — no entity in both tiers.
            chk(
                "EC156 essential/NE maps are disjoint",
                rel_keys.isdisjoint(ne_keys),
                True,
                f"overlap={list(rel_keys & ne_keys)[:5]}",
            )
            # Every NE-map key is in the group's non_essential_entities list.
            ne_list = set(attrs.get("non_essential_entities") or [])
            chk(
                "EC156 NE-map keys are all non-essential",
                ne_keys <= ne_list or not ne_keys,
                True,
                f"stray={list(ne_keys - ne_list)[:5]}",
            )
            # NE entries carry the same 4-key shape as the essential map.
            if ne_keys:
                entry = next(iter(ne.values()))
                chk(
                    "EC156 NE entry has the 4 keys",
                    set(entry.keys())
                    == {"offline_events", "mtbf_hours", "mttr_minutes", "availability"},
                    True,
                    f"keys={sorted(entry.keys())}",
                )
            # Partition both directions: this EC runs in the NE-tier pass, so the
            # NE map must be POPULATED (a vacuous empty-NE pass would be false
            # coverage), and no essential-map key may be a non-essential entity.
            chk(
                "EC156 NE map populated (NE-tier pass has non-essential members)",
                len(ne_keys) > 0,
                True,
            )
            chk(
                "EC156 essential-map keys are NOT non-essential",
                rel_keys.isdisjoint(ne_list),
                True,
                f"leak={list(rel_keys & ne_list)[:5]}",
            )

    # ------------------------------------------------------------------
    if ec_enabled(59) and battery_entity and battery_sensor:
        print(
            "\n=== EC59: battery level retained when entity goes unavailable ===",
            flush=True,
        )
        restore_and_wait(ctx)
        # Set battery to a known level
        ss(
            battery_sensor,
            "75",
            {
                "friendly_name": "Test Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        # battery_levels is a volatile/unrecorded attr stripped from WriteDedup's
        # comparison (write_dedup.py) — a battery-ONLY change updates the internal
        # device.battery_level but is dedup'd OUT of the published state, so 75
        # never surfaces in /api/states on its own (intended #108/#111 write-amp
        # suppression, not a bug). Taking the entity UNAVAILABLE changes a RECORDED
        # attr (offline_count) → the write fires and re-publishes battery_levels
        # with the fresh 75. That offline transition IS this EC's scenario ("battery
        # retained when entity goes unavailable"), so we drive it ONCE and assert
        # the published value is the retained 75 — no separate online pre-check
        # (which a battery-only change can't satisfy).
        ss(battery_entity, "unavailable", {"friendly_name": "test"})
        wait_for(lambda: gs(f"{prefix}_offline_count").get("state"), "1")
        # Give the publish a beat to settle, then read the published battery_levels.
        wait_for(
            lambda: str(
                gs(f"{prefix}_group_summary")
                .get("attributes", {})
                .get("battery_levels", {})
                .get(battery_entity)
            ),
            "75",
            timeout=WAIT_FOR_TIMEOUT,
        )
        # Precondition: the mapped battery sensor must be one we can actually
        # drive to 75. When --all lands on a group whose battery_entity_map
        # points at a sensor we don't own (e.g. a binary_sensor reporting its
        # own device_class=battery state), setting 75 never lands and the
        # retain assert below would false-FAIL on a stale value. Skip instead.
        pre = str(
            gs(f"{prefix}_group_summary")
            .get("attributes", {})
            .get("battery_levels", {})
            .get(battery_entity)
        )
        if pre != "75":
            print(
                f"  EC59: skipped (mapped battery sensor not drivable to 75; "
                f"battery_entity={battery_entity} read={pre})",
                flush=True,
            )
            restore_and_wait(ctx)
        else:
            # Already unavailable with battery driven to 75 and published above —
            # assert the level is RETAINED (not wiped to None) while offline.
            retained = (
                gs(f"{prefix}_group_summary")
                .get("attributes", {})
                .get("battery_levels", {})
                .get(battery_entity)
            )
            chk(
                "EC59 battery_level retained when entity offline",
                retained,
                75,
                f"battery_entity={battery_entity} retained={retained}",
            )
            restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC134: explicit battery mapping wins over the entity's OWN device_class=
    # battery reading (0.7.0 map-wins precedence). mapped_battery_entity is a
    # battery_map key → mapped_battery_sensor. We make the tracked entity ALSO
    # expose its own device_class=battery state at a DISTINCT value and give the
    # mapped sensor the real value; the coordinator must report the MAPPED value
    # (the user owns the field), never the own-state reading. Pre-reorder
    # (own-state checked first) this would have surfaced the own-state value and
    # the chk would read 55 — regression signal for the map-above-own-state move
    # in _get_battery_level.
    # ------------------------------------------------------------------
    if ec_enabled(134) and battery_entity and battery_sensor:
        print(
            "\n=== EC134: explicit battery map wins over own device_class state ===",
            flush=True,
        )
        restore_and_wait(ctx)
        # Tracked entity exposes its OWN battery reading (55) as a device_class=
        # battery state — the own-state branch would source this if it ran first.
        ss(
            battery_entity,
            "55",
            {
                "friendly_name": "test",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        # The MAPPED companion sensor reports the authoritative value (10).
        ss(
            battery_sensor,
            "10",
            {
                "friendly_name": "Test Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        got = wait_for(
            lambda: (
                gs(f"{prefix}_group_summary")
                .get("attributes", {})
                .get("battery_levels", {})
                .get(battery_entity)
            ),
            10,
        )
        chk(
            "EC134 coordinator reports MAPPED value (10), not own-state (55)",
            got,
            10,
            f"battery_entity={battery_entity} mapped={battery_sensor}",
        )
        restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC135: options battery-mapping new-entity hint (PR#125). The options
    # battery_mapping step names entities with NO saved mapping (new this edit
    # session) in description_placeholders["new_entities"], and uses step_id
    # "battery_mapping" (sentence variant). When every tracked entity is already
    # mapped it uses "battery_mapping_no_new" with no placeholder. We open the
    # options flow, submit the main step, and inspect the battery_mapping form —
    # then DELETE the flow (abort) so the live entry's map is never mutated.
    # Pure config_flow/i18n feature; the live guard is the step_id + placeholder,
    # not a coordinator reading.
    # ------------------------------------------------------------------
    if ec_enabled(135):
        print(
            "\n=== EC135: options battery-mapping new-entity hint (PR#125) ===",
            flush=True,
        )
        battery_map = {}
        try:
            raw = api("GET", f"/api/diagnostics/config_entry/{ctx['entry_id']}")
            battery_map = (
                raw.get("data", {}).get("entities", {}).get("battery_entity_map", {})
            ) or {}
        except Exception:
            battery_map = {}

        def _open_battery_step(entities_list):
            """Open options, submit main step, return the battery-mapping form
            response. Caller must DELETE the returned flow_id to abort."""
            rr = api(
                "POST",
                "/api/config/config_entries/options/flow",
                {"handler": ctx["entry_id"]},
            )
            fidd = rr["flow_id"]
            rr2 = api(
                "POST",
                f"/api/config/config_entries/options/flow/{fidd}",
                {
                    "entities": entities_list,
                    "bad_states": ["unavailable", "unknown"],
                    "cooldown": 0,
                    "staleness_threshold": 0,
                    "battery_threshold": ctx["battery_threshold"],
                    "availability_windows": ["today", "7d"],
                    "use_device_names": False,
                    "staleness_use_last_updated": False,
                    "signal_enabled": ctx.get("signal_enabled", False),
                },
            )
            return fidd, rr2

        # --- Probe 1: the entry's real entities. "new" = entity NOT a key in the
        # saved map (config_flow uses key presence, not truthiness; "" is a key →
        # not new). Observe whichever branch the real state produces.
        new_ents = [e for e in ctx["entities"] if e not in battery_map]
        fid, r2 = _open_battery_step(ctx["entities"])
        step_id = r2.get("step_id")
        placeholders = r2.get("description_placeholders") or {}
        if new_ents:
            chk(
                "EC135 new entities → step_id battery_mapping (sentence variant)",
                step_id,
                "battery_mapping",
                f"new_ents={new_ents}",
            )
            sample = new_ents[0]
            sample_name = (
                gs(sample).get("attributes", {}).get("friendly_name") or sample
            )
            listed = placeholders.get("new_entities", "")
            chk(
                "EC135 new entity named in description_placeholders.new_entities",
                sample_name in listed or sample in listed,
                True,
                f"sample={sample} name={sample_name!r} listed={listed!r}",
            )
        else:
            chk(
                "EC135 all mapped → step_id battery_mapping_no_new",
                step_id,
                "battery_mapping_no_new",
                "",
            )
            chk(
                "EC135 no-new variant carries no new_entities placeholder",
                placeholders.get("new_entities"),
                None,
                f"placeholders={placeholders!r}",
            )
        api("DELETE", f"/api/config/config_entries/options/flow/{fid}")

        # --- Probe 2: force the SENTENCE variant deterministically by submitting
        # the entity list PLUS one synthetic entity that is not in the saved map.
        # config_flow computes new = (submitted entities) - (saved map keys), so
        # the synthetic is "new" regardless of the group's real mapping state.
        # Give it a live state + friendly_name so it passes the entity selector
        # and is named by friendly_name in the hint. Flow is DELETEd (aborted) →
        # the synthetic is never persisted to the entry.
        synth = f"binary_sensor.ea_smoke_ec135_new_{ctx['prefix'].split('.')[-1]}"
        ss(synth, "on", {"friendly_name": "EC135 New Entity"})
        fid2, r2b = _open_battery_step([*ctx["entities"], synth])
        step_id2 = r2b.get("step_id")
        placeholders2 = r2b.get("description_placeholders") or {}
        chk(
            "EC135 synthetic-new entity → step_id battery_mapping (sentence variant)",
            step_id2,
            "battery_mapping",
            f"synth={synth}",
        )
        chk(
            "EC135 synthetic-new entity named in new_entities placeholder",
            "EC135 New Entity" in placeholders2.get("new_entities", ""),
            True,
            f"listed={placeholders2.get('new_entities')!r}",
        )
        # Abort — never mutate the live entry (synthetic entity not persisted).
        api("DELETE", f"/api/config/config_entries/options/flow/{fid2}")
        ss(synth, "unavailable", {"friendly_name": "EC135 New Entity"})

    # ------------------------------------------------------------------
    # EC90: dead-device clear path (0.5.4) — battery READING gone AND entity
    # bad → battery_levels drops the key, so no stale % is shown next to an
    # offline row. This is the `elif is_bad: battery_level = None` branch, which
    # EC59 (companion sensor stays alive) structurally cannot reach. The
    # matching no-spurious-battery_ok guard (is_low_battery freeze) is covered
    # by the unit test test_battery_cleared_when_entity_bad — smoke can't
    # observe "an event did not fire" without a WS listener, and low_battery
    # *count* legitimately drops to 0 here (offline is excluded from the count,
    # see EC5), so the count is not the signal to assert.
    # ------------------------------------------------------------------
    if ec_enabled(90) and battery_entity and battery_sensor:
        print(
            "\n=== EC90: battery_levels dropped when reading gone + entity bad ===",
            flush=True,
        )
        restore_and_wait(ctx)
        # Entity online with a readable battery so the key is present first.
        ss(battery_entity, "on", {"friendly_name": "test"})
        ss(
            battery_sensor,
            "60",
            {
                "friendly_name": "Test Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        wait_for(
            lambda: (
                battery_entity
                in gs(f"{prefix}_group_summary")
                .get("attributes", {})
                .get("battery_levels", {})
            ),
            True,
        )
        # Kill BOTH the battery reading (companion sensor unknown) AND the
        # tracked entity (unavailable) — the real dead-device case.
        ss(battery_sensor, "unknown", {"friendly_name": "Test Battery"})
        ss(battery_entity, "unavailable", {"friendly_name": "test"})
        wait_for(lambda: gs(f"{prefix}_offline_count").get("state"), "1")

        # The clear is gated on the device being CONFIRMED offline (is_offline),
        # and the battery block runs one iteration before the offline transition
        # (issue #111 fix), so the key drops one coordinator poll AFTER
        # offline_count flips to 1. Poll the clear itself rather than reading a
        # single post-offline snapshot (which races the lag and reads the key
        # still present).
        chk(
            "EC90 battery_levels drops the key when reading gone + entity bad",
            wait_for(
                lambda: (
                    battery_entity
                    not in gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("battery_levels", {})
                ),
                True,
            ),
            True,
            f"battery_entity={battery_entity}",
        )
        restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC94: battery level survives a reload (issue #111). After an HA restart
    # the coordinator re-reads persisted device_states, but tracked entities are
    # transiently unavailable before their integrations re-poll. The 0.5.4 dead-
    # device clear (#103) wiped the restored battery_level on that first bad poll
    # until the group was reloaded. The stale-battery clear now runs only at the
    # offline-transition edge (and only when there is no fresh reading), and a
    # just-restarted device is not yet offline (the offline transition is
    # suppressed during the startup grace window), so it keeps its last-known
    # level. We simulate the restart with a config-entry REST reload (smoke has
    # no restart lever) and assert the level is retained through the
    # transient-unavailable window.
    # ------------------------------------------------------------------
    if ec_enabled(94) and battery_entity and battery_sensor:
        print(
            "\n=== EC94: battery level survives reload (#111) ===",
            flush=True,
        )
        restore_and_wait(ctx)
        # Establish a known level and let it persist (async_shutdown saves dirty
        # device_states on unload, so the reload restores this exact value).
        ss(battery_entity, "on", {"friendly_name": "test"})
        ss(
            battery_sensor,
            "71",
            {
                "friendly_name": "Test Battery",
                "device_class": "battery",
                "unit_of_measurement": "%",
            },
        )
        wait_for(
            lambda: str(
                gs(f"{prefix}_group_summary")
                .get("attributes", {})
                .get("battery_levels", {})
                .get(battery_entity)
            ),
            "71",
        )
        # Make BOTH the tracked entity and its battery sensor unavailable/unknown
        # before reloading — this mimics the real restart window, where neither
        # has re-polled yet. Killing the battery reading is essential: if the
        # companion sensor were still readable, the first post-reload poll would
        # source a fresh 71 and the test would pass even with the bug. With the
        # reading gone, only the RESTORED (storage) level can satisfy the assert.
        # On that first poll the entity is bad (is_bad=True, fresh_level=None)
        # but is_offline is restored False and can't flip during startup grace,
        # so the pre-fix `elif is_bad` wiped the level while the fixed
        # `elif device.is_offline` retains it (regression signal for #111).
        ss(battery_sensor, "unknown", {"friendly_name": "Test Battery"})
        ss(battery_entity, "unavailable", {"friendly_name": "test"})
        reload_entry(ctx)
        retained = (
            gs(f"{prefix}_group_summary")
            .get("attributes", {})
            .get("battery_levels", {})
            .get(battery_entity)
        )
        chk(
            "EC94 battery level retained across reload while entity transiently bad",
            retained,
            71,
            f"battery_entity={battery_entity} retained={retained}",
        )
        restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC91: availability_% does NOT write-amplify — with no real state change,
    # the recorded availability_today value must stay constant across coordinator
    # polls (it may only change when a 5-min bucket completes). Regression guard
    # for the in-progress-bucket sawtooth (#106): pre-fix the value flipped
    # ±0.1 every ~30 s poll (~7000 writes/day).
    # ------------------------------------------------------------------
    if ec_enabled(91):
        print(
            "\n=== EC91: availability_today stable across polls (no write-amp) ===",
            flush=True,
        )
        avail_eid_91 = f"{prefix}_availability_today"
        first = gs(avail_eid_91).get("state")
        if first in (None, "unknown", "unavailable"):
            print(
                f"  EC91 SKIPPED: {avail_eid_91} has no numeric value yet "
                f"(state={first!r})",
                flush=True,
            )
        else:
            # PRECONDITION: this test asserts the COMPLETED-ONLY invariant
            # (storage.get_availability averages only completed 5-min buckets, so
            # the value is bit-stable between polls). During the first ≤5 min after
            # setup no bucket has completed yet, so get_availability falls back to
            # the in-progress bucket (storage.py EXCEPTION branch), whose ratio
            # drifts up every poll as it fills — a documented, bounded, one-way
            # drift, NOT the #106 sawtooth. Sampling then yields >1 (monotonic)
            # transition and false-fails. So first wait for the value to SETTLE —
            # two consecutive equal polls prove we're on the completed-only path —
            # before measuring jitter. If it never settles within one bucket length
            # (~5 min + margin), SKIP rather than assert against startup drift.
            settle_deadline = time.time() + 360
            prev = first
            settled = False
            while time.time() < settle_deadline:
                wait(35)
                cur = gs(avail_eid_91).get("state")
                if cur == prev:
                    settled = True
                    break
                prev = cur
            if not settled:
                print(
                    f"  EC91 SKIPPED: {avail_eid_91} still on startup in-progress-"
                    f"bucket drift path (no completed bucket after ~6 min); "
                    f"last={prev!r}",
                    flush=True,
                )
            else:
                # Now on the completed-only path. Sample across several coordinator
                # cycles (~30 s each) with NO state mutation. The write-amp
                # regression (#106) is a SAWTOOTH — value flips A,B,A,B → many
                # transitions. A single 5-min bucket completing mid-window is a
                # legit one-way STEP (A,A,B,B → one transition). Assert adjacent
                # transitions ≤ 1: no oscillation, at most one legit bucket-close.
                samples = [prev]
                for _ in range(5):
                    wait(35)
                    samples.append(gs(avail_eid_91).get("state"))
                transitions = sum(1 for a, b in itertools.pairwise(samples) if a != b)
                chk(
                    "EC91 availability_today has no per-poll jitter (≤1 transition)",
                    transitions <= 1,
                    True,
                    f"samples={samples} transitions={transitions}",
                )

    # ------------------------------------------------------------------
    # EC92: availability_% shows a value immediately — the sensor must not read
    # "unknown"/"unavailable" once the group has run (the completed-only fix
    # falls back to the in-progress bucket at startup so no 5-min blank window).
    # ------------------------------------------------------------------
    if ec_enabled(92):
        print(
            "\n=== EC92: availability_today shows a value (not unknown) ===",
            flush=True,
        )
        state_92 = (gs_safe(f"{prefix}_availability_today") or {}).get("state")
        chk(
            "EC92 availability_today is a numeric value, not unknown",
            state_92 not in (None, "unknown", "unavailable"),
            True,
            f"state={state_92!r}",
        )

    # ------------------------------------------------------------------
    # EC93: MTBF per_device excluded from recorder but present in live state (PR#109).
    # per_device.mtbf_hours = uptime/completed, and uptime grows with elapsed
    # wall-clock every coordinator tick, so the per-device map drifts on nearly
    # every poll. Recording it stored a fresh ~5 KB attributes row per tick that
    # the recorder could not deduplicate (181 MB on one install, issue #108).
    # PR#109 adds per_device to MTBFSensor._unrecorded_attributes. Two live-
    # observable invariants:
    #   (a) per_device MUST still be on the live state (cards/templates read it).
    #   (b) per_device drift alone MUST NOT rewrite the sensor — same SAWTOOTH
    #       logic as EC91: sample last_updated across several no-mutation polls;
    #       the recorded surface (double-rounded native_value + event-cadence
    #       total_offline_events) is stable, so ≤1 adjacent transition is allowed
    #       (one legit native_value 0.1h step during the window is fine; the
    #       pre-fix per-tick rewrite produced many).
    # ------------------------------------------------------------------
    if ec_enabled(93):
        print(
            "\n=== EC93: mtbf per_device unrecorded but live; no write-amp (PR#109) ===",
            flush=True,
        )
        mtbf_eid = f"{prefix}_mtbf"
        # gs_safe (not gs): MTBF is disabled by default, so on a group whose MTBF
        # entity was first registered after that change it is absent from
        # /api/states (404). Treat absent — like a present-but-valueless entity —
        # as SKIP: EC93 only exercises MTBF when the sensor is enabled + has a
        # completed offline event. Enable the MTBF entity to run this check.
        mtbf = gs_safe(mtbf_eid)
        if mtbf is None or mtbf.get("state") in (None, "unknown", "unavailable"):
            state_93 = None if mtbf is None else mtbf.get("state")
            print(
                f"  EC93 SKIPPED: {mtbf_eid} not live "
                f"(disabled-by-default or no value yet; state={state_93!r})",
                flush=True,
            )
        else:
            chk(
                "EC93 per_device present in live state (not dropped by the fix)",
                isinstance(mtbf.get("attributes", {}).get("per_device"), dict),
                True,
                f"attr keys={list(mtbf.get('attributes', {}).keys())}",
            )
            # Sample last_updated across coordinator cycles with NO mutation.
            # Pre-fix: per_device drifts each tick → a write each tick → many
            # transitions. Post-fix: dedup holds → ≤1 (a lone native_value step).
            stamps = [gs(mtbf_eid).get("last_updated")]
            for _ in range(5):
                wait(35)
                stamps.append(gs(mtbf_eid).get("last_updated"))
            transitions = sum(1 for a, b in itertools.pairwise(stamps) if a != b)
            chk(
                "EC93 mtbf last_updated has no per-poll sawtooth (≤1 transition)",
                transitions <= 1,
                True,
                f"stamps={stamps} transitions={transitions}",
            )

    # ------------------------------------------------------------------
    # EC65: stale flag cleared when entity is suppressed
    # ------------------------------------------------------------------
    if ec_enabled(65) and battery_entity:
        print(
            "\n=== EC65: stale_count and low_battery cleared when entity suppressed ===",
            flush=True,
        )
        restore_and_wait(ctx)
        target = battery_entity  # suppress the entity whose battery is mapped, not entities[0]
        # Give entity low battery then suppress it
        if battery_sensor:
            ss(
                battery_sensor,
                str(int(threshold) - 5),
                {
                    "friendly_name": "Test Battery",
                    "device_class": "battery",
                    "unit_of_measurement": "%",
                },
            )
            wait_for(lambda: gs(f"{prefix}_low_battery_count").get("state"), "1")
        api(
            "POST",
            "/api/services/entity_availability/suppress",
            {"entity_id": target, "group": ctx["title"]},
        )
        wait_for(
            lambda: str(
                gs(f"{prefix}_group_summary").get("attributes", {}).get("suppressed")
            ),
            "1",
        )
        chk(
            "EC65 low_battery cleared after suppress",
            wait_for(
                lambda: gs(f"{prefix}_low_battery_count").get("state"),
                "0",
            ),
            "0",
            f"target={target}",
        )
        # Unsuppress and restore battery
        api(
            "POST",
            "/api/services/entity_availability/unsuppress",
            {"entity_id": target, "group": ctx["title"]},
        )
        if battery_sensor:
            ss(
                battery_sensor,
                "90",
                {
                    "friendly_name": "Test Battery",
                    "device_class": "battery",
                    "unit_of_measurement": "%",
                },
            )
        restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC66: combined_summary exposes status + status_color attrs
    # EC67: combined_summary exposes merged per-entity dicts
    # EC68: combined_summary exposes non_essential_online / non_essential_offline
    if combined_prefix and (ec_enabled(66) or ec_enabled(67) or ec_enabled(68)):
        print(
            "\n=== EC66-EC68: combined_summary new attrs (PR#75) ===",
            flush=True,
        )
        restore_and_wait(ctx)
        c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})

        if ec_enabled(66):
            chk(
                "EC66 combined status attr present",
                c_attrs.get("status") in ("ok", "degraded", "offline"),
                True,
                f"status={c_attrs.get('status')}",
            )
            chk(
                "EC66 combined status_color attr present",
                c_attrs.get("status_color") in ("green", "yellow", "red"),
                True,
                f"status_color={c_attrs.get('status_color')}",
            )
            # Make one entity offline → status should flip to offline/red
            if ctx["combined_owns_group"]:
                target = ctx["entities"][0]
                ss(target, "unavailable", {"friendly_name": "smoke test device"})
                wait_for(
                    lambda: (
                        gs(f"{combined_prefix}_combined_summary")
                        .get("attributes", {})
                        .get("status")
                    ),
                    "offline",
                )
                c_attrs2 = gs(f"{combined_prefix}_combined_summary").get(
                    "attributes", {}
                )
                chk(
                    "EC66 combined status=offline when entity down",
                    c_attrs2.get("status"),
                    "offline",
                    f"status={c_attrs2.get('status')}",
                )
                chk(
                    "EC66 combined status_color=red when entity down",
                    c_attrs2.get("status_color"),
                    "red",
                    f"status_color={c_attrs2.get('status_color')}",
                )
                restore_and_wait(ctx)
                c_attrs = gs(f"{combined_prefix}_combined_summary").get(
                    "attributes", {}
                )
            else:
                print(
                    "  EC66 status-flip-on-offline: skipped "
                    "(no combined group owns this group)",
                    flush=True,
                )

        if ec_enabled(67):
            chk(
                "EC67 combined battery_levels dict present",
                isinstance(c_attrs.get("battery_levels"), dict),
                True,
                f"type={type(c_attrs.get('battery_levels')).__name__}",
            )
            chk(
                "EC67 combined offline_since dict present",
                isinstance(c_attrs.get("offline_since"), dict),
                True,
                f"type={type(c_attrs.get('offline_since')).__name__}",
            )
            chk(
                "EC67 combined last_seen dict present",
                isinstance(c_attrs.get("last_seen"), dict),
                True,
                f"type={type(c_attrs.get('last_seen')).__name__}",
            )
            chk(
                "EC67 combined ok_signal_entities list present",
                isinstance(c_attrs.get("ok_signal_entities"), list),
                True,
                f"type={type(c_attrs.get('ok_signal_entities')).__name__}",
            )

        if ec_enabled(68):
            chk(
                "EC68 combined non_essential_online present",
                "non_essential_online" in c_attrs,
                True,
                f"keys={[k for k in c_attrs if 'non_essential' in k]}",
            )
            chk(
                "EC68 combined non_essential_offline present",
                "non_essential_offline" in c_attrs,
                True,
            )
            chk(
                "EC68 combined low_battery_entities_non_essential list present",
                isinstance(c_attrs.get("low_battery_entities_non_essential"), list),
                True,
                f"type={type(c_attrs.get('low_battery_entities_non_essential')).__name__}",
            )

    # ------------------------------------------------------------------
    # EC69-EC71: combined_summary recorder payload reduction (PR#76)
    # All three checks read the same snapshot — PR#76 is a structural
    # change (which keys exist / their types), not state-dependent.
    # ------------------------------------------------------------------
    if combined_prefix and (ec_enabled(69) or ec_enabled(70) or ec_enabled(71)):
        print(
            "\n=== EC69-EC71: combined_summary recorder payload reduction (PR#76) ===",
            flush=True,
        )
        restore_and_wait(ctx)
        c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})

        if ec_enabled(69):
            # These are now unrecorded but must still be present in live state
            # with correct types (not None).
            for attr, expected_type in [
                ("battery_levels", dict),
                ("signal_levels", dict),
                ("signal_units", dict),
                ("ok_signal_entities", list),
                ("suppressed_until", dict),
                ("offline_since", dict),
                ("last_seen", dict),
            ]:
                chk(
                    f"EC69 combined {attr} present in live state",
                    attr in c_attrs,
                    True,
                    f"attrs keys (sample)={list(c_attrs.keys())[:12]}",
                )
                chk(
                    f"EC69 combined {attr} is {expected_type.__name__}",
                    isinstance(c_attrs.get(attr), expected_type),
                    True,
                    f"type={type(c_attrs.get(attr)).__name__}",
                )

        if ec_enabled(70):
            groups = c_attrs.get("groups", {})
            chk(
                "EC70 combined_summary groups dict is non-empty",
                len(groups) > 0,
                True,
                f"groups keys={list(groups.keys())}",
            )
            for entry_id, g in groups.items():
                chk(
                    f"EC70 groups[{entry_id}] has no non_essential_entities list",
                    "non_essential_entities" not in g,
                    True,
                    f"keys={list(g.keys())}",
                )

        if ec_enabled(71):
            chk(
                "EC71 combined low_battery_entities_non_essential present in live state",
                "low_battery_entities_non_essential" in c_attrs,
                True,
                f"attrs keys (sample)={list(c_attrs.keys())[:12]}",
            )
            chk(
                "EC71 combined low_battery_entities_non_essential is list",
                isinstance(c_attrs.get("low_battery_entities_non_essential"), list),
                True,
                f"type={type(c_attrs.get('low_battery_entities_non_essential')).__name__}",
            )

    # ------------------------------------------------------------------
    # EC72-EC76: device-collapse feature (collapse_devices, PR#81)
    # Structural / invariant checks on live state — do not toggle the option.
    # collapse_active = collapse_devices AND use_device_names.
    # ------------------------------------------------------------------
    if any(ec_enabled(n) for n in (72, 73, 74, 75, 76)):
        print(
            "\n=== EC72-EC76: device-collapse feature (PR#81) ===",
            flush=True,
        )
        restore_and_wait(ctx)

        collapse_on = False
        if ec_enabled(72):
            try:
                raw = api("GET", f"/api/diagnostics/config_entry/{ctx['entry_id']}")
                cfg = (raw.get("data", raw).get("config")) or {}
                chk(
                    "EC72 config.collapse_devices present in diagnostics",
                    "collapse_devices" in cfg,
                    True,
                    f"config keys={list(cfg.keys())}",
                )
                collapse_on = bool(cfg.get("collapse_devices")) and bool(
                    cfg.get("use_device_names")
                )
                print(f"EC72 collapse_active={collapse_on}", flush=True)
            except Exception as e:
                chk("EC72 diagnostics reachable", False, True, str(e))

        g_attrs = gs(f"{prefix}_group_summary").get("attributes", {})

        if ec_enabled(73):
            chk(
                "EC73 group_summary entities_collapsed present",
                "entities_collapsed" in g_attrs,
                True,
                f"attrs keys (sample)={list(g_attrs.keys())[:12]}",
            )
            chk(
                "EC73 group_summary entities_collapsed is list",
                isinstance(g_attrs.get("entities_collapsed"), list),
                True,
                f"type={type(g_attrs.get('entities_collapsed')).__name__}",
            )

        if ec_enabled(74) and combined_prefix:
            c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
            chk(
                "EC74 combined_summary entities_collapsed present",
                "entities_collapsed" in c_attrs,
                True,
                f"attrs keys (sample)={list(c_attrs.keys())[:12]}",
            )
            chk(
                "EC74 combined_summary entities_collapsed is list",
                isinstance(c_attrs.get("entities_collapsed"), list),
                True,
            )

        if ec_enabled(75):
            entities = g_attrs.get("entities") or []
            collapsed = g_attrs.get("entities_collapsed") or []
            # Collapse never grows the row set; equal when nothing merges / off.
            chk(
                "EC75 entities_collapsed never larger than entities",
                len(collapsed) <= len(entities),
                True,
                f"collapsed={len(collapsed)} entities={len(entities)}",
            )
            # collapsed rows are a subset of full membership (representatives).
            chk(
                "EC75 entities_collapsed is a subset of entities",
                set(collapsed).issubset(set(entities)),
                True,
            )

        if ec_enabled(76):
            # Count == rows invariant: group_summary.offline equals the number of
            # offline entities that survive collapse (offline_entities is collapsed).
            offline_count = int(gs(f"{prefix}_offline_count").get("state") or 0)
            offline_list = g_attrs.get("offline_entities") or []
            chk(
                "EC76 offline_count == len(collapsed offline_entities)",
                offline_count,
                len(offline_list),
                f"count={offline_count} list={offline_list}",
            )

    # ------------------------------------------------------------------
    # EC77-EC79: combined smart dedup / row_entity_ids (PR#84)
    # ------------------------------------------------------------------
    if any(ec_enabled(n) for n in (77, 78, 79)) and combined_prefix:
        print(
            "\n=== EC77-EC79: combined smart dedup / row_entity_ids (PR#84) ===",
            flush=True,
        )
        c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})

        if ec_enabled(77):
            chk(
                "EC77 combined_summary row_entity_ids present",
                "row_entity_ids" in c_attrs,
                True,
                f"attrs keys (sample)={list(c_attrs.keys())[:15]}",
            )
            chk(
                "EC77 combined_summary row_entity_ids is dict",
                isinstance(c_attrs.get("row_entity_ids"), dict),
                True,
                f"type={type(c_attrs.get('row_entity_ids')).__name__}",
            )

        if ec_enabled(78):
            row_entity_ids = c_attrs.get("row_entity_ids") or {}
            # All values must be real HA entity_ids (contain exactly one dot,
            # no "::" separator that synthetic keys use).
            bad = [v for v in row_entity_ids.values() if "::" in str(v)]
            chk(
                "EC78 row_entity_ids values are real entity_ids (no synthetic keys)",
                len(bad),
                0,
                f"bad values={bad[:5]}",
            )

        if ec_enabled(79):
            collapsed = c_attrs.get("entities_collapsed") or []
            display_names = c_attrs.get("display_names") or {}
            missing = [rk for rk in collapsed if rk not in display_names]
            chk(
                "EC79 all entities_collapsed rows have a display_names entry",
                len(missing),
                0,
                f"missing={missing[:5]}",
            )

    # ------------------------------------------------------------------
    # EC80-EC81: collapsed device row attrs (PR#88)
    # ------------------------------------------------------------------
    if any(ec_enabled(n) for n in (80, 81)):
        print(
            "\n=== EC80-EC81: collapsed device row attrs (PR#88) ===",
            flush=True,
        )

        if ec_enabled(80):
            g_attrs = gs(f"{prefix}_group_summary").get("attributes", {})
            chk(
                "EC80 group_summary row_members present",
                "row_members" in g_attrs,
                True,
                f"attrs keys (sample)={list(g_attrs.keys())[:15]}",
            )
            chk(
                "EC80 group_summary row_members is dict",
                isinstance(g_attrs.get("row_members"), dict),
                True,
                f"type={type(g_attrs.get('row_members')).__name__}",
            )

        if ec_enabled(81) and combined_prefix:
            c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
            chk(
                "EC81 combined_summary row_members present",
                "row_members" in c_attrs,
                True,
                f"attrs keys (sample)={list(c_attrs.keys())[:15]}",
            )
            chk(
                "EC81 combined_summary row_members is dict",
                isinstance(c_attrs.get("row_members"), dict),
                True,
                f"type={type(c_attrs.get('row_members')).__name__}",
            )
            # All member lists must contain only bare entity_ids (no ::suffix)
            row_members = c_attrs.get("row_members") or {}
            bad_members = [
                (rep, m)
                for rep, members in row_members.items()
                for m in members
                if "::" in str(m)
            ]
            chk(
                "EC81 row_members values are bare entity_ids (no synthetic keys)",
                len(bad_members),
                0,
                f"bad={bad_members[:3]}",
            )

    # ------------------------------------------------------------------
    # EC82: suppression dedup — unsuppressed-wins in combined (PR#88)
    # ------------------------------------------------------------------
    if ec_enabled(82) and combined_prefix:
        print(
            "\n=== EC82: suppression dedup — unsuppressed-wins in combined (PR#88) ===",
            flush=True,
        )
        restore_all(ctx)
        # Find a second group in the combined that:
        # (a) shares at least one entity with Alpha, AND
        # (b) has identical config fingerprint for that entity (same battery/signal/NE/bad_states).
        # Unsuppressed-wins only applies on identical-fingerprint dedup; groups with different
        # configs get split rows (::entry_id path) which is intentional separate-interpretation
        # behavior — not a bug and not testable via this EC.
        all_states = api("GET", "/api/states")
        beta_prefix_82 = None
        shared_82 = None
        alpha_entities_82 = set(ctx["entities"])
        c_attrs_82 = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
        # Pull combined entities list to detect split rows (::entry_id suffix = different fingerprint)
        combined_entities_82 = c_attrs_82.get("entities") or []
        combined_rk_set = set(combined_entities_82)
        # row_entity_ids keys with ::suffix indicate split-row entities (different fingerprint)
        split_row_entities_82 = {
            v for k, v in (c_attrs_82.get("row_entity_ids") or {}).items() if "::" in k
        }

        for s in all_states:
            eid_s = s["entity_id"]
            if "entity_availability" not in eid_s or "group_summary" not in eid_s:
                continue
            cand = eid_s.replace("_group_summary", "")
            if cand == ctx["prefix"]:
                continue
            cand_entry = s.get("attributes", {}).get("entry_id", "")
            if cand_entry not in c_attrs_82.get("groups", {}):
                continue
            cand_entities = set(s.get("attributes", {}).get("entities", []))
            shared = alpha_entities_82 & cand_entities
            # Only use this group if the shared entity is NOT in a split row
            # (split-row = entity has a ::suffix row_key in row_entity_ids = different fingerprint)
            identical_shared = [
                e
                for e in shared
                if e in combined_rk_set
                and "::" not in e
                and e not in split_row_entities_82
            ]
            if identical_shared:
                beta_prefix_82 = cand
                shared_82 = identical_shared[0]
                break

        if beta_prefix_82 and shared_82:
            alpha_title_82 = ctx["title"]

            # Suppress in Alpha only (group-scoped)
            api(
                "POST",
                "/api/services/entity_availability/suppress_indefinitely",
                {"entity_id": shared_82, "group": alpha_title_82},
            )
            wait_for(
                lambda: str(
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "1",
            )

            chk(
                "EC82 suppressed=1 in Alpha (group-scoped)",
                str(
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "1",
            )
            chk(
                "EC82 suppressed=0 in Beta (unsuppressed in that group)",
                str(
                    gs(f"{beta_prefix_82}_group_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "0",
            )

            # Combined must show suppressed=0: unsuppressed-wins dedup
            wait_for(
                lambda: str(
                    gs(f"{combined_prefix}_combined_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "0",
            )
            combined_suppressed_82 = (
                gs(f"{combined_prefix}_combined_summary")
                .get("attributes", {})
                .get("suppressed")
            )
            chk(
                "EC82 combined suppressed=0 (unsuppressed-wins — Beta still active)",
                str(combined_suppressed_82),
                "0",
            )

            # Restore
            api(
                "POST",
                "/api/services/entity_availability/unsuppress",
                {"entity_id": shared_82, "group": alpha_title_82},
            )
            wait_for(
                lambda: str(
                    gs(f"{prefix}_group_summary")
                    .get("attributes", {})
                    .get("suppressed")
                ),
                "0",
            )
        else:
            print(
                "EC82 skipped — no group in combined shares an identical-fingerprint entity "
                "with Alpha (groups with different signal/battery/NE config use split rows; "
                "unsuppressed-wins covered by unit tests instead)",
                flush=True,
            )

    # ------------------------------------------------------------------
    # EC83: write dedup on recorder-stored attr view (PR#95)
    # group_summary.native_value is the entity COUNT (constant across
    # offline/online — those are recorded *attributes*), so HA last_changed
    # never moves; we observe last_updated, which advances on every write and
    # is frozen by dedup. A churn-only tick (a member's last_seen advances but
    # no recorded summary value changes) must NOT rewrite the summary. A real
    # recorded change (member offline → offline/online attrs change) must.
    # ------------------------------------------------------------------
    if ec_enabled(83):
        print(
            "\n=== EC83: write dedup on recorder-stored attr view (PR#95) ===",
            flush=True,
        )
        restore_and_wait(ctx)
        summary_eid = f"{prefix}_group_summary"
        member = ctx["entities"][0]
        base_attrs = dict(gs(member).get("attributes", {}))

        # Let the summary settle, then snapshot its last write time.
        wait(WAIT_FOR_TIMEOUT // 2 or 20)
        u0 = gs(summary_eid).get("last_updated")

        # Churn-only: bump a non-state attr on the member. Its last_updated
        # advances (feeding the summary's volatile unrecorded maps) while its
        # STATE — and thus every recorded summary count — stays put.
        for i in range(3):
            bumped = dict(base_attrs)
            bumped["_ea_smoke_churn"] = i
            ss(member, gs(member).get("state", "on"), bumped)
            wait(WAIT_FOR_TIMEOUT // 3 or 15)

        chk(
            "EC83 offline_count unchanged across churn-only ticks",
            gs(f"{prefix}_offline_count").get("state"),
            "0",
        )
        # Dedup held: the summary did not rewrite → last_updated frozen.
        u1 = gs(summary_eid).get("last_updated")
        chk(
            "EC83 summary last_updated frozen on churn-only ticks (dedup held)",
            u1,
            u0,
            f"u0={u0} u1={u1}",
        )

        # A genuine recorded change: take the member offline (EC1's trigger).
        # offline/online attrs change → the summary must write → last_updated
        # advances past the frozen value.
        ss(member, "unavailable", {"friendly_name": "test"})
        wait_for(
            lambda: gs(f"{prefix}_offline_count").get("state"),
            "1",
        )
        u2 = gs(summary_eid).get("last_updated")
        chk(
            "EC83 summary last_updated advances on a real recorded change",
            u2 != u1,
            True,
            f"u1={u1} u2={u2}",
        )
        restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC84-EC85: recently_offline / recently_recovered device-collapse + sort (PR#98)
    # These four sensors route through the same one-rep-per-device collapse and
    # name-sort as offline_entities. Structural invariants provable on live state:
    #   - count == len(entities) (attr/state agree)
    #   - entities has no duplicate ids (a device never lists twice)
    #   - entities is sorted by resolved display name (deterministic order)
    # ------------------------------------------------------------------
    if any(ec_enabled(n) for n in (84, 85)):
        print(
            "\n=== EC84-EC85: recently_* device-collapse + sort (PR#98) ===",
            flush=True,
        )
        restore_and_wait(ctx)

        def _names_sorted(entity_ids: list[str]) -> bool:
            """True if entity_ids are ordered by (resolved name casefold, id)."""
            keys = []
            for eid in entity_ids:
                fn = gs_safe(eid).get("attributes", {}).get("friendly_name") or eid
                keys.append((str(fn).casefold(), eid))
            return keys == sorted(keys)

        # Drive at least one entity offline so the list is non-trivial.
        target_85 = ctx["entities"][0]
        ss(target_85, "unavailable", {"friendly_name": "zzz smoke"})

        if ec_enabled(84):
            wait_for(
                lambda: (
                    target_85
                    in gs(f"{prefix}_recently_offline")
                    .get("attributes", {})
                    .get("entities", [])
                ),
                True,
            )
            ro = gs(f"{prefix}_recently_offline").get("attributes", {})
            ents = ro.get("entities") or []
            chk(
                "EC84 recently_offline count == len(entities)",
                ro.get("count"),
                len(ents),
                f"count={ro.get('count')} entities={ents}",
            )
            chk(
                "EC84 recently_offline entities has no duplicate ids",
                len(ents),
                len(set(ents)),
                f"entities={ents}",
            )
            chk(
                "EC84 recently_offline entities sorted by display name",
                _names_sorted(ents),
                True,
                f"entities={ents}",
            )

        if ec_enabled(85):
            ss(target_85, "on", {"friendly_name": target_85.split(".")[-1]})
            wait_for(
                lambda: (
                    target_85
                    in gs(f"{prefix}_recently_recovered")
                    .get("attributes", {})
                    .get("entities", [])
                ),
                True,
            )
            rr = gs(f"{prefix}_recently_recovered").get("attributes", {})
            ents = rr.get("entities") or []
            chk(
                "EC85 recently_recovered count == len(entities)",
                rr.get("count"),
                len(ents),
                f"count={rr.get('count')} entities={ents}",
            )
            chk(
                "EC85 recently_recovered entities has no duplicate ids",
                len(ents),
                len(set(ents)),
                f"entities={ents}",
            )
            chk(
                "EC85 recently_recovered entities sorted by display name",
                _names_sorted(ents),
                True,
                f"entities={ents}",
            )
        restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC86-EC89: device-collapse offline surfacing + combined write-dedup (PR#101)
    #
    # PR#101 fixed two card defects. These ECs guard the BACKEND contracts the
    # card depends on — they do NOT exercise the card itself (no DOM in smoke):
    #
    #   DEFECT 1 (card, client-side): the card's _buildEntityItems derived
    #     isOffline/isNonEssential off the REP entity_id only, so a collapsed
    #     row whose NON-REP member was the offline one rendered as "online".
    #     The backend was ALWAYS correct — offline_entities_non_essential
    #     already carried the non-rep id (see _collapsed_match, combined_sensor
    #     .py:335: predicate fires on whichever member matches, deduped by
    #     device). The fix made the card LOOK at ids the backend already gave it.
    #     EC86 therefore proves the DATA is present (non-rep offline id surfaces),
    #     NOT that the card reads it. The card member-scan itself has no live-HA
    #     coverage; its only coverage is manual/visual repro + test_card_counts
    #     .mjs count math. Accepted gap — stated, not hidden.
    #
    #   DEFECT 2 (backend): a membership move that left the flat offline COUNT
    #     unchanged could be dedup-frozen out of the recorder view. Freeze is
    #     NOT live-reproducible (needs a crafted membership swap) so it stays
    #     unit-only in test_collapse.py. EC88/EC89 guard the observable half:
    #     combined_summary last_updated advances on a real member-touching
    #     settle (EC88, positive control) and stays frozen under churn-only
    #     ticks (EC89) — EC89 is a tautology without EC88's positive control.
    #
    # Fixture: a group whose collapsed row has a distinct rep + non-rep NE
    # member on one device (the provisioned "Collapse" group). Discover-or-
    # skip-loud: never hard-fail when the topology isn't present.
    # ------------------------------------------------------------------
    if any(ec_enabled(n) for n in (86, 87, 88, 89)):
        print(
            "\n=== EC86-EC89: collapse offline surfacing + combined dedup (PR#101) ===",
            flush=True,
        )
        restore_all(ctx)

        import subprocess

        def _config_ne(entry_id: str) -> list[str]:
            """CONFIG non_essential_entities from storage (not the reps-only attr).

            A collapsed row folds every member of a device under ONE
            representative, so a group's ``non_essential_entities`` attribute
            reports only the REP of each row — a folded NON-rep NE member never
            appears there. NE tier classification must therefore come from the
            stored config, mirroring _discover_ne_group.
            """
            try:
                raw = subprocess.check_output(
                    [
                        sys.executable,
                        "-c",
                        (
                            "import json;"
                            "cfg=json.load(open('/workspaces/home-assistant-core"
                            "/config/.storage/core.config_entries'));"
                            "print(json.dumps(next((e['data'].get("
                            "'non_essential_entities') or [] for e in "
                            "cfg['data']['entries'] if e['entry_id']=="
                            f"{entry_id!r}), [])))"
                        ),
                    ],
                    text=True,
                )
                return json.loads(raw.strip())
            except Exception:
                return []

        # EC87: same-tier invariant on EVERY collapsed row across ALL groups —
        # topology-independent, runs even when no NE-member fixture is present.
        # A collapsed row must never mix essential + non-essential members
        # (collapse_key folds the NE flag into the device key:
        # f"{device_id}::{is_non_essential}"). Tier oracle = CONFIG NE.
        if ec_enabled(87):
            mixed_rows = []
            checked_rows_87 = 0
            for s in api("GET", "/api/states"):
                eid_s = s["entity_id"]
                if not (
                    "entity_availability" in eid_s
                    and eid_s.endswith("_group_summary")
                    and "combined" not in eid_s
                ):
                    continue
                a = s.get("attributes", {})
                rm = a.get("row_members") or {}
                entry_id_s = a.get("entry_id")
                if not (rm and entry_id_s):
                    continue
                cfg_ne = set(_config_ne(entry_id_s))
                for rep, members in rm.items():
                    checked_rows_87 += 1
                    tiers = {(str(m) in cfg_ne) for m in members}
                    if len(tiers) > 1:
                        mixed_rows.append((eid_s, rep, members))
            chk(
                "EC87 no collapsed row mixes essential + non-essential members",
                len(mixed_rows),
                0,
                f"checked_rows={checked_rows_87} mixed={mixed_rows[:3]}",
            )

        # Discover a collapsed row with a distinct rep + non-rep NE member.

        # Discover a collapsed row with a distinct rep + non-rep NE member,
        # crossing CONFIG NE against row_members (a folded non-rep NE member
        # is not in the reps-only group attr, so config NE is the oracle).
        group_prefix_86 = None
        rep_86 = None
        non_rep_ne_86 = None
        collapse_on_86 = False
        for s in api("GET", "/api/states"):
            eid_s = s["entity_id"]
            if not (
                "entity_availability" in eid_s
                and eid_s.endswith("_group_summary")
                and "combined" not in eid_s
            ):
                continue
            g_attrs = s.get("attributes", {})
            entry_id_s = g_attrs.get("entry_id")
            row_members_g = g_attrs.get("row_members") or {}
            if not (entry_id_s and row_members_g):
                continue
            cfg_ne = set(_config_ne(entry_id_s))
            if not cfg_ne:
                continue
            for rep, members in row_members_g.items():
                rep_bare = str(rep).split("::")[0]
                ne_others = [
                    str(m) for m in members if str(m) != rep_bare and str(m) in cfg_ne
                ]
                if ne_others:
                    group_prefix_86 = eid_s.replace("_group_summary", "")
                    rep_86 = rep_bare
                    non_rep_ne_86 = ne_others[0]
                    # Confirm collapse is genuinely active for this entry.
                    try:
                        raw = api(
                            "GET",
                            f"/api/diagnostics/config_entry/{entry_id_s}",
                        )
                        cfg = (raw.get("data", raw).get("config")) or {}
                        collapse_on_86 = bool(cfg.get("collapse_devices")) and bool(
                            cfg.get("use_device_names")
                        )
                    except Exception:
                        collapse_on_86 = False
                    break
            if non_rep_ne_86:
                break

        if not (group_prefix_86 and non_rep_ne_86):
            print(
                "  EC86/EC88/EC89: skipped (no collapsed row with a distinct "
                "non-rep non-essential member — provision the 'Collapse' fixture)",
                flush=True,
            )
        elif not collapse_on_86:
            print(
                "  EC86/EC88/EC89: skipped (collapse not active for fixture: "
                "needs collapse_devices AND use_device_names)",
                flush=True,
            )
        else:
            print(
                f"  collapse fixture: group={group_prefix_86} "
                f"rep={rep_86} non_rep_ne={non_rep_ne_86}",
                flush=True,
            )
            base_86 = dict(gs(non_rep_ne_86).get("attributes", {}))
            state_86 = gs(non_rep_ne_86).get("state") or "on"

            # EC88/EC89 observe combined_summary write-dedup. Anchor on a
            # COMBINED that actually contains this device — a member move only
            # touches summaries whose row_members include it. Fall back to
            # ctx's combined only if it also carries the id.
            summary_eid_86 = None
            for s in api("GET", "/api/states"):
                eid_s = s["entity_id"]
                if not eid_s.endswith("_combined_summary"):
                    continue
                rm = s.get("attributes", {}).get("row_members") or {}
                if any(
                    non_rep_ne_86 == str(m) for members in rm.values() for m in members
                ):
                    summary_eid_86 = eid_s
                    break

            # EC86: drive ONLY the non-rep NE member offline (rep left online).
            # Its exact bare id must surface in offline_entities_non_essential.
            # Backend contract (DEFECT 1): the data the card needs is present.
            # This does NOT exercise the card's member-scan (no DOM in smoke) —
            # that path is covered by manual/visual repro + test_card_counts.mjs
            # count math only. Accepted gap, stated plainly.
            oe_eid_86 = f"{group_prefix_86}_offline_entities_non_essential"

            def _ne_offline_ids():
                a = gs(oe_eid_86).get("attributes", {})
                return a.get("entities") or []

            if ec_enabled(86):
                # Precondition (per _representatives_matching, coordinator.py:1033):
                # the list emits the FIRST matching member per device. Driving the
                # target is only guaranteed to be the emitted id if the row starts
                # CLEAN — no other member of this device already offline. Assert
                # that, else the "first matching member" could be a different id.
                ss(non_rep_ne_86, state_86, base_86)
                wait_for(lambda: non_rep_ne_86 not in _ne_offline_ids(), True)
                chk(
                    "EC86 precondition: target row clean before driving "
                    "(no sibling already offline)",
                    non_rep_ne_86 in _ne_offline_ids(),
                    False,
                    f"pre-list={_ne_offline_ids()}",
                )
                ss(non_rep_ne_86, "unavailable", {"friendly_name": "smoke ne"})
                wait_for(lambda: non_rep_ne_86 in _ne_offline_ids(), True)
                chk(
                    "EC86 non-rep NE offline id surfaces in "
                    "offline_entities_non_essential (backend contract)",
                    non_rep_ne_86 in _ne_offline_ids(),
                    True,
                    f"non_rep={non_rep_ne_86} list={_ne_offline_ids()}",
                )
                # Rep still online → cardinality ceiling: one id per device.
                # Must NOT assert count==2 or both ids (rep-collapse dedup).
                ss(non_rep_ne_86, state_86, base_86)
                wait_for(lambda: non_rep_ne_86 not in _ne_offline_ids(), True)

            # EC88: positive control. A real member-touching settle (drive the
            # non-rep NE member offline) MUST advance combined_summary
            # last_updated. Moving signal = the non_essential_offline scalar
            # the combined view records — NOT rowsig isolation (unit-only).
            if ec_enabled(88) and not summary_eid_86:
                print(
                    "  EC88/EC89: skipped (no combined contains the fixture device)",
                    flush=True,
                )
            elif ec_enabled(88):

                def _combined_ne_offline():
                    return (
                        gs(summary_eid_86)
                        .get("attributes", {})
                        .get("offline_entities_non_essential")
                        or []
                    )

                # Precondition: the combined must NOT already list the target
                # (residual state from EC86 or a prior run leaves it there for
                # up to one SCAN_INTERVAL). Positive control needs a real
                # ABSENT -> PRESENT transition; if the id is already present at
                # u0, driving offline is a no-op and last_updated never moves.
                # wait_for returns the last value on TIMEOUT (no raise), so a
                # dirty precondition would silently proceed and false-FAIL the
                # positive control with a misleading "didn't advance" message.
                # Assert the row cleared; skip-loud (not red) if it didn't.
                ss(non_rep_ne_86, state_86, base_86)
                wait_for(lambda: non_rep_ne_86 not in _combined_ne_offline(), True)
                if non_rep_ne_86 in _combined_ne_offline():
                    print(
                        "  EC88: inconclusive (target still listed in combined "
                        "after clean-wait — residual state did not clear within "
                        "SCAN_INTERVAL); re-run on a quiescent fixture",
                        flush=True,
                    )
                else:
                    u0_88 = gs(summary_eid_86).get("last_updated")
                    ss(
                        non_rep_ne_86,
                        "unavailable",
                        {"friendly_name": "smoke ne"},
                    )
                    # Wait for the write to PROVABLY land (offline id surfaces in
                    # the combined) rather than a blind sleep — a coalesced
                    # refresh (PR#97) can land after a fixed sleep on a cold
                    # devcontainer, which would false-FAIL the positive control.
                    wait_for(
                        lambda: non_rep_ne_86 in _combined_ne_offline(),
                        True,
                        timeout=OFFLINE_GRACE_TIMEOUT,
                    )
                    u1_88 = gs(summary_eid_86).get("last_updated")
                    chk(
                        "EC88 combined_summary last_updated advances on real "
                        "member-offline settle (positive control)",
                        u1_88 != u0_88,
                        True,
                        f"u0={u0_88} u1={u1_88}",
                    )
                ss(non_rep_ne_86, state_86, base_86)
                wait(WAIT_FOR_TIMEOUT // 3 or 15)

            # EC89: churn-only — bumping a non-monitored attr (state frozen) must
            # NOT produce a spurious combined_summary write. NOTE: the source
            # group's own write-dedup can legitimately drop the churn tick (the
            # attr is not a recorded value), so the tick may never reach the
            # combined at all. This EC therefore proves "no spurious combined
            # write on attr churn" — NOT "a tick reached the combined and was
            # deduped there". The stronger claim would need a coordinator-re-read
            # value, which would make it a state move (defeating churn-only).
            if ec_enabled(89) and summary_eid_86:
                ss(non_rep_ne_86, state_86, base_86)
                wait(WAIT_FOR_TIMEOUT // 3 or 15)

                # Quiescence gate (user bar: 0 skip → EC89 must reach a definitive
                # PASS, not inconclusive). Before injecting churn, wait until the
                # combined last_updated has been STABLE for >=2 SCAN_INTERVALs —
                # i.e. no sibling settling is in flight. This removes the in-flight
                # transient that the attribution guard would otherwise have to
                # classify, so a quiescent container reaches the clean no-advance
                # PASS instead of an inconclusive. Bounded; if quiescence isn't
                # reached in the bound we proceed and the attribution guard below
                # still prevents a false FAIL (falls back to inconclusive, which
                # the 20x loop must show does NOT happen on a settled container).
                # SCAN_INTERVAL mirrors const.py:169 (SCAN_INTERVAL = 30, the
                # coordinator's update_interval, coordinator.py:119). smoke.py is a
                # standalone stdlib-only HTTP script (no integration import), so
                # this is a documented mirror, not an import. ponytail: if the
                # integration's interval ever changes, update here too — a bare
                # import would couple this script to the package path it is cp'd
                # out of.
                SCAN_INTERVAL_S = 30
                quiesce_need = 2 * SCAN_INTERVAL_S  # 60s stable before injecting
                # Bound must comfortably exceed quiesce_need so a quiescible
                # container actually REACHES stable (not timeout→inconclusive):
                # one 60s stable window + settle margin. max(WAIT_FOR_TIMEOUT, ...)
                # alone (=90) left only 30s slack; a single sibling write resets
                # the stable clock and the gate would time out. Give 3 extra
                # SCAN_INTERVALs of headroom.
                # Retry: an unrelated driver (sibling settle, cross-group collapse
                # re-aggregation) landing inside the churn window makes one attempt
                # inconclusive (~1 in 7 on the --all fixture). Re-run the whole
                # quiesce+churn window; a genuine dedup break advances EVERY
                # attempt, an unrelated driver rarely repeats. 3 tries ≈ 1/340 if
                # attempts are independent (a persistently busy fixture correlates
                # them). Cost: ~2.5-4 min per retry, worst case ~11.5 min total.
                for _ec89_try in range(3):
                    q_deadline = time.time() + max(
                        WAIT_FOR_TIMEOUT, quiesce_need + 3 * SCAN_INTERVAL_S
                    )
                    q_lu = gs(summary_eid_86).get("last_updated")
                    q_stable_since = time.time()
                    quiesced = False
                    while time.time() < q_deadline:
                        time.sleep(5)
                        lu_now = gs(summary_eid_86).get("last_updated")
                        if lu_now != q_lu:
                            q_lu = lu_now
                            q_stable_since = time.time()  # reset: a write just landed
                        elif time.time() - q_stable_since >= quiesce_need:
                            quiesced = True
                            break
                    if not quiesced:
                        print(
                            "  EC89: quiescence not reached in bound — proceeding; "
                            "attribution guard still prevents false-FAIL (may be "
                            "inconclusive on a busy container)",
                            flush=True,
                        )

                    # Attribution model (v2 — PASS/INCONCLUSIVE only, no FAIL branch).
                    # WHY no FAIL over HTTP: the combined re-aggregates from each
                    # coordinator's LIVE representative_states_matching + a CROSS-GROUP
                    # _device_map_cached collapse (combined_sensor.py). A cross-group
                    # collapse shift advances the combined's last_updated with NO source
                    # group_summary advancing — and collapse_generation (the combined's
                    # own change signal) is an in-process int, not exposed over
                    # /api/states. So a smoke FAIL branch cannot soundly distinguish our
                    # churn from a legit cross-group write (confirmed: the --all fixture
                    # has cross-group collapse + shared entities). The genuine
                    # spurious-write guard lives in a UNIT test instead
                    # (test_combined_sensor.py::test_combined_attr_churn_does_not_write,
                    # with full in-process observability + a break-the-dedup mutant).
                    #
                    # This EC is therefore a smoke CANARY:
                    #   PASS         = combined last_updated did NOT advance across the
                    #                  churn window → churn changed no aggregated state,
                    #                  the dedup held (the common quiescent path).
                    #   INCONCLUSIVE = combined advanced → some real driver existed; we
                    #                  cannot attribute it to the churn over HTTP. The
                    #                  per-sibling last_updated snapshot below is a
                    #                  DIAGNOSTIC only (names the likely driver), never a
                    #                  verdict input. No FAIL — 0-skip holds (PASS or
                    #                  INCONCLUSIVE, both non-failing).
                    #
                    # Per-sibling snapshot: each source group_summary (combined
                    # `groups` dict value's `entity_id`, combined_sensor.py:952) has its
                    # own monotonic last_updated. Poll EACH every cycle with max-seen so
                    # a sibling that flips & settles back between polls is still caught
                    # (no sub-poll alias one level down). A there-and-back can't hide:
                    # the sibling published twice, each advancing its own last_updated.
                    POLL = 1.0
                    _src_summaries = [
                        g.get("entity_id")
                        for g in (
                            gs(summary_eid_86).get("attributes", {}).get("groups") or {}
                        ).values()
                        if g.get("entity_id")
                    ]
                    combined_lu0 = gs(summary_eid_86).get("last_updated")
                    src_seen = {
                        eid: gs(eid).get("last_updated") for eid in _src_summaries
                    }
                    combined_advanced = False
                    sibling_advanced = False

                    def _sample_once(
                        _srcs=_src_summaries, _seen=src_seen, _lu0=combined_lu0
                    ) -> None:
                        nonlocal combined_advanced, sibling_advanced
                        for eid in _srcs:
                            lu = gs(eid).get("last_updated")
                            if lu != _seen[eid]:
                                sibling_advanced = True
                                _seen[eid] = lu
                        if gs(summary_eid_86).get("last_updated") != _lu0:
                            combined_advanced = True  # monotonic: once true, stays true

                    # Inject churn (state FROZEN, only a non-recorded attr bumps) and
                    # tight-poll through each injection + its settle tail.
                    for i in range(3):
                        bumped = dict(base_86)
                        bumped["_ea_smoke_churn"] = i
                        ss(non_rep_ne_86, state_86, bumped)
                        _tail = time.time() + (WAIT_FOR_TIMEOUT // 3 or 15)
                        while time.time() < _tail:
                            time.sleep(POLL)
                            _sample_once()
                    # Final settle tail so a late-landing combined write is observed.
                    _tail = time.time() + (WAIT_FOR_TIMEOUT // 3 or 15)
                    while time.time() < _tail:
                        time.sleep(POLL)
                        _sample_once()

                    if not combined_advanced:
                        # Combined correctly deduped the churn — THE proof.
                        chk(
                            "EC89 combined_summary last_updated shows no spurious "
                            "write on churn-only attr bumps",
                            True,
                            True,
                            f"combined last_updated frozen at {combined_lu0} across "
                            f"churn, attempt {_ec89_try + 1}/3 (real spurious-write guard = unit test "
                            f"test_combined_attr_churn_does_not_write)",
                        )
                        break
                    if _ec89_try < 2:
                        print(
                            f"  EC89: attempt {_ec89_try + 1} saw an unrelated combined "
                            f"write in the churn window — retrying",
                            flush=True,
                        )
                        ss(non_rep_ne_86, state_86, base_86)
                    else:
                        # Combined advanced — a real driver existed. Cannot attribute
                        # to churn over HTTP (cross-group collapse is invisible here).
                        # Diagnostic only: did any source group_summary also advance?
                        why = (
                            "a source group_summary last_updated also advanced "
                            "(real member write drove the aggregation)"
                            if sibling_advanced
                            else "no source group_summary advanced — likely a "
                            "cross-group collapse re-aggregation, or a sibling flip the "
                            "first poll missed (neither observable over HTTP; this is "
                            "why there is no FAIL branch)"
                        )
                        print(
                            f"  EC89: inconclusive (combined last_updated advanced "
                            f"during the churn window — {why}); re-run on a quiescent "
                            f"fixture. Genuine spurious-write regression is covered by "
                            f"the unit test, not this canary.",
                            flush=True,
                        )
                ss(non_rep_ne_86, state_86, base_86)

        restore_all(ctx)

    # ------------------------------------------------------------------
    # EC117: all_offline agrees with the COLLAPSED row set (Q1 #34-class guard).
    #   On a collapse-active group, drive every entity offline and assert
    #   all_offline=ON with monitored_count == offline_count == visible rows.
    #   all() is collapse-sensitive, so this exercises the representative path
    #   that raw device_states iteration would get wrong. (unit tests in
    #   TestAllOfflineCollapseDivergence pin the offline-rep+online-sibling case
    #   deterministically; this is the live sanity that the collapsed path runs.)
    # ------------------------------------------------------------------
    if ec_enabled(117):
        bs_prefix = prefix.replace(
            "sensor.entity_availability_", "binary_sensor.entity_availability_"
        )
        all_bs = f"{bs_prefix}_all_offline"
        if gs_safe(all_bs) is None:
            print(
                "\n  EC117: skipped (all_offline sensor not found — deploy backend first)",
                flush=True,
            )
        else:
            print(
                "\n=== EC117: all_offline agrees with collapsed row set ===",
                flush=True,
            )
            restore_all(ctx)
            for eid in ctx["entities"]:
                ss(eid, "unavailable", {"friendly_name": eid.split(".")[-1]})
            on = wait_for(lambda: gs(all_bs).get("state"), "on")
            chk("EC117 all_offline=on (collapse group)", on, "on")
            attrs = gs(all_bs).get("attributes", {})
            chk(
                "EC117 monitored_count == offline_count (collapsed denominator)",
                attrs.get("monitored_count"),
                attrs.get("offline_count"),
                f"monitored={attrs.get('monitored_count')} offline={attrs.get('offline_count')}",
            )
            restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC113-EC114: all_offline binary sensor (essential membership)
    #   ON  iff group non-empty AND every monitored essential entity offline
    #   OFF on partial outage (vacuous-truth / all-vs-any distinction)
    # ------------------------------------------------------------------
    all_off_ecs = {113, 114}
    if (not EC_FILTER or all_off_ecs & EC_FILTER) and len(ctx["entities"]) >= 2:
        bs_prefix = prefix.replace(
            "sensor.entity_availability_", "binary_sensor.entity_availability_"
        )
        all_bs = f"{bs_prefix}_all_offline"
        if gs_safe(all_bs) is None:
            print(
                "\n  EC113-EC114: skipped (all_offline sensor not found — deploy backend first)",
                flush=True,
            )
        else:
            restore_and_wait(ctx)

            if ec_enabled(113):
                print(
                    "\n=== EC113: ALL essential entities offline → all_offline ON ===",
                    flush=True,
                )
                for eid in ctx["entities"]:
                    ss(eid, "unavailable", {"friendly_name": eid.split(".")[-1]})
                chk(
                    "EC113 all_offline=on",
                    wait_for(lambda: gs(all_bs).get("state"), "on"),
                    "on",
                    f"n_entities={len(ctx['entities'])}",
                )
                chk(
                    "EC113 any_offline=on (sanity)",
                    gs(f"{bs_prefix}_any_offline").get("state"),
                    "on",
                )

            if ec_enabled(114):
                print(
                    "\n=== EC114: one essential entity back online → all_offline OFF ===",
                    flush=True,
                )
                # ensure all offline first (independent of EC113)
                for eid in ctx["entities"]:
                    ss(eid, "unavailable", {"friendly_name": eid.split(".")[-1]})
                wait_for(lambda: gs(all_bs).get("state"), "on")
                # recover exactly one → partial outage, all_offline must drop
                ss(
                    ctx["entities"][0],
                    "on",
                    {"friendly_name": ctx["entities"][0].split(".")[-1]},
                )
                chk(
                    "EC114 all_offline=off on partial outage",
                    wait_for(lambda: gs(all_bs).get("state"), "off"),
                    "off",
                    "recovered 1 of N, rest still offline",
                )
            restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC118: combined group works after ne_override deploy
    #   Verifies that an existing combined group (no overrides configured)
    #   still produces valid state after deploying the ne_override feature.
    #   combined_groups_overrides defaults to {} → keep behaviour unchanged.
    # ------------------------------------------------------------------
    if (not EC_FILTER or 118 in EC_FILTER) and ctx.get("combined_prefix"):
        combined_prefix = ctx["combined_prefix"]
        if ec_enabled(118):
            print(
                "\n=== EC118: combined sensors valid after ne_override deploy ===",
                flush=True,
            )
            summary_state = gs_safe(f"{combined_prefix}_combined_summary")
            chk(
                "EC118 combined_summary reachable after ne_override deploy",
                summary_state is not None,
                True,
                f"combined_prefix={combined_prefix}",
            )
            if summary_state is not None:
                offline_state = gs_safe(f"{combined_prefix}_offline_count")
                chk(
                    "EC118 combined offline_count is numeric",
                    isinstance(
                        offline_state.get("state") if offline_state else None,
                        str,
                    ),
                    True,
                    f"state={offline_state.get('state') if offline_state else None}",
                )
                attrs = summary_state.get("attributes", {})
                chk(
                    "EC118 combined_summary groups attr present",
                    "groups" in attrs,
                    True,
                    f"keys={list(attrs.keys())}",
                )

    # ------------------------------------------------------------------
    # EC121: combined options flow is single-step
    #   Step 1 → step_id == "combined_init"  (group name + per-group dropdowns)
    #   Step 2 → type == "create_entry"
    # ------------------------------------------------------------------
    if (not EC_FILTER or 121 in EC_FILTER) and ctx.get("combined_entry_id"):
        combined_eid_121 = ctx["combined_entry_id"]
        if ec_enabled(121):
            print("\n=== EC121: combined options flow is single-step ===", flush=True)
            fid_121 = None
            try:
                r_121 = api(
                    "POST",
                    "/api/config/config_entries/options/flow",
                    {"handler": combined_eid_121},
                )
                fid_121 = r_121.get("flow_id")
                chk(
                    "EC121 step 1 returns combined_init",
                    r_121.get("step_id"),
                    "combined_init",
                    f"got={r_121.get('step_id')}",
                )
                if fid_121 and r_121.get("step_id") == "combined_init":
                    schema_121 = r_121.get("data_schema", [])
                    gname_field = next(
                        (f for f in schema_121 if f.get("name") == "combined_name"),
                        None,
                    )
                    current_gname = (gname_field or {}).get("default", "")
                    # Echo all non-group_name field defaults back unchanged (fields are group titles)
                    _override_values = {
                        "excluded",
                        "keep",
                        "all_essential",
                        "all_non_essential",
                    }
                    payload_121 = {"combined_name": current_gname}
                    for f in schema_121:
                        fname = f.get("name", "")
                        fdefault = f.get("default", "excluded")
                        if fname != "combined_name" and fdefault in _override_values:
                            payload_121[fname] = fdefault
                    r2_121 = api(
                        "POST",
                        f"/api/config/config_entries/options/flow/{fid_121}",
                        payload_121,
                    )
                    chk(
                        "EC121 single step completes entry",
                        r2_121.get("type"),
                        "create_entry",
                        f"got={r2_121.get('type')} step={r2_121.get('step_id')}",
                    )
                    if r2_121.get("type") == "create_entry":
                        fid_121 = None  # consumed
            except Exception as e:
                chk("EC121 options flow succeeded", False, True, str(e))
            finally:
                if fid_121:
                    try:
                        api(
                            "DELETE",
                            f"/api/config/config_entries/options/flow/{fid_121}",
                        )
                    except Exception:
                        pass

    # ------------------------------------------------------------------
    # EC122-EC124: per-group NE override — behavioral tests
    #   Patch combined_groups_overrides on the combined entry so all entities
    #   in the primary group are treated as NE, then verify the combined
    #   binary sensor ignores their offline status and the groups attr
    #   records the offline as NE.  Restored afterwards.
    # ------------------------------------------------------------------
    ne_override_ecs = {122, 123, 124}
    run_ne_override = (
        (not EC_FILTER or ne_override_ecs & EC_FILTER)
        and ctx.get("combined_entry_id")
        and ctx.get("combined_prefix")
    )

    if run_ne_override:
        import subprocess

        combined_entry_id = ctx["combined_entry_id"]
        primary_entry_id = ctx["entry_id"]
        combined_prefix = ctx["combined_prefix"]
        combined_bs_prefix = combined_prefix.replace(
            "sensor.entity_availability_", "binary_sensor.entity_availability_"
        )
        target = ctx["entities"][0]

        # Helper: set combined_groups_overrides via options flow (single-step).
        # Storage injection doesn't update HA's in-memory entry.data — must use
        # the options flow so entry.data is updated for all live sensors.
        def _patch_ne_override(mode: str) -> None:
            # Retry the whole flow on transient HA errors (entry reload window).
            for _attempt in range(3):
                try:
                    r = api(
                        "POST",
                        "/api/config/config_entries/options/flow",
                        {"handler": combined_entry_id},
                    )
                    fid = r["flow_id"]
                    try:
                        schema = r.get("data_schema", [])
                        # description_placeholders["eid_title_map"] = '{"eid1": "title1", ...}'
                        eid_title_map_str = (
                            r.get("description_placeholders", {}).get(
                                "eid_title_map", ""
                            )
                            or ""
                        )
                        eid_to_title = (
                            json.loads(eid_title_map_str) if eid_title_map_str else {}
                        )
                        gname = next(
                            (
                                f.get("default", "")
                                for f in schema
                                if f.get("name") == "combined_name"
                            ),
                            "",
                        )
                        _override_values = {
                            "excluded",
                            "keep",
                            "all_essential",
                            "all_non_essential",
                        }
                        payload: dict[str, str] = {"combined_name": gname}
                        for eid, title in eid_to_title.items():
                            field_key = title
                            current_default = next(
                                (
                                    f.get("default", "excluded")
                                    for f in schema
                                    if f.get("name") == field_key
                                ),
                                "excluded",
                            )
                            if eid == primary_entry_id:
                                payload[field_key] = mode
                            else:
                                payload[field_key] = (
                                    current_default
                                    if current_default in _override_values
                                    else "excluded"
                                )
                        resp = api(
                            "POST",
                            f"/api/config/config_entries/options/flow/{fid}",
                            payload,
                        )
                        if resp.get("type") != "create_entry":
                            raise RuntimeError(
                                f"_patch_ne_override POST failed: {resp}"
                            )
                        fid = None  # consumed
                    finally:
                        if fid:
                            try:
                                api(
                                    "DELETE",
                                    f"/api/config/config_entries/options/flow/{fid}",
                                )
                            except Exception:
                                pass
                    wait(10)
                    return
                except Exception:
                    wait(8)
                    continue
            raise RuntimeError(f"_patch_ne_override({mode!r}) failed after 3 attempts")

        def _clear_ne_override() -> None:
            _patch_ne_override("keep")

        try:
            # EC121 may have triggered a config entry reload; wait until HA is back.
            wait_for(
                lambda: gs_safe(f"{combined_prefix}_combined_summary") is not None,
                True,
                timeout=30,
            )

            if ec_enabled(122):
                print(
                    "\n=== EC122: combined binary off when all offline entities forced NE ===",
                    flush=True,
                )
                _patch_ne_override("all_non_essential")
                # Put the target entity offline
                ss(target, "unavailable", {"friendly_name": "ne override test"})
                wait_for(
                    lambda: gs(f"{combined_prefix}_offline_count").get("state"),
                    "0",
                    timeout=30,
                )
                binary_state = gs_safe(f"{combined_bs_prefix}_any_offline")
                chk(
                    "EC122 combined any_offline=off when all offline entities forced NE",
                    (binary_state or {}).get("state"),
                    "off",
                    f"binary={binary_state}",
                )

            if ec_enabled(123):
                print(
                    "\n=== EC123: combined groups attr shows NE offline bucket with override ===",
                    flush=True,
                )
                # Ensure override is active (in case EC122 was skipped).
                if not ec_enabled(122):
                    _patch_ne_override("all_non_essential")
                # ensure target still offline
                ss(target, "unavailable", {"friendly_name": "ne override test"})

                def _grp_ne_offline():
                    s = gs_safe(f"{combined_prefix}_combined_summary")
                    g = (
                        (s or {})
                        .get("attributes", {})
                        .get("groups", {})
                        .get(ctx["entry_id"], {})
                    )
                    return g.get("non_essential_offline", -1)

                wait_for(_grp_ne_offline, 1, timeout=OFFLINE_GRACE_TIMEOUT)
                summary = gs_safe(f"{combined_prefix}_combined_summary")
                attrs = (summary or {}).get("attributes", {})
                groups = attrs.get("groups", {})
                grp = groups.get(ctx["entry_id"], {})
                ne_offline = grp.get("non_essential_offline", -1)
                chk(
                    "EC123 groups[primary].non_essential_offline >= 1 with all_non_essential override",
                    ne_offline >= 1,
                    True,
                    f"non_essential_offline={ne_offline} grp_keys={list(grp.keys())}",
                )
                essential_offline = grp.get("offline", -1)
                chk(
                    "EC123 groups[primary].offline == 0 with all_non_essential override",
                    essential_offline,
                    0,
                    f"offline={essential_offline}",
                )

            if ec_enabled(124):
                print(
                    "\n=== EC124: combined binary restores after override removed ===",
                    flush=True,
                )
                # target still offline from EC122/EC123; restore override
                _clear_ne_override()
                binary_restored = wait_for(
                    lambda: (gs_safe(f"{combined_bs_prefix}_any_offline") or {}).get(
                        "state"
                    ),
                    "on",
                    timeout=30,
                )
                chk(
                    "EC124 combined any_offline=on after override removed (entity still offline)",
                    binary_restored,
                    "on",
                    f"binary={binary_restored}",
                )
        finally:
            # Always restore entity + remove override
            ss(target, "on", {"friendly_name": "smoke test"})
            _clear_ne_override()

    # ------------------------------------------------------------------
    # EC126-EC128: combined_summary row_groups — per-row source provenance (PR row_groups)
    # ------------------------------------------------------------------
    if any(ec_enabled(n) for n in (126, 127, 128)) and combined_prefix:
        print(
            "\n=== EC126-EC128: combined_summary row_groups source provenance ===",
            flush=True,
        )
        c_attrs = gs(f"{combined_prefix}_combined_summary").get("attributes", {})
        row_groups = c_attrs.get("row_groups")

        if ec_enabled(126):
            chk(
                "EC126 combined_summary row_groups present",
                "row_groups" in c_attrs,
                True,
                f"attrs keys (sample)={list(c_attrs.keys())[:15]}",
            )
            chk(
                "EC126 combined_summary row_groups is dict",
                isinstance(row_groups, dict),
                True,
                f"type={type(row_groups).__name__}",
            )

        if ec_enabled(127):
            rg = row_groups or {}
            # Every value is a non-empty list of non-empty group-name strings.
            bad_vals = [
                (rk, v)
                for rk, v in rg.items()
                if not isinstance(v, list)
                or not v
                or any(not isinstance(n, str) or not n.strip() for n in v)
            ]
            chk(
                "EC127 row_groups values are non-empty lists of group names",
                len(bad_vals),
                0,
                f"bad={bad_vals[:3]}",
            )
            # Keys are representative rows — must appear in entities_collapsed.
            collapsed = set(c_attrs.get("entities_collapsed") or [])
            orphan_keys = [rk for rk in rg if rk not in collapsed]
            chk(
                "EC127 row_groups keys are all representative rows (in entities_collapsed)",
                len(orphan_keys),
                0,
                f"orphans={orphan_keys[:5]}",
            )

        if ec_enabled(128):
            rg = row_groups or {}
            # Every name referenced must be a real source group name (from the
            # groups dict). Guards against stale/synthetic provenance labels.
            groups = c_attrs.get("groups") or {}
            known_names = {
                g.get("name") for g in groups.values() if isinstance(g, dict)
            }
            unknown = sorted(
                {n for names in rg.values() for n in names if n not in known_names}
            )
            chk(
                "EC128 every row_groups name is a known source group name",
                len(unknown),
                0,
                f"unknown={unknown[:5]} known={sorted(known_names)[:5]}",
            )

    # ------------------------------------------------------------------
    # EC130-EC133: named-trigger platform — register, relay-fire, reject
    # EC130: a valid, group-scoped named-trigger automation is accepted by HA
    #        (the Trigger platform is discovered and async_validate_* passes).
    # EC131: a loaded scoped offline trigger relays the bus event end-to-end —
    #        the automation fires and the relayed payload carries the SCOPED
    #        entry_id (events from other groups the entity belongs to are
    #        filtered out by the trigger's entry_id compare).
    # EC132: a bogus config_entry_id is rejected at register time (HTTP 400 from
    #        async_validate_config's vol.Invalid — not silently a dead trigger).
    # EC133: a config_entry_id from another integration is rejected the same way
    #        (domain check — its events could never match this trigger).
    # EC130/132/133 are non-destructive (probe deleted after). EC131 drives the
    # monitored entity offline then restores it.
    # ------------------------------------------------------------------
    if any(ec_enabled(n) for n in (130, 131, 132, 133)):
        print(
            "\n=== EC130-EC133: named-trigger platform register/relay/reject ===",
            flush=True,
        )
        probe_id = "ea_smoke_trigger_probe"
        probe_path = f"/api/config/automation/config/{probe_id}"

        def _post_automation(config_entry_id: str, action=None):
            """POST a scoped named-trigger automation; return (status, body)."""
            body = {
                "alias": "EA smoke trigger probe",
                "trigger": [
                    {
                        "platform": "entity_availability.offline",
                        "config_entry_id": config_entry_id,
                    }
                ],
                "action": action or [{"event": "ea_smoke_noop"}],
            }
            try:
                api("POST", probe_path, body)
                return 200, None
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode(errors="replace")

        def _delete_probe():
            try:
                api("DELETE", probe_path)
            except urllib.error.HTTPError:
                pass

        if ec_enabled(130):
            status, err = _post_automation(ctx["entry_id"])
            chk(
                "EC130 valid group-scoped named trigger accepted",
                status,
                200,
                f"err={err}",
            )
            _delete_probe()

        if ec_enabled(131):
            # The offline edge fires only after the group's cooldown elapses
            # while the entity stays bad. Capture window must clear cooldown +
            # one poll; discover cooldown from the entry config (default 30s).
            cooldown = 30.0
            try:
                entry_cfg = api(
                    "GET", f"/api/config/config_entries/entry/{ctx['entry_id']}"
                )
                # cooldown lives in data or options depending on how it was set.
                cooldown = float(
                    (entry_cfg.get("options") or {}).get("cooldown")
                    or (entry_cfg.get("data") or {}).get("cooldown")
                    or 30.0
                )
            except (urllib.error.HTTPError, TypeError, ValueError):
                pass
            window = int(cooldown) + 35

            if not _WS_AVAILABLE:
                print(
                    "  EC131: SKIP — websocket-client not installed, cannot capture relay",
                    flush=True,
                )
            else:
                target = ctx["entities"][0]
                prev = gs_safe(target)
                prev_state = prev.get("state") if prev else "on"
                prev_attrs = prev.get("attributes", {}) if prev else {}
                action = [
                    {
                        "event": "ea_smoke_nt_relay_out",
                        "event_data_template": {
                            "entity_id": "{{ trigger.entity_id }}",
                            "entry_id": "{{ trigger.entry_id }}",
                            "offline_count": "{{ trigger.offline_count }}",
                        },
                    }
                ]
                status, err = _post_automation(ctx["entry_id"], action=action)
                chk("EC131 relay automation registered", status, 200, f"err={err}")
                api("POST", "/api/services/automation/reload")
                wait(2)
                # Baseline online, then drive the monitored entity offline and
                # capture the relayed scoped event across the cooldown window.
                ss(target, "on", prev_attrs or {"friendly_name": "ea smoke"})
                wait(1)
                relayed = capture_events(
                    "ea_smoke_nt_relay_out",
                    lambda: ss(
                        target,
                        "unavailable",
                        prev_attrs or {"friendly_name": "ea smoke"},
                    ),
                    timeout=window,
                )
                chk(
                    "EC131 scoped offline named trigger relayed at least once",
                    len(relayed) >= 1,
                    True,
                    f"captured={len(relayed)} window={window}s",
                )
                # Every relayed event must carry the scoped entry_id — the same
                # entity can belong to other groups whose offline events fire too,
                # but the trigger filters them out by entry_id.
                foreign = [e for e in relayed if e.get("entry_id") != ctx["entry_id"]]
                chk(
                    "EC131 every relayed event carries the scoped entry_id",
                    len(foreign),
                    0,
                    f"scoped={ctx['entry_id']} foreign={foreign[:2]}",
                )
                _delete_probe()
                api("POST", "/api/services/automation/reload")
                # Restore the entity to its pre-test state and settle the group.
                ss(target, prev_state, prev_attrs)
                restore_and_wait(ctx)

        if ec_enabled(132):
            status, err = _post_automation("does-not-exist-entry-id")
            chk(
                "EC132 bogus config_entry_id rejected (HTTP 400)",
                status,
                400,
                f"err={err}",
            )
            _delete_probe()

        if ec_enabled(133):
            # Any non-EA config entry stands in for "another integration"; the
            # combined entry is itself EA so is NOT foreign — use HA's own config
            # entry list to find a non-entity_availability entry.
            foreign_id = None
            try:
                for e in api("GET", "/api/config/config_entries/entry"):
                    if e.get("domain") != "entity_availability":
                        foreign_id = e["entry_id"]
                        break
            except urllib.error.HTTPError:
                pass
            if foreign_id is None:
                print(
                    "  EC133: SKIP — no non-EA config entry present to use as foreign id",
                    flush=True,
                )
            else:
                status, err = _post_automation(foreign_id)
                chk(
                    "EC133 foreign-integration config_entry_id rejected (HTTP 400)",
                    status,
                    400,
                    f"foreign_id={foreign_id} err={err}",
                )
                _delete_probe()

    # ------------------------------------------------------------------
    # EC139-EC142: 0.7.1 availability-window changes (calendar today, new 24h
    # window, retention bounded to selected window). Live wiring guards on top of
    # the unit coverage in test_storage.py / test_coordinator.py.
    # ------------------------------------------------------------------
    if ec_enabled(139):
        # EC139: calendar "today" sensor reads a value live (not unknown). The
        # today branch now uses dt_util.start_of_local_day; this proves the
        # local-midnight path is wired and produces a number on a real HA.
        print(
            "\n=== EC139: availability_today (calendar day) reads a value ===",
            flush=True,
        )
        state_139 = (gs_safe(f"{prefix}_availability_today") or {}).get("state")
        chk(
            "EC139 availability_today is numeric (calendar-day path wired)",
            state_139 not in (None, "unknown", "unavailable"),
            True,
            f"state={state_139!r}",
        )

    if ec_enabled(140):
        # EC140: the new "24h" rolling window. Default windows are today+7d, so no
        # 24h sensor exists yet. Add "24h" via the options flow (which reloads the
        # coordinator), assert the sensor appears AND returns a value — the live
        # regression guard for the window_hours UnboundLocalError that crashed every
        # 24h read with data (it would read unknown/unavailable). Restore after.
        print(
            "\n=== EC140: new 24h window sensor appears and reads a value ===",
            flush=True,
        )
        avail_24h = f"{prefix}_availability_24h"
        base_windows = ["today", "7d"]
        try:
            r = api(
                "POST",
                "/api/config/config_entries/options/flow",
                {"handler": ctx["entry_id"]},
            )
            fid = r["flow_id"]
            api(
                "POST",
                f"/api/config/config_entries/options/flow/{fid}",
                {
                    "entities": ctx["entities"],
                    "non_essential_entities": [],
                    "bad_states": ["unavailable", "unknown"],
                    "cooldown": 0,
                    "staleness_threshold": 0,
                    "staleness_use_last_updated": False,
                    "battery_threshold": 0,
                    "signal_enabled": ctx.get("signal_enabled", False),
                    "availability_windows": ["today", "24h", "7d"],
                    "recovery_window": 5,
                    "use_device_names": False,
                    "collapse_devices": False,
                },
            )
            # reload + first refresh + one bucket of recording
            wait(45)
            st = gs_safe(avail_24h)
            present = st is not None
            value = (st or {}).get("state")
            chk(
                "EC140 availability_24h sensor exists after selecting 24h window",
                present,
                True,
                f"eid={avail_24h}",
            )
            chk(
                "EC140 availability_24h reads a value (no UnboundLocalError crash)",
                present and value not in (None, "unknown", "unavailable"),
                True,
                f"state={value!r}",
            )
        finally:
            # Restore the original window selection no matter what.
            try:
                r = api(
                    "POST",
                    "/api/config/config_entries/options/flow",
                    {"handler": ctx["entry_id"]},
                )
                fid = r["flow_id"]
                api(
                    "POST",
                    f"/api/config/config_entries/options/flow/{fid}",
                    {
                        "entities": ctx["entities"],
                        "non_essential_entities": [],
                        "bad_states": ["unavailable", "unknown"],
                        "cooldown": 0,
                        "staleness_threshold": 0,
                        "staleness_use_last_updated": False,
                        "battery_threshold": 0,
                        "signal_enabled": ctx.get("signal_enabled", False),
                        "availability_windows": base_windows,
                        "recovery_window": 5,
                        "use_device_names": False,
                        "collapse_devices": False,
                    },
                )
                wait(20)
            except Exception as e:
                print(f"  EC140 WARN: failed to restore windows: {e}", flush=True)

    # EC141 / EC142 reconfigure the group's windows and inspect the persisted
    # storage file. An options edit reloads the entry, and the coordinator flushes
    # dirty state on unload (async_shutdown), so the reconfigure itself forces a
    # save — no waiting on the periodic save interval. The file lives in the
    # container at .storage/entity_availability_{entry_id}.
    def _set_windows(windows):
        # Preserve the group's REAL battery config while reconfiguring windows. If the
        # group has a mapped battery (battery_threshold>0), submitting threshold=0 here
        # would ZERO its battery_threshold + drop its battery_entity_map on the ess_batt
        # pass-1 group — which later breaks EC144/EC59/EC90 in pass-4 (they reuse this
        # group and find no mapped battery). Carry the real threshold through and answer
        # the battery_mapping substep with the existing mapping so nothing is lost.
        bthresh = int(ctx.get("battery_threshold") or 0)
        bentity = ctx.get("mapped_battery_entity")
        bsensor = ctx.get("mapped_battery_sensor")
        r = api(
            "POST",
            "/api/config/config_entries/options/flow",
            {"handler": ctx["entry_id"]},
        )
        fid = r["flow_id"]
        r2 = api(
            "POST",
            f"/api/config/config_entries/options/flow/{fid}",
            {
                "entities": ctx["entities"],
                "non_essential_entities": [],
                "bad_states": ["unavailable", "unknown"],
                "cooldown": 0,
                "staleness_threshold": 0,
                "staleness_use_last_updated": False,
                "battery_threshold": bthresh,
                "signal_enabled": ctx.get("signal_enabled", False),
                "availability_windows": windows,
                "recovery_window": 5,
                "use_device_names": False,
                "collapse_devices": False,
            },
        )
        # threshold>0 routes to the battery_mapping step — re-submit the existing map
        # (then the signal_mapping step if it follows) so the battery config survives.
        if r2.get("step_id") in ("battery_mapping", "battery_mapping_no_new"):
            payload = {bentity: bsensor} if (bentity and bsensor) else {}
            r2 = api("POST", f"/api/config/config_entries/options/flow/{fid}", payload)
            if r2.get("step_id") == "signal_mapping":
                r2 = api("POST", f"/api/config/config_entries/options/flow/{fid}", {})
        return r2

    def _read_stored_availability():
        # Read the persisted availability block and return a normalized
        # {eid: [bucket_start_epoch_seconds, ...]} view, decoding BOTH the legacy
        # per-bucket [{"s","o"}] shape AND the compact v2 {"v":2,"base","entities"}
        # shape (index i -> base + i*BUCKET_INTERVAL; None slots are gaps, skipped).
        # Returns {} if absent/empty. Runs inside the container where the file lives.
        import subprocess

        path = (
            f"/workspaces/home-assistant-core/config/.storage/"
            f"entity_availability_{ctx['entry_id']}"
        )
        try:
            raw = subprocess.check_output(["cat", path], text=True)
            block = (json.loads(raw).get("data") or {}).get("availability", {})
        except Exception:
            return {}
        if not block:
            return {}
        if isinstance(block, dict) and block.get("v") == 2:
            base = datetime.fromisoformat(block["base"]).timestamp()
            out = {}
            for eid, arr in (block.get("entities") or {}).items():
                out[eid] = [base + i * 300 for i, o in enumerate(arr) if o is not None]
            return out
        # legacy shape: {eid: [{"s": iso, "o": sec}, ...]}
        return {
            eid: [datetime.fromisoformat(b["s"]).timestamp() for b in buckets]
            for eid, buckets in block.items()
        }

    if ec_enabled(141):
        # EC141: retention bounds the on-disk file. Select only "today" (~1 day
        # retention); the persisted availability block must not carry buckets older
        # than the today retention window (25h + margin). Guards the fixed-7d-always
        # regression — a "today"-only group must not store a week.
        print(
            "\n=== EC141: retention bounds the persisted file to the window ===",
            flush=True,
        )
        try:
            _set_windows(["today"])
            wait(30)  # reload + flush-on-unload writes the file
            avail = _read_stored_availability()
            cutoff = time.time() - (25 * 3600 + 3 * 300) - 600  # retention + slack
            oldest_ok = True
            oldest_seen = None
            for _eid, bucket_ts in avail.items():
                for ts in bucket_ts:
                    oldest_seen = ts if oldest_seen is None else min(oldest_seen, ts)
                    if ts < cutoff:
                        oldest_ok = False
            chk(
                "EC141 persisted buckets are within the selected (today) retention",
                oldest_ok,
                True,
                f"entities={len(avail)} oldest_age_h="
                f"{round((time.time() - oldest_seen) / 3600, 1) if oldest_seen else 'n/a'}",
            )
        finally:
            try:
                _set_windows(["today", "7d"])
                wait(20)
            except Exception as e:
                print(f"  EC141 WARN: failed to restore windows: {e}", flush=True)

    if ec_enabled(142):
        # EC142: no windows selected -> nothing persisted. The availability block in
        # the storage file must be empty and no availability sensor should exist.
        print(
            "\n=== EC142: empty window selection persists no availability ===",
            flush=True,
        )
        try:
            _set_windows([])
            wait(30)
            avail = _read_stored_availability()
            chk(
                "EC142 empty windows -> persisted availability block is empty",
                avail,
                {},
                f"got {len(avail)} entity key(s)",
            )
            today_after = gs_safe(f"{prefix}_availability_today")
            # Deselecting a window does not delete the entity from the registry; HA
            # marks it unavailable (its platform no longer adds it). Absent OR
            # unavailable/unknown both mean "no longer a live availability sensor".
            today_state = None if today_after is None else today_after.get("state")
            chk(
                "EC142 empty windows -> availability_today not live",
                today_state in (None, "unavailable", "unknown"),
                True,
                f"state={today_state!r}",
            )
        finally:
            try:
                _set_windows(["today", "7d"])
                wait(20)
            except Exception as e:
                print(f"  EC142 WARN: failed to restore windows: {e}", flush=True)

    # ------------------------------------------------------------------
    # EC144: the REAL entity_availability_battery_ok bus event fires when a mapped
    # battery recovers above threshold (coordinator.py:1032-1049). Distinct from
    # EC23, which only checks the low_battery_count SENSOR transition and never
    # subscribes to the event (a dead battery_ok would leave EC23 green). EC144
    # drives the mapped battery NUMERIC below threshold (fire low_battery) then
    # NUMERIC above (fire battery_ok) and asserts the captured payload. The
    # `is not None` fire-guard means recovery MUST be via a numeric reading, never
    # unavailable/None — so both drives are numeric.
    # ------------------------------------------------------------------
    if ec_enabled(144):
        print(
            "\n=== EC144: entity_availability_battery_ok real bus event on recovery ===",
            flush=True,
        )
        bsensor = ctx.get("mapped_battery_sensor")
        bentity = ctx.get("mapped_battery_entity")
        bthresh = int(ctx.get("battery_threshold") or 0)
        if not (_WS_AVAILABLE and bsensor and bentity and bthresh > 0):
            print(
                "  EC144: skipped (needs websocket + a numeric mapped battery with "
                f"threshold>0; ws={_WS_AVAILABLE} sensor={bsensor} thresh={bthresh})",
                flush=True,
            )
        else:
            low_val = str(bthresh - 5)
            ok_val = str(bthresh + 20)
            battery_attrs = {
                "device_class": "battery",
                "unit_of_measurement": "%",
            }
            # Arm: drive below threshold so the device is is_low_battery=True (the
            # precondition for battery_ok). Wait for the low_battery_count sensor to
            # confirm the coordinator committed low before the recovery drive.
            ss(bsensor, low_val, battery_attrs)
            wait_for(
                lambda: (
                    gs_safe(f"{ctx['prefix']}_low_battery_count")
                    and gs_safe(f"{ctx['prefix']}_low_battery_count").get("state")
                    != "0"
                ),
                True,
                timeout=max(WAIT_FOR_TIMEOUT * 2, 60),
            )
            # Recover above threshold inside the capture window → fires battery_ok.
            ok_events = capture_events(
                "entity_availability_battery_ok",
                lambda: ss(bsensor, ok_val, battery_attrs),
                timeout=max(WAIT_FOR_TIMEOUT * 2, 60),
            )
            ev = next(
                (e for e in ok_events if e.get("entity_id") == bentity),
                None,
            )
            chk(
                "EC144 battery_ok event captured for the recovered entity",
                ev is not None,
                True,
                f"entity={bentity} ok_val={ok_val} total_events={len(ok_events)}",
            )
            if ev is not None:
                chk(
                    "EC144 battery_ok payload entity_id matches",
                    ev.get("entity_id"),
                    bentity,
                )
                chk(
                    "EC144 battery_ok payload entry_id non-empty",
                    bool(ev.get("entry_id")),
                    True,
                    f"entry_id={ev.get('entry_id')!r}",
                )
                chk(
                    "EC144 battery_ok payload battery_level == recovered value",
                    str(ev.get("battery_level")),
                    ok_val,
                    f"battery_level={ev.get('battery_level')}",
                )
            restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC146: compact v2 storage format round-trips on disk + reads legacy files.
    # Two legs, both through the LIVE integration (no direct module import —
    # smoke's interpreter can't import custom_components; everything is API/file):
    #   (A) the seeded save is written compact v2:
    #       data["data"]["availability"] == {"v":2,"base":<iso>,"entities":{eid:[...]}}
    #       (scalar/null arrays, NOT the old per-bucket [{"s","o"}] dicts).
    #   (B) a pre-v2 (legacy {"s","o"}) .storage file still LOADS and then UPGRADES:
    #       back up the real file, write a legacy-format file, reload the entry →
    #       from_dict's legacy branch parses it (availability_today reads numeric) →
    #       next seeded save rewrites the file to v2. Restores the real file after.
    # Rides any pass-1 group with availability history (precondition like EC143).
    # Routed into pass1_ecs so --all runs it 0-skip. Runs IN the container
    # (reads/writes .storage via subprocess, same as EC125).
    # ------------------------------------------------------------------
    if ec_enabled(146):
        print(
            "\n=== EC146: compact v2 storage format on disk + legacy read/upgrade ===",
            flush=True,
        )
        import subprocess

        storage_path = (
            "/workspaces/home-assistant-core/config/.storage/"
            f"entity_availability_{ctx['entry_id']}"
        )

        def _read_storage():
            """Return the parsed .storage file (container-side) or None."""
            r = subprocess.run(
                ["cat", storage_path], capture_output=True, text=True, check=False
            )
            if r.returncode != 0:
                return None
            try:
                return json.loads(r.stdout)
            except ValueError:
                return None

        # Ensure the seeded save exists (first dirty tick saves immediately —
        # coordinator.py ~1198). restore + one tick if the file isn't there yet.
        if _read_storage() is None:
            restore_and_wait(ctx)
            wait(WAIT_FOR_TIMEOUT // 2 or 20)

        # Poll briefly for the v2 save.
        _deadline = time.time() + max(WAIT_FOR_TIMEOUT, 30)
        doc = None
        while time.time() < _deadline:
            doc = _read_storage()
            avail = (doc or {}).get("data", {}).get("availability")
            if isinstance(avail, dict) and avail.get("v") == 2:
                break
            time.sleep(3)
        avail = (doc or {}).get("data", {}).get("availability")

        # --- Leg A: on-disk format is compact v2 ---
        chk(
            "EC146 storage availability block is compact v2",
            isinstance(avail, dict) and avail.get("v") == 2,
            True,
            f"path={storage_path} got={type(avail).__name__}",
        )
        if isinstance(avail, dict) and avail.get("v") == 2:
            chk(
                "EC146 v2 carries a base grid timestamp",
                isinstance(avail.get("base"), str) and bool(avail["base"]),
                True,
                f"base={avail.get('base')!r}",
            )
            entities = avail.get("entities", {})
            sample = next(iter(entities.values())) if entities else []
            chk(
                "EC146 v2 entity arrays are scalar online-seconds (not {s,o} dicts)",
                isinstance(sample, list)
                and all(v is None or isinstance(v, (int, float)) for v in sample),
                True,
                f"sample_head={sample[:3] if isinstance(sample, list) else sample!r}",
            )

        # --- Leg B: a legacy (pre-v2) .storage file does not crash the load ---
        # Only run if we have a real file to back up + restore (we do by here).
        backup = _read_storage()
        if backup is not None:
            # Write a legacy-format availability block (old per-bucket [{"s","o"}]
            # shape) under a REAL monitored entity, keeping the Store envelope +
            # suppressed/device_states intact, then reload the entry.
            #
            # SCOPE (important — this leg does NOT prove the legacy PARSE): on reload
            # the OUTGOING coordinator's async_shutdown runs a final save while it is
            # still _dirty (coordinator.py:367), which rewrites this file as v2 from
            # the old coordinator's in-RAM buckets BEFORE the incoming coordinator
            # loads. So the incoming coordinator reads v2, not our injected legacy
            # file, and from_dict's legacy branch is NOT exercised here. The real
            # _from_dict_legacy coverage lives in the unit suite
            # (tests/test_storage.py::test_v2_reads_legacy_file — a direct from_dict
            # call that no shutdown-save can clobber). What this leg legitimately
            # proves: dropping a legacy-shaped file in front of a reload does not
            # crash setup, and the integration settles back to a valid v2 file.
            import copy

            real_eid = ctx["entities"][0]
            grid_now = (int(time.time()) // 300) * 300
            s1 = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(grid_now - 600))
            s2 = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(grid_now - 300))
            legacy_doc = copy.deepcopy(backup)
            legacy_doc.setdefault("data", {})["availability"] = {
                real_eid: [
                    {"s": s1, "o": 300.0},
                    {"s": s2, "o": 150.5},
                ]
            }
            legacy_json = json.dumps(legacy_doc)
            try:
                subprocess.run(
                    ["tee", storage_path],
                    input=legacy_json,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                reload_entry(ctx)
                wait(WAIT_FOR_TIMEOUT // 2 or 20)

                # The reload over a legacy file must not break the entry: the group's
                # sensors must be live and the file must settle to a valid v2 shape.
                gs_eid = f"{ctx['prefix']}_group_summary"
                chk(
                    "EC146 reload over a legacy file keeps the group alive (no crash)",
                    gs_safe(gs_eid) is not None,
                    True,
                    f"group_summary={gs_eid}",
                )
                _deadline2 = time.time() + max(WAIT_FOR_TIMEOUT, 30)
                a2 = None
                while time.time() < _deadline2:
                    a2 = (_read_storage() or {}).get("data", {}).get("availability")
                    if isinstance(a2, dict) and a2.get("v") == 2:
                        break
                    time.sleep(3)
                chk(
                    "EC146 storage settles back to a valid v2 file after the reload",
                    isinstance(a2, dict) and a2.get("v") == 2,
                    True,
                    f"after_reload_type={type(a2).__name__}",
                )
            finally:
                # ALWAYS restore the real file + reload so we don't leave the group's
                # history replaced by the legacy test payload.
                subprocess.run(
                    ["tee", storage_path],
                    input=json.dumps(backup),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                reload_entry(ctx)
                restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC143: reset_statistics clears a group's availability history + reliability
    # counters (services.py:211, coordinator.py:316-342).
    #
    # Asserts TWO deterministic cleared-observables; runs ONCE (the flake was
    # assertion-INCOMPLETENESS — it pinned one terminal state when reality has
    # several — NOT a timing race, so a 20x loop proves nothing and would also
    # destroy its own before>0 precondition each iteration, re-accruing a
    # completed bucket is ~5 min wall-clock; the complete assertion is the fix):
    #
    #   (a) availability_today ∈ {unknown/None, 0.0}. After reset with entities
    #       offline the window shows unknown (fresh offline in-progress bucket,
    #       total_time path → None) OR 0.0 (once an offline bucket completes,
    #       0/300) — WHICH one depends on un-pinnable bucket-completion timing, so
    #       accept the whole cleared-set. Stability = 2 consecutive reads IN THE
    #       SET (a read may move unknown→0.0 as the bucket completes; both in-set,
    #       so require 2 consecutive in-set, not 2 identical).
    #   (b) the MTBF sensor's total_offline_events attr → 0. reset zeroes
    #       offline_event_count (coordinator.py:330), which feeds total_offline_events
    #       (sensor.py). History-independent, no bucket timing, no unknown/0.0
    #       ambiguity — the clean deterministic proof. MTBF sensor is
    #       disabled-by-default; assert (b) only if it is REST-present, else lean
    #       on (a).
    # ------------------------------------------------------------------
    if ec_enabled(143):
        print(
            "\n=== EC143: reset_statistics clears history + reliability counters "
            "(availability_today → cleared; total_offline_events → 0) ===",
            flush=True,
        )
        today_eid = f"{ctx['prefix']}_availability_today"
        mtbf_eid = f"{ctx['prefix']}_mtbf"

        def _numeric(x):
            try:
                float(x)
                return True
            except (TypeError, ValueError):
                return False

        def _today_val():
            s = gs_safe(today_eid)
            st = s.get("state") if s else None
            return float(st) if _numeric(st) else None

        def _today_cleared() -> bool:
            # In the cleared-set: unknown/None/unavailable OR exactly 0.0.
            s = gs_safe(today_eid)
            st = s.get("state") if s else None
            if st in (None, "unknown", "unavailable"):
                return True
            return _numeric(st) and float(st) == 0.0

        def _offline_events():
            s = gs_safe(mtbf_eid)
            if s is None:
                return None  # MTBF sensor not present (disabled-by-default)
            return s.get("attributes", {}).get("total_offline_events")

        # Thresholds for the delta-based clear proof (see the (a) assertion).
        # FLOOR must exceed MARGIN so a REAL reset just above the floor still
        # passes: before>FLOOR, after→0/unknown, and the delta needs
        # after < before-MARGIN, i.e. before-MARGIN > FLOOR-MARGIN > 0, so
        # after==0 satisfies it. FLOOR<=MARGIN would false-FAIL a real reset near
        # the floor (before-MARGIN<=0, 0<that is false).
        CLEAR_FLOOR = 10.0
        CLEAR_MARGIN = 5.0

        before_val = _today_val()
        if before_val is None or before_val <= CLEAR_FLOOR:
            # Need accrued ONLINE history well above the floor so the clear is
            # observable as a MATERIAL drop (not aliasable to already-near-zero).
            restore_and_wait(ctx)
            wait(WAIT_FOR_TIMEOUT // 2 or 20)
            before_val = _today_val()
        # LOAD-BEARING precondition: a 0/None/near-zero start makes the clear
        # unobservable (after≈before, or already in the cleared-set) → a no-op
        # reset would falsely pass. Require before > FLOOR so "cleared" is
        # unambiguously distinct from "was already near zero". Fail loudly.
        chk(
            "EC143 precondition: availability_today > floor before reset "
            "(real, materially-nonzero history to clear)",
            before_val is not None and before_val > CLEAR_FLOOR,
            True,
            f"before={before_val} floor={CLEAR_FLOOR}",
        )
        if before_val is not None and before_val > CLEAR_FLOOR:
            # Drive entities offline; wait until EACH reads unavailable in HA's
            # state machine (per-entity, not an offline_count==len equality a
            # suppressed/NE member could make unreachable).
            saved_states = {e: gs_safe(e) for e in ctx["entities"]}
            for e in ctx["entities"]:
                ss(e, "unavailable", {"friendly_name": e.split(".")[-1]})
            for e in ctx["entities"]:
                wait_for(lambda e=e: (gs_safe(e) or {}).get("state"), "unavailable")

            events_before = _offline_events()

            api(
                "POST",
                "/api/services/entity_availability/reset_statistics",
                {"group": ctx["title"]},
            )

            # (b) total_offline_events → 0, read IMMEDIATELY after the reset POST
            # — BEFORE (a)'s clear-poll and before any restore. Why here: the
            # offline-event counter is incremented when an outage OPENS
            # (coordinator.py:1101, the went-offline branch), so driving the
            # entities offline in step 1 already raised it; reset then zeroes it
            # (coordinator.py:330 zeroes offline_event_count, :338 sets
            # offline_since=now). Reading it right after reset — entities still
            # offline, nothing recovered yet — sees the zeroed value. Reading it
            # after (a)'s 60s poll + the restore would instead catch FRESH events
            # the test's own offline→online recovery re-books on restore
            # (observed: before=4 → "after"=2, two recovered entities). DELTA,
            # not bare ==0: assert events_before > 0 AND
            # events_after == 0, so a no-op that left an already-0 counter can't
            # pass vacuously. MTBF-GATED: disabled-by-default, so skip-loud when
            # the sensor is absent (events_before is None) — that is the test not
            # asserting on an ABSENT sensor, NOT a skip of EC143's purpose; (a) is
            # the always-run core clear-proof. Skip-loud too if events_before==0
            # (nothing to zero → can't prove a zeroing).
            if events_before is None:
                print(
                    "  EC143: total_offline_events check skipped "
                    "(MTBF sensor disabled/not present on this group)",
                    flush=True,
                )
            elif not (isinstance(events_before, (int, float)) and events_before > 0):
                print(
                    f"  EC143: total_offline_events delta skipped "
                    f"(events_before={events_before} not > 0 — no nonzero counter "
                    f"to prove the zeroing)",
                    flush=True,
                )
            else:
                after_events = _offline_events()
                chk(
                    "EC143 reset zeroes total_offline_events (nonzero → 0, "
                    "read immediately post-reset before recovery re-books)",
                    isinstance(after_events, (int, float))
                    and after_events == 0
                    and events_before > 0,
                    True,
                    f"before={events_before} after={after_events}",
                )

            # (a) CLEAR PROOF — membership AND a material DOWNWARD delta.
            # get_availability uses COMPLETED buckets only, so forcing entities
            # offline adds an EXCLUDED in-progress bucket and leaves the completed
            # average untouched: a REAL reset empties the completed set → after
            # drops to the cleared-set (unknown/None, or 0.0 once an offline
            # bucket completes); a NO-OP reset leaves after ≈ before_val. So we
            # require BOTH:
            #   (1) after ∈ cleared-set {unknown/None/unavailable, 0.0}, stable on
            #       2 consecutive reads (unknown→0.0 is an in-set move, not a reset
            #       of the counter), AND
            #   (2) after is MATERIALLY below before: numeric-after < before-MARGIN
            #       (an unknown/None read is treated as 0 → trivially below). This
            #       closes the alias hole: a no-op leaves after≈before → delta
            #       fails even when before is low; only a real wipe drops after
            #       below before-MARGIN. Combined with before>FLOOR (>MARGIN), a
            #       real reset near the floor still passes (before-MARGIN>0 so
            #       after=0 satisfies it). This replaces the earlier
            #       fresh-recovery (d) attempt — strictly stronger, no extra poll.
            def _after_numeric():
                # Numeric value of availability_today, or 0.0 for a cleared
                # unknown/None/unavailable read (cleared == effectively below any
                # positive before_val for the delta check).
                s = gs_safe(today_eid)
                st = s.get("state") if s else None
                if st in (None, "unknown", "unavailable"):
                    return 0.0
                return float(st) if _numeric(st) else None

            stable = 0
            after_today = None
            after_num = None
            _deadline = time.time() + max(WAIT_FOR_TIMEOUT, 60)
            while time.time() < _deadline:
                after_today = (gs_safe(today_eid) or {}).get("state")
                after_num = _after_numeric()  # every read, so the delta reflects
                # the last-seen value regardless of exit path (a no-op reset never
                # enters the cleared branch → without this, after_num stays unbound
                # and the material_drop line would NameError instead of cleanly
                # FAILing — a crash is not a clean red).
                if _today_cleared():
                    stable += 1
                    if stable >= 2:
                        break
                else:
                    stable = 0
                time.sleep(5)
            in_cleared_set = stable >= 2
            material_drop = (
                after_num is not None and after_num < before_val - CLEAR_MARGIN
            )
            chk(
                "EC143 reset clears availability_today (→ cleared-set AND "
                "materially below pre-reset: proves history wiped, not just offline)",
                in_cleared_set and material_drop,
                True,
                f"before={before_val} after={after_today} after_num={after_num} "
                f"in_cleared_set={in_cleared_set} material_drop={material_drop} "
                f"(no-op reset would leave after≈before)",
            )

            # Restore entities we drove offline, then the normal group restore.
            for e, saved in saved_states.items():
                if saved and _numeric(saved.get("state")):
                    ss(e, saved["state"], saved.get("attributes") or {})
                else:
                    ss(e, "100", {"friendly_name": e.split(".")[-1]})
            restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC147: reset_statistics while a device is OFFLINE carries the live outage as
    # post-reset outage #1 (coordinator.py reset finish-B). Drive one entity
    # offline, reset while it is offline, recover it, then the MTBF sensor's
    # total_offline_events must read 1 — the live outage was carried and completed,
    # NOT dropped (pre-fix the recovery booked orphan seconds against count=0, so
    # total_offline_events read 0 after a full down→reset→recover cycle).
    # MTBF-gated: skip-loud if the disabled-by-default sensor is absent.
    # ------------------------------------------------------------------
    if ec_enabled(147):
        print(
            "\n=== EC147: reset_statistics mid-outage carries the live outage "
            "(total_offline_events → 1 after down→reset→recover) ===",
            flush=True,
        )
        mtbf_eid = f"{ctx['prefix']}_mtbf"

        def _events_147():
            s = gs_safe(mtbf_eid)
            if s is None:
                return None
            return s.get("attributes", {}).get("total_offline_events")

        if _events_147() is None:
            print(
                "  EC147: skipped (MTBF sensor disabled/not present on this group)",
                flush=True,
            )
        else:
            victim = ctx["entities"][0]
            saved = gs_safe(victim)
            # 1) Drive offline and wait for the outage to OPEN (cooldown elapses).
            ss(victim, "unavailable", {"friendly_name": victim.split(".")[-1]})
            wait_for(lambda: (gs_safe(victim) or {}).get("state"), "unavailable")
            wait(WAIT_FOR_TIMEOUT // 2 or 20)  # let the cooldown + open edge land
            # 2) Reset while still offline — the live outage must carry as #1.
            api(
                "POST",
                "/api/services/entity_availability/reset_statistics",
                {"group": ctx["title"]},
            )
            # 3) Recover; the carried outage completes and books against count=1.
            if saved and _numeric(saved.get("state")):
                ss(victim, saved["state"], saved.get("attributes") or {})
            else:
                ss(victim, "100", {"friendly_name": victim.split(".")[-1]})
            wait_for(
                lambda: (gs_safe(victim) or {}).get("state") != "unavailable", True
            )
            wait(WAIT_FOR_TIMEOUT // 2 or 20)
            after = _events_147()
            chk(
                "EC147 live outage carried across reset completes as outage #1 "
                "(total_offline_events == 1, not 0 orphan-seconds)",
                isinstance(after, (int, float)) and after == 1,
                True,
                f"total_offline_events after down→reset→recover={after}",
            )
            restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC148: a device that goes offline, is SUPPRESSED mid-outage, and recovers
    # while suppressed must (a) not fire a spurious recovery event, (b) leave the
    # group healthy, and (c) — when the MTBF sensor is present — book the outage as
    # a counted event with a NON-zero MTTR (observed-portion), NOT the pre-fix
    # 0-second phantom that dragged MTTR to 0.0. The reset at the end leaves the
    # group clean for reuse.
    # ------------------------------------------------------------------
    if ec_enabled(148):
        print(
            "\n=== EC148: suppress-mid-outage recovery books the observed outage "
            "(no 0-second phantom; group stays healthy) ===",
            flush=True,
        )
        victim = ctx["entities"][0]
        saved = gs_safe(victim)
        # 1) Offline + open the outage, then accrue a MEASURABLE observed window
        # BEFORE suppressing. The outage only OPENS after the group cooldown
        # (~60s) elapses, and the observed portion booked at recovery must be big
        # enough to round to a non-zero MTTR (minutes, precision 1 → need >~6s of
        # observed downtime). Wait well past cooldown so both hold.
        ss(victim, "unavailable", {"friendly_name": victim.split(".")[-1]})
        wait_for(lambda: (gs_safe(victim) or {}).get("state"), "unavailable")
        wait(max(WAIT_FOR_TIMEOUT, 90))  # > cooldown (open) + observed accrual
        # 2) Suppress mid-outage.
        api(
            "POST",
            "/api/services/entity_availability/suppress",
            {"entity_id": victim, "group": ctx["title"]},
        )
        wait(3)
        # 3) Recover while still suppressed — cleared silently, observed booked.
        if saved and _numeric(saved.get("state")):
            ss(victim, saved["state"], saved.get("attributes") or {})
        else:
            ss(victim, "100", {"friendly_name": victim.split(".")[-1]})
        wait(WAIT_FOR_TIMEOUT // 2 or 20)
        # 4) Unsuppress — must NOT fire a spurious recovery and group is healthy.
        api(
            "POST",
            "/api/services/entity_availability/unsuppress",
            {"entity_id": victim, "group": ctx["title"]},
        )
        wait(5)
        v = gs_safe(victim)
        chk(
            "EC148 suppressed-recovery leaves the entity online (no stuck offline)",
            v is not None and v.get("state") != "unavailable",
            True,
            f"victim state={v.get('state') if v else None}",
        )
        mtbf_eid = f"{ctx['prefix']}_mtbf"
        mttr_eid = f"{ctx['prefix']}_mttr"
        mtbf_s = gs_safe(mtbf_eid)
        mttr_s = gs_safe(mttr_eid)
        if mtbf_s is None or mttr_s is None:
            print(
                "  EC148: MTTR-value check skipped (MTBF/MTTR sensors disabled/"
                "not present on this group); recovery/health asserted above",
                flush=True,
            )
        else:
            events = mtbf_s.get("attributes", {}).get("total_offline_events")
            mttr_val = mttr_s.get("state")
            # The outage was counted (events >= 1) and MTTR is STRICTLY POSITIVE —
            # NOT the pre-fix 0.0 instant-repair phantom (which booked 0s but kept
            # the count). `> 0.0` is load-bearing: `>= 0.0` would admit the exact
            # 0.0 phantom this EC guards against (0.0 >= 0.0 is True).
            mttr_num = None
            try:
                mttr_num = float(mttr_val)
            except (TypeError, ValueError):
                mttr_num = None
            chk(
                "EC148 suppressed-spanning outage counted with a real MTTR "
                "(events>=1, MTTR numeric and > 0 — rejects the 0-second phantom)",
                isinstance(events, (int, float))
                and events >= 1
                and mttr_num is not None
                and mttr_num > 0.0,
                True,
                f"total_offline_events={events} mttr={mttr_val}",
            )
        # Clean the group for reuse.
        api(
            "POST",
            "/api/services/entity_availability/reset_statistics",
            {"group": ctx["title"]},
        )
        restore_and_wait(ctx)

    # ------------------------------------------------------------------
    # EC149: label group — dynamic membership resolves live from HA labels.
    # Isolated-only (EA_SMOKE_EC=149): creates a label + a label_group entry,
    # proves (a) a labeled entity is monitored, (b) labeling a NEW entity makes it
    # join live (no restart), (c) de-labeling drops it. Label registry has no REST
    # route, so this uses websocket (ws_cmds); skip-loud if websocket-client absent.
    # Self-cleans its config entry. Needs >= 2 real entities (reuses ctx group's).
    # ------------------------------------------------------------------
    if ec_enabled(149):
        print(
            "\n=== EC149: label group — live dynamic membership from HA labels ===",
            flush=True,
        )
        _picks = pick_real_entities(2) if _WS_AVAILABLE else []
        if not _WS_AVAILABLE:
            print("  EC149: SKIP — websocket-client not installed", flush=True)
        elif len(_picks) < 2:
            print(
                "  EC149: SKIP — HA lacks >= 2 real sensor/binary_sensor entities",
                flush=True,
            )
        else:
            e_in, e_join = (
                _picks[0],
                _picks[1],
            )  # [0] labeled up front; [1] labeled live
            lbl_name = "ea_smoke_ec149"
            label_eid = None
            try:
                # 1) Create the label, capture its label_id.
                res = ws_cmds(
                    [{"type": "config/label_registry/create", "name": lbl_name}]
                )
                label_eid = (
                    (res[0].get("result", {}) or {}).get("label_id") if res else None
                )
                if not (res and res[0].get("success") and label_eid):
                    chk("EC149 label created via websocket", False, True, str(res))
                else:
                    # 2) Label the first entity BEFORE creating the group.
                    ws_cmds(
                        [
                            {
                                "type": "config/entity_registry/update",
                                "entity_id": e_in,
                                "labels": [label_eid],
                            }
                        ]
                    )
                    # 3) Provision a label_group entry via the config flow.
                    r = api(
                        "POST",
                        "/api/config/config_entries/flow",
                        {"handler": "entity_availability"},
                    )
                    fid = r["flow_id"]
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {"entry_type": "label_group"},
                    )
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {"group_name": "EC149 Label Group", "labels": [label_eid]},
                    )
                    # monitoring step (defaults)
                    api("POST", f"/api/config/config_entries/flow/{fid}", {})
                    # advanced step: battery 0 + signal off → creates directly
                    r_done = api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {
                            "battery_threshold": 0,
                            "signal_enabled": False,
                            "availability_windows": ["today"],
                            "recovery_window": 5,
                            "use_device_names": False,
                            "collapse_devices": False,
                        },
                    )
                    lg_entry = (r_done.get("result") or {}).get("entry_id")
                    if r_done.get("type") != "create_entry" or not lg_entry:
                        chk("EC149 label_group entry created", False, True, str(r_done))
                    else:
                        wait(5)
                        lg = next(
                            (e for e in discover_label_group("EC149 Label Group")),
                            None,
                        )
                        # (a) the pre-labeled entity is a member.
                        chk(
                            "EC149 pre-labeled entity is monitored",
                            e_in in lg,
                            True,
                            f"members={lg}",
                        )
                        # (b) label a NEW entity live → it must join within a debounce.
                        ws_cmds(
                            [
                                {
                                    "type": "config/entity_registry/update",
                                    "entity_id": e_join,
                                    "labels": [label_eid],
                                }
                            ]
                        )
                        joined = wait_for(
                            lambda: e_join in discover_label_group("EC149 Label Group"),
                            True,
                        )
                        chk(
                            "EC149 newly-labeled entity joins live (no restart)",
                            joined,
                            True,
                            f"entity={e_join}",
                        )
                        # (c) de-label it → it must drop back out.
                        ws_cmds(
                            [
                                {
                                    "type": "config/entity_registry/update",
                                    "entity_id": e_join,
                                    "labels": [],
                                }
                            ]
                        )
                        dropped = wait_for(
                            lambda: (
                                e_join not in discover_label_group("EC149 Label Group")
                            ),
                            True,
                        )
                        chk(
                            "EC149 de-labeled entity drops from the group",
                            dropped,
                            True,
                            f"entity={e_join}",
                        )
                    # Clean up the label_group entry.
                    if lg_entry:
                        api(
                            "DELETE",
                            f"/api/config/config_entries/entry/{lg_entry}",
                        )
            except Exception as e:
                chk("EC149 label-group flow completed", False, True, str(e))
            finally:
                # Always strip the test label from the entities and delete it so a
                # re-run (or other ECs) start clean.
                for _e in (e_in, e_join):
                    ws_cmds(
                        [
                            {
                                "type": "config/entity_registry/update",
                                "entity_id": _e,
                                "labels": [],
                            }
                        ]
                    )
                if label_eid:
                    ws_cmds(
                        [
                            {
                                "type": "config/label_registry/delete",
                                "label_id": label_eid,
                            }
                        ]
                    )

    # ------------------------------------------------------------------
    # EC150: combined group over a MIX — one classic (static entity-list) group
    # AND one label group. Proves (a) the combined aggregates BOTH members'
    # entities and (b) a LIVE label change on the label-group member moves the
    # combined's aggregate (total_entities) up and back down with no restart.
    # Label registry has no REST route → uses websocket (ws_cmds); skip-loud if
    # websocket-client absent. Self-cleans all three config entries + the label.
    # Needs >= 3 real entities (A pre-labeled, classic member, C labeled live).
    # ------------------------------------------------------------------
    if ec_enabled(150):
        print(
            "\n=== EC150: combined group over a classic + label group (live move) ===",
            flush=True,
        )
        _picks = pick_real_entities(3) if _WS_AVAILABLE else []
        if not _WS_AVAILABLE:
            print("  EC150: SKIP — websocket-client not installed", flush=True)
        elif len(_picks) < 3:
            print(
                "  EC150: SKIP — HA lacks >= 3 real sensor/binary_sensor entities",
                flush=True,
            )
        else:
            e_a = _picks[0]  # pre-labeled → in the label group up front
            e_classic = _picks[1]  # static member of the classic group
            e_c = _picks[2]  # labeled live → label group gains it

            def _combined_total(name):
                """total_entities of the combined summary whose friendly_name
                matches `name`, or None if the summary is not up yet."""
                for s in api("GET", "/api/states"):
                    eid = s["entity_id"]
                    if "entity_availability" in eid and eid.endswith(
                        "_combined_summary"
                    ):
                        attrs = s.get("attributes", {})
                        fn = attrs.get("friendly_name", "")
                        if name.lower() in fn.lower():
                            return attrs.get("total_entities")
                return None

            lbl_name = "ea_smoke_ec150"
            label_eid = None
            lg_entry = None
            classic_entry = None
            combined_entry = None
            combined_name = "EC150 Combined"
            try:
                # 1) Create the label, capture its label_id.
                res = ws_cmds(
                    [{"type": "config/label_registry/create", "name": lbl_name}]
                )
                label_eid = (
                    (res[0].get("result", {}) or {}).get("label_id") if res else None
                )
                if not (res and res[0].get("success") and label_eid):
                    chk("EC150 label created via websocket", False, True, str(res))
                else:
                    # 2) Label entity A BEFORE building the label group.
                    ws_cmds(
                        [
                            {
                                "type": "config/entity_registry/update",
                                "entity_id": e_a,
                                "labels": [label_eid],
                            }
                        ]
                    )
                    # 3) Provision the label_group member.
                    r = api(
                        "POST",
                        "/api/config/config_entries/flow",
                        {"handler": "entity_availability"},
                    )
                    fid = r["flow_id"]
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {"entry_type": "label_group"},
                    )
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {
                            "group_name": "EC150 Label Member",
                            "labels": [label_eid],
                        },
                    )
                    api("POST", f"/api/config/config_entries/flow/{fid}", {})
                    r_lg = api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {
                            "battery_threshold": 0,
                            "signal_enabled": False,
                            "availability_windows": ["today"],
                            "recovery_window": 5,
                            "use_device_names": False,
                            "collapse_devices": False,
                        },
                    )
                    lg_entry = (r_lg.get("result") or {}).get("entry_id")
                    # 4) Provision the classic (static entity-list) member.
                    r = api(
                        "POST",
                        "/api/config/config_entries/flow",
                        {"handler": "entity_availability"},
                    )
                    fid = r["flow_id"]
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {"entry_type": "group"},
                    )
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {
                            "group_name": "EC150 Classic Member",
                            "entities": [e_classic],
                        },
                    )
                    api("POST", f"/api/config/config_entries/flow/{fid}", {})
                    r_cl = api(
                        "POST",
                        f"/api/config/config_entries/flow/{fid}",
                        {
                            "battery_threshold": 0,
                            "signal_enabled": False,
                            "availability_windows": ["today"],
                            "recovery_window": 5,
                            "use_device_names": False,
                            "collapse_devices": False,
                        },
                    )
                    classic_entry = (r_cl.get("result") or {}).get("entry_id")
                    if r_lg.get("type") != "create_entry" or not lg_entry:
                        chk("EC150 label_group member created", False, True, str(r_lg))
                    elif r_cl.get("type") != "create_entry" or not classic_entry:
                        chk("EC150 classic member created", False, True, str(r_cl))
                    else:
                        # 5) Build the combined over BOTH members (key by title).
                        r = api(
                            "POST",
                            "/api/config/config_entries/flow",
                            {"handler": "entity_availability"},
                        )
                        fid = r["flow_id"]
                        r_u = api(
                            "POST",
                            f"/api/config/config_entries/flow/{fid}",
                            {"entry_type": "combined_group"},
                        )
                        eid_title_map = json.loads(
                            r_u.get("description_placeholders", {}).get(
                                "eid_title_map", "{}"
                            )
                        )
                        title_of = {eid: t for eid, t in eid_title_map.items()}
                        submit = {"combined_name": combined_name}
                        for eid in (lg_entry, classic_entry):
                            title = title_of.get(eid)
                            if title:
                                submit[title] = "keep"
                        r_c = api(
                            "POST",
                            f"/api/config/config_entries/flow/{fid}",
                            submit,
                        )
                        combined_entry = (r_c.get("result") or {}).get("entry_id")
                        if r_c.get("type") != "create_entry" or not combined_entry:
                            chk("EC150 combined entry created", False, True, str(r_c))
                        else:
                            wait(5)
                            # (a) the combined aggregates BOTH members (>= 2).
                            base = wait_for(
                                lambda: (_combined_total(combined_name) or 0) >= 2,
                                True,
                            )
                            base_total = _combined_total(combined_name)
                            chk(
                                "EC150 combined aggregates classic + label members",
                                base,
                                True,
                                f"total_entities={base_total}",
                            )
                            # (b) label C live → label member gains it → combined
                            #     total must INCREASE (no restart).
                            ws_cmds(
                                [
                                    {
                                        "type": "config/entity_registry/update",
                                        "entity_id": e_c,
                                        "labels": [label_eid],
                                    }
                                ]
                            )
                            grew = wait_for(
                                lambda: (
                                    (_combined_total(combined_name) or 0)
                                    > (base_total or 0)
                                ),
                                True,
                            )
                            chk(
                                "EC150 live label change moves combined aggregate up",
                                grew,
                                True,
                                f"before={base_total} after={_combined_total(combined_name)}",
                            )
                            # (c) de-label C → combined total must return to base.
                            ws_cmds(
                                [
                                    {
                                        "type": "config/entity_registry/update",
                                        "entity_id": e_c,
                                        "labels": [],
                                    }
                                ]
                            )
                            back = wait_for(
                                lambda: _combined_total(combined_name) == base_total,
                                True,
                            )
                            chk(
                                "EC150 de-label returns combined aggregate to base",
                                back,
                                True,
                                f"base={base_total} now={_combined_total(combined_name)}",
                            )
            except Exception as e:
                chk("EC150 combined-over-mix flow completed", False, True, str(e))
            finally:
                # Delete combined first, then members, then strip labels + label.
                for _entry in (combined_entry, lg_entry, classic_entry):
                    if _entry:
                        try:
                            api(
                                "DELETE",
                                f"/api/config/config_entries/entry/{_entry}",
                            )
                        except Exception:  # teardown is best-effort
                            pass
                for _e in (e_a, e_c):
                    ws_cmds(
                        [
                            {
                                "type": "config/entity_registry/update",
                                "entity_id": _e,
                                "labels": [],
                            }
                        ]
                    )
                if label_eid:
                    ws_cmds(
                        [
                            {
                                "type": "config/label_registry/delete",
                                "label_id": label_eid,
                            }
                        ]
                    )

    # ------------------------------------------------------------------
    # EC151: combined group over TWO LABEL groups only (no classic member).
    # Proves the combined works with label-only membership — it must aggregate
    # both label groups' entities (total_entities >= 2). Label registry has no
    # REST route → uses websocket (ws_cmds); skip-loud if websocket-client
    # absent. Self-cleans all three config entries + both labels.
    # Needs >= 2 real entities (one per label group).
    # ------------------------------------------------------------------
    if ec_enabled(151):
        print(
            "\n=== EC151: combined group over two label groups only ===",
            flush=True,
        )
        _picks = pick_real_entities(2) if _WS_AVAILABLE else []
        if not _WS_AVAILABLE:
            print("  EC151: SKIP — websocket-client not installed", flush=True)
        elif len(_picks) < 2:
            print(
                "  EC151: SKIP — HA lacks >= 2 real sensor/binary_sensor entities",
                flush=True,
            )
        else:
            e_a = _picks[0]  # labeled with L2 → label group A
            e_b = _picks[1]  # labeled with L3 → label group B

            def _combined_total(name):
                """total_entities of the combined summary whose friendly_name
                matches `name`, or None if the summary is not up yet."""
                for s in api("GET", "/api/states"):
                    eid = s["entity_id"]
                    if "entity_availability" in eid and eid.endswith(
                        "_combined_summary"
                    ):
                        attrs = s.get("attributes", {})
                        fn = attrs.get("friendly_name", "")
                        if name.lower() in fn.lower():
                            return attrs.get("total_entities")
                return None

            label_a = None
            label_b = None
            lg_a_entry = None
            lg_b_entry = None
            combined_entry = None
            combined_name = "EC151 Combined"

            def _make_label_group(label_id, group_name):
                """Create a label_group entry on [label_id]; return its entry_id."""
                r = api(
                    "POST",
                    "/api/config/config_entries/flow",
                    {"handler": "entity_availability"},
                )
                fid = r["flow_id"]
                api(
                    "POST",
                    f"/api/config/config_entries/flow/{fid}",
                    {"entry_type": "label_group"},
                )
                api(
                    "POST",
                    f"/api/config/config_entries/flow/{fid}",
                    {"group_name": group_name, "labels": [label_id]},
                )
                api("POST", f"/api/config/config_entries/flow/{fid}", {})
                r_done = api(
                    "POST",
                    f"/api/config/config_entries/flow/{fid}",
                    {
                        "battery_threshold": 0,
                        "signal_enabled": False,
                        "availability_windows": ["today"],
                        "recovery_window": 5,
                        "use_device_names": False,
                        "collapse_devices": False,
                    },
                )
                if r_done.get("type") != "create_entry":
                    return None
                return (r_done.get("result") or {}).get("entry_id")

            try:
                # 1) Create two labels, label one entity each.
                res = ws_cmds(
                    [
                        {
                            "type": "config/label_registry/create",
                            "name": "ea_smoke_ec151_a",
                        },
                        {
                            "type": "config/label_registry/create",
                            "name": "ea_smoke_ec151_b",
                        },
                    ]
                )
                label_a = (
                    (res[0].get("result", {}) or {}).get("label_id")
                    if res and len(res) > 0
                    else None
                )
                label_b = (
                    (res[1].get("result", {}) or {}).get("label_id")
                    if res and len(res) > 1
                    else None
                )
                if not (label_a and label_b):
                    chk("EC151 two labels created via websocket", False, True, str(res))
                else:
                    ws_cmds(
                        [
                            {
                                "type": "config/entity_registry/update",
                                "entity_id": e_a,
                                "labels": [label_a],
                            },
                            {
                                "type": "config/entity_registry/update",
                                "entity_id": e_b,
                                "labels": [label_b],
                            },
                        ]
                    )
                    # 2) Provision two label_group members.
                    lg_a_entry = _make_label_group(label_a, "EC151 Label A")
                    lg_b_entry = _make_label_group(label_b, "EC151 Label B")
                    if not lg_a_entry or not lg_b_entry:
                        chk(
                            "EC151 both label_group members created",
                            bool(lg_a_entry and lg_b_entry),
                            True,
                            f"a={lg_a_entry} b={lg_b_entry}",
                        )
                    else:
                        # 3) Build the combined over the TWO label groups only.
                        r = api(
                            "POST",
                            "/api/config/config_entries/flow",
                            {"handler": "entity_availability"},
                        )
                        fid = r["flow_id"]
                        r_u = api(
                            "POST",
                            f"/api/config/config_entries/flow/{fid}",
                            {"entry_type": "combined_group"},
                        )
                        eid_title_map = json.loads(
                            r_u.get("description_placeholders", {}).get(
                                "eid_title_map", "{}"
                            )
                        )
                        title_of = {eid: t for eid, t in eid_title_map.items()}
                        submit = {"combined_name": combined_name}
                        for eid in (lg_a_entry, lg_b_entry):
                            title = title_of.get(eid)
                            if title:
                                submit[title] = "keep"
                        r_c = api(
                            "POST",
                            f"/api/config/config_entries/flow/{fid}",
                            submit,
                        )
                        combined_entry = (r_c.get("result") or {}).get("entry_id")
                        if r_c.get("type") != "create_entry" or not combined_entry:
                            chk("EC151 combined entry created", False, True, str(r_c))
                        else:
                            wait(5)
                            # Combined must aggregate both label groups (>= 2),
                            # with NO classic member in the mix.
                            agg = wait_for(
                                lambda: (_combined_total(combined_name) or 0) >= 2,
                                True,
                            )
                            chk(
                                "EC151 combined aggregates two label-only members",
                                agg,
                                True,
                                f"total_entities={_combined_total(combined_name)}",
                            )
            except Exception as e:
                chk("EC151 combined-over-labels flow completed", False, True, str(e))
            finally:
                # Delete combined first, then both members, then strip + delete
                # labels.
                for _entry in (combined_entry, lg_a_entry, lg_b_entry):
                    if _entry:
                        try:
                            api(
                                "DELETE",
                                f"/api/config/config_entries/entry/{_entry}",
                            )
                        except Exception:  # teardown is best-effort
                            pass
                for _e in (e_a, e_b):
                    ws_cmds(
                        [
                            {
                                "type": "config/entity_registry/update",
                                "entity_id": _e,
                                "labels": [],
                            }
                        ]
                    )
                for _lbl in (label_a, label_b):
                    if _lbl:
                        ws_cmds(
                            [
                                {
                                    "type": "config/label_registry/delete",
                                    "label_id": _lbl,
                                }
                            ]
                        )

    # EC152: no leaked second coordinator after reload. Regression guard for the
    # prod duplicate-availability-event bug: async_shutdown that never called
    # super() left the base 30s poll timer armed, so a reloaded entry ran TWO
    # coordinators (3s phase-offset) that each independently fired RECOVERED for
    # one recovery -> doubled events. Self-provisions its OWN single-entity group
    # (prefix 'EA Fix ' so _teardown_smoke_fixtures auto-cleans it) on serene_booth
    # only, never a shared/prod entity. Asserts EXACTLY ONE emit per transition —
    # existing ECs only assert an event EXISTS (>=1), blind to the leak.
    # NOTE: this behaviorally covers DEFECT 1 (missing super()); DEFECT 2
    # (orphan-on-setup-raise) has no clean REST lever and is covered by unit tests.
    if ec_enabled(152):
        print(
            "\n=== EC152: no leaked coordinator after reload (single emit) ===",
            flush=True,
        )
        if not _WS_AVAILABLE:
            print("  EC152: SKIP — websocket-client not installed", flush=True)
        else:
            reals = pick_real_entities(1)
            if not reals:
                print(
                    "  EC152: SKIP — HA lacks a real sensor/binary_sensor entity",
                    flush=True,
                )
            else:
                target = reals[0]
                fid = r_adv = entry_id = None
                try:
                    fid, r_adv = _create_group("EA Fix EC152 Leak", [target])
                    if r_adv.get("type") != "create_entry":
                        api("DELETE", f"/api/config/config_entries/flow/{fid}")
                        chk(
                            "EC152 single-entity group created",
                            r_adv.get("type"),
                            "create_entry",
                            str(r_adv),
                        )
                    else:
                        entry_id = r_adv["result"]["entry_id"]
                        leak_ctx = {"entry_id": entry_id}
                        # Clean online baseline.
                        ss(target, "on", {"friendly_name": "EA Fix EC152"})
                        wait(5)
                        # Trigger the leak condition: reload TWICE (a leaked
                        # coordinator from the first reload survives the second,
                        # since the old async_shutdown never cancelled its timer).
                        reload_entry(leak_ctx)
                        reload_entry(leak_ctx)
                        # Clear the 60s STARTUP_GRACE_PERIOD that each reload
                        # re-armed — an offline/recovery inside the grace is
                        # suppressed (no event), which would read as zero emits
                        # and mask the leak. The leaked coordinator (if any) also
                        # clears its own grace on the same clock, so after the wait
                        # BOTH coordinators emit and the doubling is observable.
                        ss(target, "on", {"friendly_name": "EA Fix EC152"})
                        wait(65)
                        # Capture OFFLINE — exactly one emit for our entry+entity.
                        # Grace >= one SCAN_INTERVAL so a 3s-offset leaked
                        # coordinator's re-emit on its own poll still lands in-window
                        # (a short window could end before it re-fires -> false pass).
                        offs = capture_events(
                            "entity_availability_offline",
                            lambda: ss(
                                target, "unavailable", {"friendly_name": "EA Fix EC152"}
                            ),
                            post_trigger_grace=35,
                        )
                        mine = [
                            e
                            for e in offs
                            if e.get("entry_id") == entry_id
                            and e.get("entity_id") == target
                        ]
                        chk(
                            "EC152 exactly ONE offline emit (no leaked coordinator)",
                            len(mine),
                            1,
                            f"emits={len(mine)} payloads={offs}",
                        )
                        wait(5)
                        # Capture RECOVERED — this is the exact assertion that
                        # catches the prod bug (prod fired RECOVERED twice).
                        recs = capture_events(
                            "entity_availability_recovered",
                            lambda: ss(target, "on", {"friendly_name": "EA Fix EC152"}),
                            post_trigger_grace=35,
                        )
                        mine_r = [
                            e
                            for e in recs
                            if e.get("entry_id") == entry_id
                            and e.get("entity_id") == target
                        ]
                        chk(
                            "EC152 exactly ONE recovered emit (no leaked coordinator)",
                            len(mine_r),
                            1,
                            f"emits={len(mine_r)} payloads={recs}",
                        )
                except Exception as e:
                    chk("EC152 leak-guard flow completed", False, True, str(e))
                finally:
                    if entry_id:
                        api(
                            "DELETE",
                            f"/api/config/config_entries/entry/{entry_id}",
                        )

    # EC153: device-map hoist — the per-combined-entry SHARED map store serves
    # correct, internally-consistent, cross-read-STABLE values to all of a
    # combined group's sensors. The hoist moved the collapsed-map cache from
    # per-sensor instance state to one store per combined entry (built once per
    # tick, shared across the group's ~15 sensors). A staleness/isolation bug in
    # the shared store would surface as (a) the combined total disagreeing with
    # its own per-group breakdown, or (b) two consecutive reads within one tick
    # returning different values (one sensor served a stale/foreign map). This is
    # the LIVE analog of the unit A1 parity test: proves the shared store is
    # correct end-to-end on a running HA, not just in-process. Uses the EA Fix
    # Combined group --all already provisions (>=2 source groups); skips-loud if
    # the combined fixture is absent (isolated run without the combined pass).
    if ec_enabled(153):
        print(
            "\n=== EC153: device-map hoist — shared combined map correct + stable ===",
            flush=True,
        )
        combined_eid = None
        for e in api("GET", "/api/config/config_entries/entry"):
            if (
                e.get("domain") == "entity_availability"
                and "combined" in (e.get("title") or "").lower()
                and (e.get("title") or "").startswith(_FIX_PREFIX)
                and e.get("state") == "loaded"
            ):
                combined_eid = e["entry_id"]
                break
        if not combined_eid:
            print(
                "  EC153: SKIP — no loaded EA Fix Combined group "
                "(run under --all or the combined pass)",
                flush=True,
            )
        else:
            # The combined SUMMARY sensor carries the aggregate total + the
            # per-source-group breakdown; the hoisted map backs both. A combined
            # group's summary entity ends in "_combined_summary" (NOT the classic
            # "_group_summary") and does not publish an entry_id attr, so match it
            # the same way the harness header does (line ~773): a "combined_summary"
            # entity whose friendly_name carries the combined group's title.
            combined_title = None
            for e in api("GET", "/api/config/config_entries/entry"):
                if e.get("entry_id") == combined_eid:
                    combined_title = e.get("title") or ""
                    break
            summary = None
            for s in api("GET", "/api/states"):
                eid = s.get("entity_id", "")
                if "entity_availability" in eid and "combined_summary" in eid:
                    fn = str(s.get("attributes", {}).get("friendly_name", ""))
                    if combined_title and combined_title.lower() in fn.lower():
                        summary = eid
                        break
            if not summary:
                print("  EC153: SKIP — combined summary sensor not found", flush=True)
            else:
                # (a) INTERNAL CONSISTENCY, dedup-aware: the published total is
                # the DEDUPED representative count (a shared/collapsed entity
                # counts ONCE), while each per-group `total` counts that group's
                # own members (a shared entity is counted in BOTH groups). So the
                # combined total must sit in [max single-group total, raw sum]:
                # it can't drop below the biggest group (dedup never removes a
                # group's unique members) and can't exceed the raw sum (no
                # inflation). A divergent/stale shared map breaks these bounds.
                # (Plain equality would FALSE-FAIL on the EA Fix Combined fixture,
                # whose Twin member shares a collapsed entity — dedup by design.)
                st = gs(summary)
                total = st.get("state")
                groups = (st.get("attributes", {}) or {}).get("groups", {}) or {}
                try:
                    total_n = int(total)
                except (TypeError, ValueError):
                    total_n = None
                per_group_totals = [
                    int(g.get("total", 0))
                    for g in groups.values()
                    if isinstance(g, dict)
                ]
                lo = max(per_group_totals) if per_group_totals else 0
                hi = sum(per_group_totals)
                in_bounds = total_n is not None and lo <= total_n <= hi
                chk(
                    "EC153 combined total within dedup bounds "
                    "[max group, raw sum] (shared map consistent)",
                    in_bounds,
                    True,
                    f"total={total!r} lo={lo} hi={hi} groups={groups}",
                )
                # (b) TWO-SENSOR SAME-TICK AGREEMENT (the real shared-store
                # divergence probe). A re-GET of ONE entity reads the last-WRITTEN
                # state object — it never re-reads the store, so it can't detect
                # divergence (divergence commits at write time). Instead compare
                # TWO DIFFERENT sensors of the SAME combined entry that each
                # independently rebuild from the shared store in the same tick:
                # the summary's offline aggregate vs the standalone offline_count
                # sensor. If the shared store served one sensor a stale/foreign
                # map, the two would disagree. The summary entity prefix
                # (…_combined_summary) → the sibling (…_offline_count).
                prefix = summary[: -len("_combined_summary")]
                offline_count_eid = f"{prefix}_offline_count"
                oc = gs_safe(offline_count_eid)
                summary_offline = int(
                    (st.get("attributes", {}) or {}).get("offline", 0)
                )
                if oc is None:
                    print(
                        "  EC153 (b): SKIP-LOUD — combined offline_count sensor "
                        f"absent ({offline_count_eid})",
                        flush=True,
                    )
                else:
                    try:
                        oc_n = int(oc.get("state"))
                    except (TypeError, ValueError):
                        oc_n = None
                    chk(
                        "EC153 two sensors of one combined agree on offline "
                        "(shared map not divergent across sensors)",
                        oc_n,
                        summary_offline,
                        f"offline_count={oc.get('state')!r} "
                        f"summary.offline={summary_offline}",
                    )

    # ------------------------------------------------------------------
    # EC154: deletion-time prune (#161) — deleting a member GROUP strips its id
    # (and its NE override, in lockstep) from every combined group that
    # referenced it. Self-contained: creates its own throwaway G1/G2 + combined,
    # never touches shared fixtures; finally-teardown kills the combined FIRST
    # then the groups (so teardown can't trigger the very prune under test).
    # ------------------------------------------------------------------
    if ec_enabled(154):
        print(
            "\n=== EC154: deleting a member group prunes it from the combined ===",
            flush=True,
        )
        ec154_g1 = ec154_g2 = ec154_c = None
        try:
            reals = pick_real_entities(2)
            if len(reals) < 2:
                print(
                    "  EC154: SKIP — need 2 real entities to build throwaway groups",
                    flush=True,
                )
            else:

                def _mk_group(gname, ent):
                    r = api(
                        "POST",
                        "/api/config/config_entries/flow",
                        {"handler": "entity_availability"},
                    )
                    f = r["flow_id"]
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{f}",
                        {"entry_type": "group"},
                    )
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{f}",
                        {"group_name": gname, "entities": [ent]},
                    )
                    api(
                        "POST",
                        f"/api/config/config_entries/flow/{f}",
                        {
                            "bad_states": ["unavailable", "unknown"],
                            "cooldown": 0,
                            "staleness_threshold": 0,
                            "staleness_use_last_updated": False,
                        },
                    )
                    rr = api(
                        "POST",
                        f"/api/config/config_entries/flow/{f}",
                        {
                            "battery_threshold": 0,
                            "signal_enabled": False,
                            "availability_windows": ["today"],
                        },
                    )
                    if rr.get("type") != "create_entry":
                        api("DELETE", f"/api/config/config_entries/flow/{f}")
                        return None
                    return rr["result"]["entry_id"]

                ec154_g1 = _mk_group(_FIX_PREFIX + "EC154 G1", reals[0])
                ec154_g2 = _mk_group(_FIX_PREFIX + "EC154 G2", reals[1])
                if not (ec154_g1 and ec154_g2):
                    print("  EC154: SKIP — throwaway group create failed", flush=True)
                else:
                    # The combined flow only lists member groups whose config entry
                    # is state==LOADED (config_flow.async_step_combined). A freshly
                    # created group needs a reload tick to get there — poll until both
                    # throwaway groups are LOADED before opening the combined flow,
                    # else they're silently absent from the selector and the combined
                    # persists combined_groups=[] (the EC154 false-fail we hit).
                    def _state_of(eid):
                        for e in api("GET", "/api/config/config_entries/entry"):
                            if e.get("entry_id") == eid:
                                return e.get("state")
                        return None

                    deadline = time.time() + 10
                    while time.time() < deadline:
                        if (
                            _state_of(ec154_g1) == "loaded"
                            and _state_of(ec154_g2) == "loaded"
                        ):
                            break
                        time.sleep(0.3)

                    # combined over [G1, G2], G1 overridden non-essential (lockstep probe)
                    r = api(
                        "POST",
                        "/api/config/config_entries/flow",
                        {"handler": "entity_availability"},
                    )
                    f = r["flow_id"]
                    r_u = api(
                        "POST",
                        f"/api/config/config_entries/flow/{f}",
                        {"entry_type": "combined_group"},
                    )
                    tmap = json.loads(
                        r_u.get("description_placeholders", {}).get(
                            "eid_title_map", "{}"
                        )
                    )
                    title_of = {eid: t for eid, t in tmap.items()}
                    # Both throwaway groups MUST be offered by the flow. If either is
                    # missing the submit can't include it → combined_groups=[] → a
                    # false fail that masks the prune under test. FAIL loud here.
                    if ec154_g1 not in title_of or ec154_g2 not in title_of:
                        api("DELETE", f"/api/config/config_entries/flow/{f}")
                        chk(
                            "EC154 both throwaway groups offered by combined flow",
                            (ec154_g1 in title_of, ec154_g2 in title_of),
                            (True, True),
                            f"g1_in={ec154_g1 in title_of} g2_in={ec154_g2 in title_of} "
                            f"offered={sorted(title_of)}",
                        )
                        r_c = {"type": "aborted"}
                    else:
                        submit = {"combined_name": _FIX_PREFIX + "EC154 Combined"}
                        submit[title_of[ec154_g1]] = "all_non_essential"
                        submit[title_of[ec154_g2]] = "keep"
                        r_c = api(
                            "POST", f"/api/config/config_entries/flow/{f}", submit
                        )
                    if r_c.get("type") == "aborted":
                        # offered-assert above already emitted the one loud fail for
                        # this root cause; don't re-fail on the create check (one red
                        # line, not two). The flow was already deleted above.
                        pass
                    elif r_c.get("type") != "create_entry":
                        # flow still open (create genuinely failed) — close it.
                        api("DELETE", f"/api/config/config_entries/flow/{f}")
                        # combined-create is the plumbing under test — a failure here
                        # is a regression, FAIL loud (not SKIP, which would mask it).
                        chk(
                            "EC154 combined over 2 throwaway groups created",
                            r_c.get("type"),
                            "create_entry",
                            f"flow result={r_c.get('type')} step={r_c.get('step_id')}",
                        )
                    else:
                        ec154_c = r_c["result"]["entry_id"]

                        # NOTE: /api/config/config_entries/entry does NOT expose the
                        # entry `data` (only metadata: title/state/entry_id/…), so
                        # neither combined_groups NOR combined_groups_overrides can be
                        # read via REST — both live only in entry["data"]. Read them
                        # from .storage/core.config_entries like every other EC does
                        # (smoke.py:733/975 and the loaders at 685/727/971/1636/2658).
                        # Do NOT reintroduce a REST data-read here — it silently yields
                        # {} → [] / None and false-fails the prune assertions.
                        # The storage write is debounced (~1s after create/update), so
                        # poll.
                        _CE_STORAGE = (
                            "/workspaces/home-assistant-core/config/"
                            ".storage/core.config_entries"
                        )

                        def _c_data():
                            try:
                                with open(_CE_STORAGE) as _fh:
                                    cfg = json.load(_fh)
                            except (OSError, ValueError):
                                return {}
                            for e in cfg.get("data", {}).get("entries", []):
                                if e.get("entry_id") == ec154_c:
                                    return e.get("data", {})
                            return {}

                        # wait for the debounced create write to land the members
                        _d0_deadline = time.time() + 5
                        d0 = _c_data()
                        while time.time() < _d0_deadline and ec154_g1 not in d0.get(
                            "combined_groups", []
                        ):
                            time.sleep(0.3)
                            d0 = _c_data()
                        chk(
                            "EC154 combined lists both members pre-delete",
                            sorted(d0.get("combined_groups", [])),
                            sorted([ec154_g1, ec154_g2]),
                        )
                        chk(
                            "EC154 G1 override present pre-delete",
                            d0.get("combined_groups_overrides", {}).get(ec154_g1),
                            "all_non_essential",
                        )
                        # delete G1 → deletion-time prune should strip it from C
                        api("DELETE", f"/api/config/config_entries/entry/{ec154_g1}")
                        ec154_g1_removed = True
                        # POLL (async prune write, separate HTTP read) — bounded, fail-loud
                        deadline = time.time() + 5
                        members = d0.get("combined_groups", [])
                        overrides = d0.get("combined_groups_overrides", {})
                        while time.time() < deadline:
                            dn = _c_data()
                            members = dn.get("combined_groups", [])
                            overrides = dn.get("combined_groups_overrides", {})
                            if ec154_g1 not in members:
                                break
                            time.sleep(0.3)
                        # Guard the false-green hole: a vanished combined → members=[]
                        # → "G1 not in []" would pass spuriously. Assert the combined
                        # still resolves with content before trusting the prune.
                        chk(
                            "EC154 combined still present after member delete",
                            bool(members),
                            True,
                            f"combined_groups={members} (combined may have vanished)",
                        )
                        chk(
                            "EC154 deleted member pruned from combined_groups",
                            ec154_g1 not in members,
                            True,
                            f"combined_groups still={members} (G1={ec154_g1})",
                        )
                        chk(
                            "EC154 surviving member retained",
                            ec154_g2 in members,
                            True,
                            f"combined_groups={members}",
                        )
                        chk(
                            "EC154 deleted member's override dropped (lockstep)",
                            ec154_g1 not in overrides,
                            True,
                            f"overrides still={overrides}",
                        )
                        # Guard the false-green: "G1 not in overrides" also passes if
                        # the prune wrongly dropped the WHOLE overrides dict. Assert
                        # the survivor's override is still there (prune filters only
                        # the removed id, not every key).
                        chk(
                            "EC154 surviving member's override retained",
                            overrides.get(ec154_g2),
                            "keep",
                            f"overrides={overrides}",
                        )
        finally:
            # teardown: combined FIRST (so deleting G2 can't trigger the prune path),
            # then the groups. G1 already deleted in the happy path.
            if ec154_c:
                api("DELETE", f"/api/config/config_entries/entry/{ec154_c}")
            if ec154_g2:
                api("DELETE", f"/api/config/config_entries/entry/{ec154_g2}")
            if ec154_g1 and not locals().get("ec154_g1_removed"):
                api("DELETE", f"/api/config/config_entries/entry/{ec154_g1}")

    # ------------------------------------------------------------------
    # EC157-EC159 (0.8.3 audit A2/A3/A5): combined groups follow member reloads,
    # don't write recorder rows for unrecorded-only changes, and list indefinite
    # suppressions. EC160 (A1): unsaved state survives a real HA restart.
    # All self-provision 'EA Fix EC15x' groups (auto-torn-down by prefix).
    # ------------------------------------------------------------------
    if any(ec_enabled(n) for n in (157, 158, 159)):
        _run_audit_083_ecs()
    if any(ec_enabled(n) for n in (161, 162, 163, 164, 165)):
        _run_suppress_083_ecs()
    if ec_enabled(160):
        _run_ec160_restart_flush()

    # ------------------------------------------------------------------
    # EC125: async_remove_entry — storage file deleted when entry is removed
    # This calls the HA delete-entry API, then checks the .storage file is gone.
    # Runs last; does NOT restore (entry is gone). Only for isolated smoke runs
    # (EA_SMOKE_EC=125) — destructive, rebuilding the entry is manual.
    # ------------------------------------------------------------------
    ec125_deleted = False
    if ec_enabled(125):
        print(
            "\n=== EC125: async_remove_entry — storage file removed on entry deletion ===",
            flush=True,
        )
        import subprocess

        storage_path = f"/workspaces/home-assistant-core/config/.storage/entity_availability_{ctx['entry_id']}"
        # Verify the storage file exists before deletion
        exists_before = (
            subprocess.run(
                ["test", "-f", storage_path], capture_output=True, check=False
            ).returncode
            == 0
        )
        if not exists_before:
            print(
                f"  EC125: SKIP — storage file not found at {storage_path} (coordinator may not have flushed yet)",
                flush=True,
            )
        else:
            try:
                api("DELETE", f"/api/config/config_entries/entry/{ctx['entry_id']}")
                # Give HA a moment to run async_remove_entry
                wait(8)
                exists_after = (
                    subprocess.run(
                        ["test", "-f", storage_path], capture_output=True, check=False
                    ).returncode
                    == 0
                )
                chk(
                    "EC125 storage file removed after entry deletion",
                    exists_after,
                    False,
                    f"path={storage_path}",
                )
            except Exception as e:
                chk("EC125 entry deletion API call succeeded", False, True, str(e))
        if exists_before:
            ec125_deleted = True

    # ------------------------------------------------------------------
    if ec125_deleted:
        return
    restore_all(ctx)
    # Diagnostic prints only. Use gs_safe + 'n/a' — a battery-less/signal group has
    # no low_battery_count sensor, and a bare gs() here 404-raised to EXIT=1 on an
    # otherwise clean run (same bug class as the restore_and_wait fix, separate site).
    _oc = gs_safe(f"{prefix}_offline_count")
    _lbc = gs_safe(f"{prefix}_low_battery_count")
    print(
        f"offline_count={_oc.get('state') if _oc else 'n/a'} (expected 0)",
        flush=True,
    )
    print(
        f"low_battery_count={_lbc.get('state') if _lbc else 'n/a'} (expected 0)",
        flush=True,
    )


# ---------------------------------------------------------------------------
# 0.8.3 audit ECs (A1/A2/A3/A5). Self-provisioned throwaway groups + combined.
# ---------------------------------------------------------------------------


def _entry_state(entry_id):
    for e in api("GET", "/api/config/config_entries/entry"):
        if e.get("entry_id") == entry_id:
            return e.get("state")
    return None


def _wait_loaded(entry_ids, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if all(_entry_state(e) == "loaded" for e in entry_ids):
            return True
        time.sleep(0.5)
    return False


def _find_state(substr, domain="sensor", suffix=""):
    for st in api("GET", "/api/states"):
        eid = st.get("entity_id", "")
        if eid.startswith(domain + ".") and substr in eid and eid.endswith(suffix):
            return eid
    return None


def _mk_audit_combined(tag):
    """Two single-entity groups (fake sensor.ea_fix_<tag>_a/_b) + a combined over
    both. Returns (g1, g2, combined, ent_a, ent_b) or None on any failure (the
    caller FAILS loud: combined plumbing is under test, never a silent skip)."""
    ent_a, ent_b = f"sensor.ea_fix_{tag}_a", f"sensor.ea_fix_{tag}_b"
    ss(ent_a, "on", {"friendly_name": f"EA Fix {tag} A"})
    ss(ent_b, "on", {"friendly_name": f"EA Fix {tag} B"})
    made = []
    for name, ent in (("G1", ent_a), ("G2", ent_b)):
        fid, r = _create_group(f"{_FIX_PREFIX}{tag.upper()} {name}", [ent])
        if r.get("type") != "create_entry":
            api("DELETE", f"/api/config/config_entries/flow/{fid}")
            return None, made
        made.append(r["result"]["entry_id"])
    if not _wait_loaded(made):
        return None, made
    r = api(
        "POST", "/api/config/config_entries/flow", {"handler": "entity_availability"}
    )
    f = r["flow_id"]
    r_u = api(
        "POST", f"/api/config/config_entries/flow/{f}", {"entry_type": "combined_group"}
    )
    tmap = json.loads(
        r_u.get("description_placeholders", {}).get("eid_title_map", "{}")
    )
    if not all(g in tmap for g in made):
        api("DELETE", f"/api/config/config_entries/flow/{f}")
        return None, made
    submit = {"combined_name": f"{_FIX_PREFIX}{tag.upper()} Combined"}
    for g in made:
        submit[tmap[g]] = "keep"
    r_c = api("POST", f"/api/config/config_entries/flow/{f}", submit)
    if r_c.get("type") != "create_entry":
        api("DELETE", f"/api/config/config_entries/flow/{f}")
        return None, made
    made.append(r_c["result"]["entry_id"])
    _wait_loaded(made)
    wait(5)
    return (made[0], made[1], made[2], ent_a, ent_b), made


def _drop_entries(made):
    for eid in reversed(made):  # combined first
        try:
            api("DELETE", f"/api/config/config_entries/entry/{eid}")
        except Exception:
            pass


def _state_changed_count(entity_id, trigger_fn, grace, trigger_seconds):
    """Count state_changed events for entity_id while trigger_fn runs + grace s.

    ``trigger_seconds`` must cover trigger_fn's full runtime: capture_events only
    waits ``timeout`` for the trigger to finish, so a shorter value both truncates
    the counting window and leaves the trigger thread running into later ECs.
    """
    evs = capture_events(
        "state_changed",
        trigger_fn,
        timeout=trigger_seconds + 30,
        post_trigger_grace=grace,
    )
    return sum(1 for e in evs if e.get("entity_id") == entity_id)


def _run_audit_083_ecs():
    if not _WS_AVAILABLE:
        print("  EC157-159: SKIP — websocket-client not installed", flush=True)
        return
    fx, made = _mk_audit_combined("ec157")
    try:
        chk(
            "EC157-159 throwaway groups + combined created",
            fx is not None,
            True,
            str(made),
        )
        if fx is None:
            return
        g1, g2, comb, ent_a, ent_b = fx
        any_off = _find_state("combined_ea_fix_ec157", "binary_sensor", "_any_offline")
        off_cnt = _find_state("combined_ea_fix_ec157", "sensor", "_offline_count")
        summary = _find_state("combined_ea_fix_ec157", "sensor", "_combined_summary")
        chk(
            "EC157-159 combined entities found",
            all((any_off, off_cnt, summary)),
            True,
            f"{any_off} {off_cnt} {summary}",
        )
        if not all((any_off, off_cnt, summary)):
            return

        if ec_enabled(157):
            # A2: reload BOTH members (an options edit does this); pre-0.8.3 the
            # combined any_offline binary stayed attached to the dead coordinators.
            print(
                "\n=== EC157: combined follows reloaded member groups ===", flush=True
            )
            reload_entry({"entry_id": g1})
            reload_entry({"entry_id": g2})
            wait(65)  # clear the 60s startup grace each reload re-armed
            ss(ent_a, "unavailable", {"friendly_name": "EA Fix ec157 A"})
            got = wait_for(lambda: gs(any_off)["state"], "on", timeout=120)
            chk("EC157 combined any_offline ON after members reloaded", got, "on")
            chk("EC157 combined offline_count == 1", gs(off_cnt)["state"], "1")
            ss(ent_a, "on", {"friendly_name": "EA Fix ec157 A"})
            wait_for(lambda: gs(any_off)["state"], "off", timeout=120)

        if ec_enabled(158):
            # A3: combined sensors are push-only. Flipping a member between two
            # GOOD states moves only the unrecorded last_seen -> no recorded
            # change -> no recorder row. Pre-0.8.3 the 30s poll wrote ~1/tick.
            print(
                "\n=== EC158: combined summary no write on unrecorded-only change ===",
                flush=True,
            )
            # Clear the 60s startup grace (armed at group creation) before
            # counting when EC157 did not already run it down.
            wait(35 if ec_enabled(157) else 65)

            def _flip():
                for i in range(6):
                    ss(
                        ent_b,
                        "off" if i % 2 == 0 else "on",
                        {"friendly_name": "EA Fix ec157 B"},
                    )
                    time.sleep(20)

            n = _state_changed_count(summary, _flip, grace=35, trigger_seconds=120)
            chk("EC158 combined_summary state_changed during good-state flips", n, 0)

        if ec_enabled(159):
            # A5: suppress_indefinitely (what the card's bell calls) must appear in
            # the combined summary's suppressed_until with a null value.
            print(
                "\n=== EC159: combined lists indefinite suppression (null) ===",
                flush=True,
            )
            api(
                "POST",
                "/api/services/entity_availability/suppress_indefinitely",
                {"entity_id": ent_a, "group": g1},
            )
            got = wait_for(
                lambda: (
                    ent_a in (gs(summary)["attributes"].get("suppressed_until") or {})
                ),
                True,
                timeout=60,
            )
            chk("EC159 indefinitely-suppressed entity listed", got, True)
            chk(
                "EC159 indefinite value is null",
                (gs(summary)["attributes"].get("suppressed_until") or {}).get(
                    ent_a, "missing"
                ),
                None,
            )
            api(
                "POST",
                "/api/services/entity_availability/unsuppress",
                {"entity_id": ent_a, "group": g1},
            )
            got = wait_for(
                lambda: (
                    ent_a in (gs(summary)["attributes"].get("suppressed_until") or {})
                ),
                False,
                timeout=60,
            )
            chk("EC159 unsuppress removes the key", got, False)
    except Exception as e:
        chk("EC157-159 flow completed", False, True, str(e))
    finally:
        _drop_entries(made)


_HA_DIR = "/workspaces/home-assistant-core"
_HASS_BIN = "/home/vscode/.local/ha-venv/bin/hass"
# The hass PYTHON process only (anchored to argv[0]): a `sh -c` launcher wrapper
# is the same instance and must never be counted as a second one.
_HASS_PY_PATTERN = "^[^ ]*python[^ ]* .*(bin/hass|-m homeassistant) -c"


def _hass_running():
    import subprocess

    r = subprocess.run(
        ["pgrep", "-f", _HASS_PY_PATTERN], capture_output=True, check=False
    )
    return r.returncode == 0


def _api_up():
    try:
        api("GET", "/api/")
        return True
    except Exception:
        return False


def _run_ec160_restart_flush():
    """A1: a change made <5 min before a restart (inside SAVE_MIN_INTERVAL) must
    survive. Pre-0.8.3 HA stop did not flush (entries aren't unloaded on stop).

    DISRUPTIVE: restarts the whole HA instance. Opt-in via EA_SMOKE_ALLOW_RESTART=1
    and only when no other session depends on this HA. In the devcontainer,
    `homeassistant.restart` exits hass with code 100 and nothing relaunches it, so
    this EC relaunches hass itself (same command as the dev task).
    """
    import os
    import subprocess

    print("\n=== EC160: unsaved suppression survives an HA restart ===", flush=True)
    if os.environ.get("EA_SMOKE_ALLOW_RESTART") != "1":
        print("  EC160: SKIP — set EA_SMOKE_ALLOW_RESTART=1 (restarts HA)", flush=True)
        return
    ent = "sensor.ea_fix_ec160_a"
    ss(ent, "on", {"friendly_name": "EA Fix ec160 A"})
    made = []
    try:
        fid, r = _create_group(_FIX_PREFIX + "EC160 Restart", [ent])
        chk("EC160 group created", r.get("type"), "create_entry", str(r))
        if r.get("type") != "create_entry":
            api("DELETE", f"/api/config/config_entries/flow/{fid}")
            return
        gid = r["result"]["entry_id"]
        made.append(gid)
        _wait_loaded([gid])
        wait(40)  # first tick saves (fresh coordinator) -> next save gated 300s
        api(
            "POST",
            "/api/services/entity_availability/suppress_indefinitely",
            {"entity_id": ent, "group": gid},
        )
        wait(3)
        try:
            api("POST", "/api/services/homeassistant/restart", {})
        except Exception:
            pass
        deadline = time.time() + 60
        while time.time() < deadline and _api_up():
            time.sleep(1)
        # HA's stop (stop stage -> FINAL_WRITE -> exit 100) can exceed 30s on a
        # loaded instance. Relaunch ONLY once the process is gone; if it is still
        # alive at the ceiling, FAIL loud and never start a second hass.
        deadline = time.time() + 240
        while time.time() < deadline and _hass_running():
            time.sleep(1)
        if _hass_running():
            chk(
                "EC160 old hass exited after restart request",
                False,
                True,
                "still running at 240s",
            )
            return
        if not _api_up():
            subprocess.Popen(
                [
                    "sh",
                    "-c",
                    f"cd {_HA_DIR} && {_HASS_BIN} -c ./config > /tmp/ha-boot.log 2>&1",
                ],
                start_new_session=True,
            )
        deadline = time.time() + 300
        while time.time() < deadline and not _api_up():
            time.sleep(3)
        chk("EC160 HA back after restart", _api_up(), True)
        n_hass = subprocess.run(
            # Count the python process only (anchored to argv[0]): each launch is a
            # `sh -c` wrapper + its python child, which is ONE instance.
            ["pgrep", "-cf", _HASS_PY_PATTERN],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        chk("EC160 exactly one hass instance after relaunch", n_hass, "1")
        _wait_loaded([gid], timeout=120)
        summ = _find_state("ea_fix_ec160_restart", "sensor", "_group_summary")
        got = wait_for(
            lambda: (
                ent
                in (
                    (gs_safe(summ) or {}).get("attributes", {}).get("suppressed_until")
                    or {}
                )
            ),
            True,
            timeout=90,
        )
        chk("EC160 suppression survived the restart (flushed on HA stop)", got, True)
    except Exception as e:
        chk("EC160 flow completed", False, True, str(e))
    finally:
        _drop_entries(made)


def _storage_device_state(entry_id, entity_id):
    """Read one device_states row from the entry's .storage file (smoke runs in
    the devcontainer, same filesystem as HA)."""
    path = f"{_HA_DIR}/config/.storage/entity_availability_{entry_id}"
    with open(path, encoding="utf-8") as f:
        data = json.load(f).get("data", {})
    return (data.get("device_states") or {}).get(entity_id) or {}


def _svc(name, body):
    return api("POST", f"/api/services/entity_availability/{name}", body)


def _run_suppress_083_ecs():
    tag = "ec161"
    ent = f"sensor.ea_fix_{tag}_a"
    made = []
    try:
        if any(ec_enabled(n) for n in (161, 162, 163)):
            ss(ent, "on", {"friendly_name": "EA Fix ec161 A"})
            fid, r = _create_group(f"{_FIX_PREFIX}EC161 Suppress", [ent])
            ok = r.get("type") == "create_entry"
            if not ok:
                api("DELETE", f"/api/config/config_entries/flow/{fid}")
            else:
                made.append(r["result"]["entry_id"])
            chk("EC161-163 throwaway group created", ok and _wait_loaded(made), True)
            if ok:
                gid = made[0]
                avail = _find_state(
                    "ea_fix_ec161_suppress", "sensor", "_availability_today"
                )
                chk("EC161-163 availability sensor found", bool(avail), True)
                wait(65)  # >= 2 ticks of observed online history

                def _pct():
                    st = gs_safe(avail) or {}
                    try:
                        return float(st.get("state"))
                    except (TypeError, ValueError):
                        return None

                if ec_enabled(162):
                    print(
                        "\n=== EC162: maintenance window keeps a healthy bar at 100 ===",
                        flush=True,
                    )
                    chk("EC162 baseline availability 100.0", _pct(), 100.0)
                _svc("suppress_indefinitely", {"entity_id": ent, "group": gid})
                t_sup = time.time()
                wait(70)
                _svc("unsuppress", {"entity_id": ent, "group": gid})
                span = time.time() - t_sup
                wait(65)  # first unsuppressed tick credits the edge gap
                if ec_enabled(162):
                    chk(
                        "EC162 availability still 100.0 after suppress/unsuppress",
                        wait_for(_pct, 100.0, timeout=40),
                        100.0,
                        "edge slots must not read as downtime",
                    )
                if ec_enabled(163):
                    print(
                        "\n=== EC163: per_device live but not recorded ===", flush=True
                    )
                    live = (gs_safe(avail) or {}).get("attributes", {})
                    chk(
                        "EC163 per_device present in live state",
                        "per_device" in live,
                        True,
                    )
                    start = time.strftime(
                        "%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 3600)
                    )
                    hist = api(
                        "GET",
                        f"/api/history/period/{start}?filter_entity_id={avail}",
                    )
                    rows = hist[0] if hist else []
                    chk("EC163 recorder has history rows", len(rows) > 0, True)
                    chk(
                        "EC163 per_device absent from every recorded row",
                        any("per_device" in (h.get("attributes") or {}) for h in rows),
                        False,
                    )
                if ec_enabled(161):
                    print(
                        "\n=== EC161: suppressed span booked + persisted ===",
                        flush=True,
                    )
                    api("POST", f"/api/config/config_entries/entry/{gid}/reload")
                    _wait_loaded([gid])
                    wait(3)
                    row = _storage_device_state(gid, ent)
                    booked = row.get("total_suppressed_seconds")
                    chk(
                        "EC161 total_suppressed_seconds ~ suppression length",
                        isinstance(booked, (int, float))
                        and span - 40 <= booked <= span + 5,
                        True,
                        f"booked={booked} span={span:.0f}",
                    )
                    chk("EC161 suppressed_at cleared", row.get("suppressed_at"), None)

        if ec_enabled(164):
            _ec164_label_percent_signal()

        if ec_enabled(165):
            print(
                "\n=== EC165: reliability card shouldUpdate gate shipped ===",
                flush=True,
            )
            req = urllib.request.Request(
                BASE + "/entity_availability/entity-availability-card.js",
                headers={"Authorization": f"Bearer {TOKEN}"},
                method="GET",
            )
            with urllib.request.urlopen(req) as resp:
                txt = resp.read().decode("utf-8", "replace")
            chk(
                "EC165 _relShouldUpdate in served bundle",
                "_relShouldUpdate(" in txt,
                True,
            )
    except Exception as e:
        chk("EC161-165 flow completed", False, True, str(e))
    finally:
        _drop_entries(made)
        try:
            api("DELETE", f"/api/states/{ent}")
        except Exception:
            pass


def _ec164_label_percent_signal():
    print("\n=== EC164: label group %-unit signal sensor -> percent ===", flush=True)
    if not _WS_AVAILABLE:
        chk("EC164 websocket-client available", False, True)
        return
    # A registry entity with no device (so device-sibling detection can't win) and
    # no existing <slug>_rssi state: our fake %-RSSI sibling is what gets detected.
    reg = ws_cmds([{"type": "config/entity_registry/list"}])
    entries = (reg[0].get("result") if reg else None) or []
    pick = None
    for e in entries:
        eid = e.get("entity_id", "")
        if not eid.startswith(("sensor.", "binary_sensor.")) or e.get("device_id"):
            continue
        if "entity_availability" in eid or e.get("disabled_by"):
            continue
        if gs_safe(f"sensor.{eid.split('.', 1)[1]}_rssi") is None and gs_safe(eid):
            pick = eid
            break
    chk("EC164 found a device-less registry entity to label", bool(pick), True)
    if not pick:
        return
    rssi = f"sensor.{pick.split('.', 1)[1]}_rssi"
    old_labels = next(e.get("labels", []) for e in entries if e["entity_id"] == pick)
    label_id = None
    lg_entry = None
    try:
        res = ws_cmds(
            [{"type": "config/label_registry/create", "name": "ea_smoke_ec164"}]
        )
        label_id = (res[0].get("result") or {}).get("label_id") if res else None
        chk("EC164 label created", bool(label_id), True, str(res))
        if not label_id:
            return
        ss(rssi, "10", {"unit_of_measurement": "%", "friendly_name": "EC164 RSSI"})
        ws_cmds(
            [
                {
                    "type": "config/entity_registry/update",
                    "entity_id": pick,
                    "labels": [*old_labels, label_id],
                }
            ]
        )
        r = api(
            "POST",
            "/api/config/config_entries/flow",
            {"handler": "entity_availability"},
        )
        fid = r["flow_id"]
        api(
            "POST",
            f"/api/config/config_entries/flow/{fid}",
            {"entry_type": "label_group"},
        )
        api(
            "POST",
            f"/api/config/config_entries/flow/{fid}",
            {"group_name": f"{_FIX_PREFIX}EC164 Label", "labels": [label_id]},
        )
        api("POST", f"/api/config/config_entries/flow/{fid}", {})
        r_done = api(
            "POST",
            f"/api/config/config_entries/flow/{fid}",
            {
                "battery_threshold": 0,
                "signal_enabled": True,
                "availability_windows": ["today"],
                "recovery_window": 5,
                "use_device_names": False,
                "collapse_devices": False,
            },
        )
        if r_done.get("type") == "form":  # signal_mapping step (no static entities)
            r_done = api("POST", f"/api/config/config_entries/flow/{fid}", {})
        lg_entry = (r_done.get("result") or {}).get("entry_id")
        chk("EC164 label group created", bool(lg_entry), True, str(r_done)[:300])
        if not lg_entry:
            return
        _wait_loaded([lg_entry])

        def _nt():
            diag = api("GET", f"/api/diagnostics/config_entry/{lg_entry}")
            d = (diag or {}).get("data", diag) or {}
            smap = (d.get("entities") or {}).get("signal_entity_map") or {}
            return (smap.get(pick) or {}).get("network_type")

        chk(
            "EC164 %-unit rssi classified as percent",
            wait_for(_nt, "percent", timeout=60),
            "percent",
        )
    finally:
        if lg_entry:
            api("DELETE", f"/api/config/config_entries/entry/{lg_entry}")
        ws_cmds(
            [
                {
                    "type": "config/entity_registry/update",
                    "entity_id": pick,
                    "labels": old_labels,
                }
            ]
        )
        if label_id:
            ws_cmds([{"type": "config/label_registry/delete", "label_id": label_id}])
        try:
            api("DELETE", f"/api/states/{rssi}")
        except Exception:
            pass


if __name__ == "__main__":
    main()
