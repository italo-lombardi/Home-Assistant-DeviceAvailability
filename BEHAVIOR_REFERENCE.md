# Entity Availability — Behavior Reference

How the coordinator decides an entity is offline, stale, low on battery, or on
a poor signal — and exactly when each of the eight bus events fires, with what
payload. This is the runtime truth behind the events in the trigger picker and
the status shown on the card. For ready-made automations that consume these
events see [`AUTOMATION_EXAMPLES.md`](AUTOMATION_EXAMPLES.md).

Source of truth: `custom_components/entity_availability/coordinator.py` (per-group
events) and `combined_sensor.py` (combined-group events). Event names and
thresholds: `const.py`.

---

## 1. What a group does

A group watches a set of entities and reports their health along four
independent axes:

- **offline** — the entity is in one of the group's configured *bad states*
  (default `unavailable`/`unknown`, user-editable per group), or is missing
  entirely.
- **stale** — the entity is reachable but has stopped reporting new data for
  longer than the group's configured staleness threshold (disabled by default).
- **low_battery** — the entity's battery is below the configured threshold
  (on by default; threshold 20 %, set to 0 to disable).
- **poor_signal** — the entity's signal has dropped into the "poor" tier
  (off by default — opt-in, and each entity needs a signal-sensor mapping;
  the good/ok/poor cutoffs are fixed per network type, not user-set).

Each poll, every axis is re-checked. An event fires only when an axis
**changes state** — the moment it flips, not on every poll it stays there.

**How membership is defined.** A group's members come from one of two sources,
chosen when the group is created:

- **Static** — an explicit list of entities you pick. Fixed until you edit it.
- **By label** — one or more Home Assistant *labels*. Both the **Labels to
  Monitor** field and the optional **Non-Essential Labels** field accept
  MULTIPLE labels; an entity matches if it carries ANY of the labels in a field
  (union, not intersection). Members = every entity carrying any selected
  monitor-label **directly**, plus every entity belonging to a **device** that
  carries one, deduped. The set is re-resolved **live**: tag an entity or device
  and it joins within a short debounce (seconds); untag it and it leaves. Renaming,
  disabling or re-enabling a labelled entity, or moving it to another device, also
  re-resolves the set (a renamed entity keeps its place under its new id). No
  restart, no re-save. The **Non-Essential Labels** field adds further members
  that are monitored but flagged non-essential — an entity carrying any
  non-essential label joins even if it carries none of the monitor-labels (same
  as a classic group's non-essential entity field); a member carrying both a
  monitor-label and a non-essential label is flagged non-essential.
  Everything downstream (the four axes, suppression, availability
  windows, combined-group inclusion) is identical to a static group — only the
  membership *source* differs. Two consequences specific to label groups: (1) a
  member that loses the label has its stored availability history pruned on the
  next save, exactly as removing an entity from a static group would — re-adding
  the label starts its history fresh; (2) battery and signal sensors are
  auto-detected per member (a per-entity manual override can still be set in the
  group's options against whatever members are resolved at that moment). The
  detected signal sensor's network type is inferred from its entity id (`_linkquality`
  / `_lqi` → Zigbee LQI), else from its unit — `%` → Percentage — else Generic/RSSI
  (dBm). The unit is read from the live state, falling back to the entity registry
  when the state does not exist yet (startup). The same inference pre-selects the
  network type in the setup and options wizards. A `%` sensor read on the dBm scale
  would classify 10 % as good and never fire `poor_signal`.


Every event says which group it came from, in an `entry_id` field — a unique
ID HA gives each group that never changes, even if the group is renamed. An
automation can match on it to react to just one group; in the editor, the
named trigger's **Group** dropdown fills it in for you.

**One poll can fire more than one event.** The axes are independent, so a
single entity can trip several at once. Most often going offline fires just
`offline`. But because an offline entity stops sending readings, any axis that
was *already* flagged sees "no data" as a recovery: an entity that was stale
fires `stale_recovered`, and one on poor signal fires `signal_ok`, in the same
poll it first reads unreachable (the start of its cooldown, ahead of the `offline`
event itself). Battery is the exception — its last-known level is
retained, so it stays quiet rather than falsely recovering.

---

## 2. The eight events

All **per-group** payloads carry `entity_id` (HA's address for the affected
entity, e.g. `binary_sensor.front_door`), `group` (the group's display
name), and `entry_id` (the group's config entry). Beyond those three, each
event carries the fields in the table. At fire time the coordinator also stamps
the firing category's `{cat}_count` and `{cat}_entities` onto the payload — a
snapshot of the group's state in that category at the moment of the transition
(one matching member per device when collapsed, non-suppressed, essential only). Non-essential entities are left out of that
snapshot but still fire their own per-group events, so a non-essential entity's
event can carry e.g. `offline_count: 0`. Use the
payload count, not the matching sensor: the sensor is written asynchronously
and may lag a poll.

| Event | Fires when | Extra payload fields |
|---|---|---|
| **offline** | An entity enters one of the group's configured bad states (or goes missing) and is confirmed offline (after the group's cooldown, outside the 60 s startup grace). | `offline_since` (ISO, backdated to the cooldown start), `offline_count`, `offline_entities` |
| **recovered** | A previously-offline entity returns online. | `downtime_seconds`, `offline_count`, `offline_entities` (the recovered entity already excluded) |
| **stale** | A reachable entity's data goes stale (rising edge of `is_stale`). | `stale_since` (ISO), `stale_count`, `stale_entities` |
| **stale_recovered** | A stale entity resumes reporting (falling edge). | `stale_since` (ISO), `stale_count`, `stale_entities` (recovered entity excluded) |
| **low_battery** | An entity's battery drops below threshold (rising edge). | `battery_level`, `low_battery_count`, `low_battery_entities` |
| **battery_ok** | A low-battery entity's level rises back above threshold (falling edge; a dead battery that drops to `None` does not fire this — only a fresh numeric reading clears low). | `battery_level`, `low_battery_count`, `low_battery_entities` (recovered excluded) |
| **poor_signal** | An entity's signal drops into the "poor" tier (rising edge). | `signal_level`, `signal_quality`, `poor_signal_count`, `poor_signal_entities` |
| **signal_ok** | An entity's signal recovers out of "poor" (falling edge). | `signal_level`, `signal_quality`, `poor_signal_count`, `poor_signal_entities` (recovered excluded) |

`offline_count`/`offline_entities` (and the stale/battery/signal equivalents)
are snapshots at the transition: the newly-affected entity **is** included on
the rising-edge event and **already excluded** on the falling-edge event.

> **Named triggers expose these at the top level.** Consumed as a named trigger
> (`entity_availability.offline`, …), the payload fields are `trigger.offline_count`,
> `trigger.entity_id`, etc. — not `trigger.event.data.*`. Same data, flatter path.

---

## 3. Offline lifecycle

An entity is **offline** when its state is in the group's configured **bad
states** (`bad_states` option, default `["unavailable", "unknown"]`) — or when
the entity is missing entirely (its state object is `None`). The default list
is editable per group: the config flow exposes it as a multi-select with
`custom_value=True`, so a group can add arbitrary states (e.g. `off`, `idle`,
`standby`) on top of — or instead of — the two defaults. A missing entity
always counts as bad regardless of the list.

Entering a bad state does not fire **offline** immediately. Two gates stand in
front of the edge:

```
entity enters a configured bad state (or goes missing)
   │
   ├─ within 60 s startup grace ───────────────► no event (HA still settling)
   │
   ├─ within the group's cooldown window ──────► no event yet (debounce a blip)
   │
   └─ still offline after cooldown ────────────► OFFLINE   (offline_since backdated
                                                            to the cooldown start)
```

- **Startup grace (60 s).** For the first 60 s after the integration loads, the
  **offline** transition is suppressed — HA is still restoring states and a
  not-yet-seen entity would read a bad state spuriously. The grace gates
  **only** the offline edge; stale, battery, and signal edges are *not*
  grace-gated and can fire within the first 60 s.
- **Cooldown.** A brief unavailable blip inside the group's cooldown window is
  debounced — the event fires only once the entity is *still* offline after the
  window. `offline_since` is then **backdated to the cooldown start**, so the
  reported outage time counts from when the entity actually dropped, not from
  when the event fired.
- **recovered** fires when the entity comes back; `downtime_seconds` is the
  measured outage, and `offline_count`/`offline_entities` already exclude it.
- **Suppression.** A suppressed entity is left out of the offline counts and
  alerts, and its suppressed time is left out of the availability bar (§10) and of
  MTBF/MTTR (§11). `offline_since` and the recovery event's `downtime_seconds`
  still describe the full physical outage, suppressed part included.
- **Recorder limit on `offline_count` attributes.** The `offline_count` sensor
  publishes one top-level attribute per offline entity (`offline`, `since`,
  `last_recovery`, `last_downtime_seconds`; roughly 200 bytes each). With about
  85 or more essential entities offline at once in one group, the attributes
  exceed the recorder's 16 KB limit: HA logs a warning and stores no attribute
  history for those rows. The count state and the live attributes (read by the
  card and automations) are unaffected. The layout is documented API, so it is
  left as is.

---

## 4. Stale lifecycle

Stale catches an entity that is **reachable** (`available`) but has silently
stopped sending data — a frozen sensor that still answers but never updates.
Disabled by default (`staleness_threshold = 0`); only evaluated when the
threshold is > 0, a state is present, and the entity is not in a bad state — an
offline (or cooling-down) entity is never stale, however long it stays down.

**Which timestamp counts** (option `staleness_use_last_updated`, default off):

- **off → `last_changed`** — only a change in the entity's **main state**
  resets the staleness timer. Attribute-only or repeated same-value reports do
  **not** count as activity.
- **on → `last_updated`** — **any** write resets the timer, including
  attribute-only changes and repeated same-value reports. Read straight from
  the HA state each poll (a same-value write never fires `state_changed`, so a
  cached `last_changed` would look stale). **Load-bearing for RTL-SDR / MQTT /
  Zigbee** sensors that transmit often but hold a steady value (temperature,
  power) — with the default they look stale though healthy; turn this on so
  each transmission counts.

**Going stale, and recovering.** An entity goes **stale** (fires `stale`) once
its data age passes the threshold. To stop the flag flickering when the age
sits right at the threshold, it does not clear the instant the age dips back
under — it clears (fires `stale_recovered`) only once the age drops a little
below, by up to one minute (less if the threshold itself is under two minutes).
That small gap also keeps a just-recovered entity from being re-flagged
immediately.

`stale_since` on both events is when the data went stale, as an ISO timestamp.

---

## 5. Battery lifecycle

Battery monitoring is **on by default** — `battery_threshold` is **20 %** (set
it to 0 to switch battery off entirely). Switching it off clears any low-battery
flag and stored level on the next refresh, silently: no `battery_ok` event fires,
and `any_low_battery` / `low_battery_count` drop to off / 0.

**Where the level is read from.** Every entity you track gets a battery-mapping
row when you set the group up or save its options, so in practice the mapping is
what's read:

1. **The mapping you set** (`battery_entity_map`) — always wins, even when the
   entity could report its own battery. A row pointing at a sensor reads that
   sensor (an on/off sensor reads `on` as empty (0 %) and `off` as full (100 %);
   any other uses its numeric reading). Map an entity to **itself** to read its
   own level. A row left **empty** means "this one has no battery" and skips it.

If an entity has no mapping row at all, the integration falls back, in order,
to the first that yields a value. This happens for a label-group member that
joined after the group's options were last saved (re-open the options to give it
a row; until then its battery sensor is read on the regular poll, not on its
state changes), and for an imported or hand-edited config:

2. **The entity itself**, if it's a battery entity (device class `battery`) and
   currently reachable.
3. **Auto-detected** from the entity's own attributes — a `battery_level` or
   `battery` attribute (a real 0 % counts; only a genuinely absent attribute is
   skipped).
4. **Home Assistant's device record** for the entity.
5. **A guessed companion** named `sensor.<entity>_battery`.

A text reading of `"low"` counts as 0 %; any other text is read as a number.

**Auto-filled suggestions in the UI.** The mapping screen suggests a battery
**sensor to map** — a narrower search than the runtime read above, because a
suggestion has to be an actual entity you could point the row at. It looks for
two things only: a battery sibling on the same device, then a
`sensor.<entity>_battery` companion. The own-state (device class `battery`) and
own-attribute sources have **no separate sensor** to pre-fill — so auto-fill
cannot suggest them. For those, map the entity to **itself** (step 1 then reads
its own state/attributes): leaving the box empty does **not** fall back to
steps 2–3, because the UI writes a row for every tracked entity and an empty row
means "no battery" (step 1 returns skip). The runtime fallback chain (steps 2–5)
is reached only by an entity with **no row at all**: a label-group member that
joined after the options were last saved, or an imported/hand-edited config.

When you **add** a group, each entity's box is pre-filled with that guess when
one is found (a battery sibling or `sensor.<entity>_battery` companion); when
neither exists the guess is empty and the box starts blank. When
you **edit** a group, your saved choices are restored as-is — a box you left
empty stays empty, a sensor you picked stays picked; only entities you have just
added get a fresh guess. Either way these are **suggestions only** — nothing is
mapped until you save. Whatever sits in the box on save becomes the real mapping,
so clear a box to leave an entity unmapped, or correct a wrong guess before
saving. A guess you keep is your mapping; it's your responsibility to confirm it.

**Retain-last-known.** If a fresh read returns `None` (a Zigbee/MQTT/RTL-SDR
battery often reports `unknown` for a poll while still online), the device keeps
its last-known level — the retain is **not** gated on the device being offline,
so an HA-restart transient-unavailable does not wipe a restored level (issue
#111).

**Hysteresis (3 %).** A battery hovering right at the threshold would otherwise
flip the flag on and off every poll as its reading jitters (20 → 19 → 21 → 20…).
To stop that, the flag uses **two different cutoffs** depending on the state it's
already in — a 3 % dead-band between them:

- **Not flagged yet** → goes low the moment the level drops **below** the
  threshold (`level < threshold`).
- **Already flagged** → stays low until the level climbs back to **threshold +
  `BATTERY_HYSTERESIS` (3 %)** or higher. A reading anywhere in the band
  (threshold up to threshold + 3) keeps the existing low flag.

So with the default 20 % threshold: the flag trips at 19 %, but the battery must
reach **23 %** to clear it. A reading bouncing around 20–22 % won't flip it.

```
battery_low = threshold > 0 AND battery_level is not None AND battery_level < threshold
# stay low while already low and still within the band:
if device.is_low_battery AND battery_level is not None
   AND battery_level < threshold + 3:  battery_low = True
```

| level | was low? | now low? | why |
|---|---|---|---|
| 19 | no | **yes** | 19 < 20 (trips) |
| 21 | yes | **yes** | 21 < 23, in band → stays low |
| 23 | yes | **no** | 23 ≥ 23 → clears |
| 21 | no | no | 21 not < 20 → stays clear |

The `battery_level is not None` guard on both lines skips the comparison when
there's no reading (a dead or unknown battery reads `None`, not a number).

**The frozen-flag guard — why a dead battery doesn't fire `battery_ok`.**
`battery_ok` fires on the falling edge **only when `device.battery_level is not
None`**. A dead battery reads `None` (its sensor goes unknown/unavailable, and
at the offline edge a stale % with no fresh reading is cleared to `None`). When
the level is `None`, `battery_low` is also `False` (its condition requires
`is not None`) — so without the guard the `not battery_low` branch would fire a
**spurious** `battery_ok` for a battery that actually *died*. The guard freezes
the flag instead (`device.is_low_battery = battery_low OR device.is_low_battery`
sticks `True`); only a **fresh numeric reading ≥ threshold** clears low and
emits `battery_ok`.

---

## 6. Signal lifecycle

**Opt-in** (`signal_enabled`, default **False**) and **map-only**: each
monitored entity needs an explicit signal-sensor mapping with a network type.
No mapping → `signal_level`/`signal_quality` stay `None` and no signal events
fire.

**Classifying a reading** — `_classify_signal`, per network type
(`SIGNAL_NETWORK_TYPES` supplies `good`/`ok` thresholds and a
`higher_is_better` flag). With `>=` working for both scales:

```
level >= good        → "good"
level >= ok_threshold → "ok"
otherwise             → "poor"
```

A `None`/non-numeric read this poll makes `signal_quality` `None` for the poll
and clears any in-flight debounce (below), never a stale value. The classified
quality is otherwise retained only across the debounce window — the committed
tier holds until a boundary crossing confirms, it is not a persisted value.

**Hysteresis (3) at the poor↔ok boundary only.** When the previous quality was
`"poor"`, `ok_threshold` is nudged by `SIGNAL_HYSTERESIS = 3` so a reading
hovering at the edge doesn't flip poor/ok each poll. The good/ok boundary is
**not** de-jittered — it's display-only and feeds no recorded count. **"poor" is
the only tier that feeds a recorded count.**

**Debounce (wall-clock) at the poor↔non-poor boundary.** Hysteresis handles a
reading *resting* on the edge; it does nothing against a big swing (RSSI
oscillating −86 ↔ −70 clears the ±3 dead-band in both directions). So the
committed quality is gated by `_commit_signal`: a crossing of the poor
boundary must persist `SIGNAL_DEBOUNCE_SECONDS = 60` of **wall-clock time**
before `signal_quality` moves. The gate is time-based, **not** a refresh
count, and this matters: refreshes are state-change driven (`_handle_state_change`
coalesces every push), so a chatty Zigbee/MQTT sensor pushing `_linkquality`
every few seconds fires many refreshes per second — a poll-count debounce
would clear in moments for it while working fine for a 30s-polled Z-Wave
sensor. Measuring elapsed real time is immune to push rate: both sensor kinds
need the same genuine duration before an edge fires. `_classify_signal` stays
a pure per-refresh classifier; `_commit_signal` owns the pending state
(`signal_pending_poor` / `signal_pending_since` on `DeviceState`, both
transient — storage serializes buckets only, never `DeviceState`). Mechanics:

- First refresh that disagrees with the committed tier across the poor boundary
  stamps `signal_pending_since = now` and **holds** the committed value.
- A later refresh, same direction, once `now - signal_pending_since ≥
  SIGNAL_DEBOUNCE_SECONDS`, commits the new tier and clears pending — no matter
  how many refreshes landed in between.
- A reversal before commit (the flap case) re-stamps the other direction — the
  oscillation never accumulates the duration, so it never commits.
- good↔ok moves are **not** a poor-boundary cross and commit instantly (no
  debounce), as before.
- After a `None` gap the next reading seeds instantly if it is good/ok. A
  **poor** reading after a gap is a non-poor→poor crossing: it is held (quality
  stays `None`) for the full window, so a sensor flapping between poor and
  unavailable cannot spam `poor_signal`/`signal_ok`. Only a device's very first
  reading (e.g. after startup) commits poor instantly.

The gate sits at the single commit point, so **display tier, the poor recorded
count, and both edge events all move off the same `signal_quality`** — they
cannot diverge. The cost is a `SIGNAL_DEBOUNCE_SECONDS` (default 60 s) lag
before a *genuine* transition commits. This mirrors the offline cooldown,
where an event fires only once the entity is still offline after the window —
a debounced edge is intended behavior, not a dropped one.

**Edge events** — tracked via `device.prev_signal_poor`, with
`signal_poor = (signal_quality == "poor")`:

- `poor_signal` fires on the poor edge (`signal_poor AND NOT was_poor`).
- `signal_ok` fires on the ok edge (`NOT signal_poor AND was_poor`).

Only **poor ↔ non-poor** transitions fire; moving between "ok" and "good" fires
nothing. Because `signal_quality` is debounce-gated (above), the edge is
evaluated on the **committed** tier — a crossing fires once, on the poll it
commits, not on the first swing that proposes it.

Network types and their `good` / `ok` thresholds (from
`SIGNAL_NETWORK_TYPES` in `const.py`). `higher_is_better` is `False` for dBm
scales (a reading `>= good` is green) and `True` for LQI / percentage scales:

| Network type | Unit | good | ok | higher_is_better |
|---|---|---|---|---|
| 5G | dBm | −80 | −100 | no |
| Bluetooth | dBm | −70 | −85 | no |
| Generic/RSSI | dBm | −60 | −80 | no |
| LoRaWAN | dBm | −100 | −115 | no |
| LTE/4G | dBm | −80 | −90 | no |
| Percentage | % | 70 | 40 | **yes** |
| Thread | dBm | −70 | −85 | no |
| Wi-Fi | dBm | −67 | −80 | no |
| Zigbee (LQI) | LQI | 201 | 51 | **yes** |
| Zigbee (RSSI/dBm) | dBm | −70 | −85 | no |
| Z-Wave | dBm | −70 | −85 | no |

Default is **Generic/RSSI**.

---

## 7. Degraded vs offline

```
device.is_degraded = (NOT device.is_offline) AND (battery_low OR is_stale)
```

An entity is **degraded** only while it is **not** offline — offline supersedes
degraded. A low-battery or stale entity that then goes offline is reported as
offline, not degraded.

Poor signal is **not** part of `is_degraded`, even though it too is an opt-in
axis (so is stale — opt-in is not the reason). `is_degraded` captures the
entity's **own** health: its power dying (`battery_low`) or its data frozen
(`is_stale`). Poor signal is a property of the **link** between Home Assistant
and the device, not the device's own condition — a healthy sensor behind a weak
repeater still reports fine. It's surfaced on its own axis (`poor_signal` /
`signal_ok`) instead.

---

## 8. Device names & collapse

Two per-group display settings change how a group's entities are grouped into
**rows** — the unit a sensor counts and lists.

- **Use device names** (off by default). Off: each row is labelled by the
  entity's own name. On: rows are labelled by the entity's **device** name
  (from HA's device registry). Pure labelling — it does not merge anything on
  its own.
- **Collapse devices** (off by default; requires *use device names* on — it is
  a no-op without it). On: entities that belong to the **same device** fold into
  **one row**. A door sensor and its battery sensor on one physical device show
  as a single row, counted once, instead of two.

**What "same device" means.** Collapse buckets entities by device, then merges
within a bucket by **source compatibility**: two entities share a row when their
(battery sensor, signal sensor) pairs do not conflict — equal on an axis, or one
side unset (unset = "don't care", merges). Two **distinct** concrete sensors on
the same axis (e.g. two different battery sensors on one device) stay separate
rows. A live reading drifting (−70 → −71 dBm) never reshuffles rows — only the
mapped *sensor*, not its value, decides identity.

**Counts follow rows.** Each axis count (offline, stale, low_battery,
poor_signal) counts rows, so with collapse on, one physical device with a low
battery is **one** low_battery — not one per entity on it.

**Lists stay current even when counts don't move.** The Group Summary's entity
lists (`offline_entities`, `low_battery_entities`, `stale_entities`,
`poor_signal_entities`, …), display names and row map are unrecorded, but any
change to them still publishes a new state — e.g. one device's battery recovering
as another's drops in the same refresh keeps `low_battery` at 1 but moves the
list. Drifting readings (`battery_levels`, `signal_levels`, `last_seen`) and
`ok_signal_entities` (the good/ok edge has no hysteresis) do not trigger a write
on their own; they refresh with the next write.

---

## 9. Combined groups

A **combined group** aggregates several individual groups into one entry. It
fires **all eight events** — the same set an individual group fires (offline,
recovered, low_battery, battery_ok, stale, stale_recovered, poor_signal,
signal_ok). An automation written for an individual group works the same way
on a combined group for essential entities; only the `entry_id` it matches on
differs. A transition is **not** relayed when no owning group monitors the
entity as essential (after the per-group override) and unsuppressed.

- **Relayed, not re-derived.** The combined group does not re-compute edges. It
  listens on the bus for the eight events, and whenever a **member** individual
  group fires one, it re-fires that same event under the **combined entry's own**
  `entry_id` (and `group` name). The relay runs in the
  `CombinedGroupSensor` (`{entry_id}_combined_summary`), off the sensor's
  state path — it fires only when a member already fired, and only for entities
  that are essential (after override) and unsuppressed in at least one owning
  group, so it adds no event volume.
- **Per-entity fields pass straight through.** `offline_since`,
  `downtime_seconds`, `battery_level`, `stale_since`, `signal_level`,
  `signal_quality` — whatever the member coordinator stamped on the child event
  is copied verbatim onto the relayed event. No rollup, no loss.
- **Fleet-aggregate fields are restamped for the whole combined fleet.** The
  firing category's `{cat}_count` / `{cat}_entities` are recomputed across **all**
  member groups at fire time — **device-collapsed, non-suppressed, essential
  only** (the same filter the combined counts use). So `offline_count` on a
  relayed offline event is the combined fleet's offline count, not the member
  group's.
  - *Caveat — relayed `low_battery_count` is not offline-gated.* The relayed
    `{cat}_count` follows the raw category set (essential, non-suppressed,
    device-collapsed). The `combined_summary` **`low_battery` attribute** is
    additionally offline-gated — a low+offline entity counts as offline there,
    not low_battery (no double-count; EC5/EC8). So on a `low_battery` event the
    relayed `low_battery_count` can exceed the `combined_summary.low_battery`
    attribute by the number of entities that are both low and offline.
- **A shared entity relays once per edge.** When an entity is in several member
  groups, each member fires its own event, at its own time (cooldown, startup
  grace and thresholds are per group). The combined group follows its **own
  row** for the entity — the same row its counts use: it relays the going-bad
  event once that row goes bad and the recovery once it is good again, dropping
  the rest, so a relayed event's count always includes (or no longer includes)
  the entity. When the members' settings for the entity match, the row is one
  member's view (an unsuppressed member wins over a suppressed one; otherwise
  the first member listed), so another member confirming earlier (e.g. shorter
  cooldown) is not relayed. With differing settings each member has its own row
  and the first one to go bad is relayed. Only members that monitor the entity
  as essential and unsuppressed count. The relay follows events, not the row itself: if the row's state changes
  without any member event (e.g. suppressing the entity in the member group whose
  state the row shows, which hands the row to another member), the combined count
  moves but no event is relayed; the combined sensors always show the right value.
- The payload `entity_id` is the bare entity_id of the entity that transitioned,
  copied unchanged from the member event (never the internal `row_key`). With
  device collapse on (the owning group has both *use device names* and *collapse
  devices* on), `{cat}_entities` lists one matching member per device (the first
  matching member), so the transitioning entity may not appear in it; match by
  device, not by `entity_id in {cat}_entities`.

**Live member tracking.** Combined entities are push-updated by their member
groups' coordinators — they are not polled. Editing a member group's options
reloads it with a new coordinator; the combined entities re-subscribe to it
immediately (and release the old one), and show `unavailable` once **every**
member group is unloaded. The summary's entity lists and display names
republish on every transition or rename even when every count stays flat (one
entity recovering as another goes offline), and so does the per-member
`groups` breakdown when only one member changes (e.g. a shared entity
suppressed in one member group). (Before 0.8.3 the combined `any_offline` binary sensor
froze after its members were reloaded, and combined sensors were polled every
30 s, which wrote a recorder row whenever an unrecorded attribute such as
`signal_levels` moved.)

**Extra payload key.** Combined payloads carry **`source_groups`** — the sorted
list of owning individual-group names for that entity — which the per-group
events do **not** have. Beyond `entity_id` / `group` / `entry_id` /
`source_groups`, each relayed event carries exactly the per-entity and
`{cat}_count` / `{cat}_entities` fields its individual-group counterpart carries
(see the §2 table).

`offline_since` / `downtime_seconds` / `battery_level` / `stale_since` /
`signal_level` may be `null` if the member coordinator did not record the
underlying value — a combined event still fires with the field null rather than
being dropped. Guard before `as_datetime()`.

**Double-fire.** A combined group fires its own events *and* each constituent
individual group fires its own. To react only to the combined view, scope on the
combined entry's `entry_id` (the named-trigger **Group** picker, or a
`config_entry_id` on the trigger) or on the combined group name.

**Collapse across member groups.** A combined group has no collapse setting of
its own — it inherits each member group's. A device folds to **one combined
row** only when **every** member group that monitors it has collapse on *and* their battery/signal mappings for it are compatible. If any owning member
group has collapse off, that group's view of the device stays its **own row**,
and the device is counted once per surviving row.

So the same physical device monitored by two member groups appears as:

- **both groups collapse on, compatible mappings** → one row, counted once;
- **both on but mappings conflict** (e.g. two different battery sensors) → one
  row per distinct mapping;
- **either group collapse off** → that group keeps a separate row — a device in
  an Alpha (collapse on) and a Beta (collapse off) is two rows, so e.g. one low
  battery on it counts **2** in the combined summary.

The combined count mirrors each member group's own collapse choice rather than
imposing one — a member group that opted out of collapse shows the same
un-collapsed rows inside combined that it shows on its own summary.

**Compatible mappings.** Two member groups' mappings for one device are
*compatible* when, on each axis (battery sensor, signal sensor) independently,
they name the **same** sensor **or** at least one leaves that axis **unset**.
An unset axis is a wildcard — it merges with anything, so a group that maps only
the battery and a group that maps battery + signal still fold to one row (the
merged row takes the concrete sensor from whichever group set it). They conflict
only when both name a **different concrete** sensor on the same axis — e.g. two
distinct battery sensors on the device — which keeps them as separate rows so
neither reading is hidden.

## 10. Availability windows & bucket retention

Source of truth: `custom_components/entity_availability/storage.py`
(`AvailabilityStorage`) + the save/load wiring in `coordinator.py`.

**Windows.** Availability is reported per selected window as a percentage, backed
by 5-minute buckets of online seconds. Selectable windows: `today`, `24h`, `3d`,
`5d`, `7d` (default selection `today` + `7d`). Each selected window creates one
`sensor.*_availability_<window>`; selecting none creates no availability sensor.
While an entity is suppressed no buckets are written for it, so that stretch is
left out of the percentage (neither online nor offline); MTBF/MTTR exclude it
too (§11). Downtime recorded before the suppression is not removed. Buckets are
5-minute slots, so the two slots where a suppression starts and ends are partly
suppressed: each takes the state observed at that edge. At suppression start the
rest of the slot is credited online if the entity is not offline (an entity still
inside its cooldown counts as online, as everywhere on the bar); on the first
refresh after suppression ends (unsuppress or expiry) the suppressed part of the
current slot is credited online if the entity is online or in cooldown, and left
offline if it is offline. So in normal operation a healthy device suppressed for maintenance stays
at 100 %, and an entity that is down at the edge is not credited for it. (The
start-of-suppression top-up applies only when the last refresh wrote the current
slot; after a long stall, or for an entity with no bucket yet, the start slot can
still read slightly below 100 %.)
A newly monitored entity's first bucket credits the part of its 5-minute slot
before monitoring began with the entity's first observed state, so a healthy new
entity reads 100 % from the start rather than ~10 % for its first five minutes.

**`today` is a calendar day, not a rolling 24 h.** `today` is read from **local
midnight** (HA's configured timezone, via `dt_util.start_of_local_day`, converted
to UTC for comparison against the UTC bucket grid). It is DST-safe (a fall-back
day spans 25 h, a spring-forward day 23 h). Just after local midnight the value
reflects "since midnight" — little data, so it may read briefly as a low value or
`None` until the first post-midnight bucket closes — which is the correct meaning
of a calendar day.

> **Behavior change (0.7.1):** before 0.7.1, `today` was a rolling 24 h window. It
> is now a calendar day. Users who want the old trailing-24 h behavior should tick
> the new **`24h`** window, which is exactly that rolling lookback.

**Known ceiling — sub-hour timezones.** Buckets sit on a UTC 5-minute grid. In
timezones with a sub-hour offset (e.g. +5:30, +5:45) local midnight lands
mid-bucket, so the `today` start edge can be off by up to one 5-minute bucket.
Cosmetic for a daily KPI; not worth reshaping the grid.

**Retention = the longest *selected* window.** Buckets are retained (in RAM **and**
on disk) only for the longest currently-selected window, not a fixed 7 days:

- No windows selected → **nothing persisted** (retention 0); buckets may accumulate
  in RAM between saves but prune(retention 0) runs at the top of every save and
  clears them, so they are never saved and never held across a save cycle.
- `today` only → ~24 h kept; `7d` selected → 7 days kept; etc.
- `today` reserves **25 h** of retention (not 24) so a DST fall-back day's calendar
  read is always fully covered. `today` is the only window whose read span can
  exceed its nominal hours; the others are fixed-duration lookbacks.
- A +15-minute margin (3 buckets) is added so a boundary eviction never races a
  read.
- Buckets for entities no longer monitored by the group (orphans) are dropped, not
  carried forever.

The **same** retention value governs RAM pruning, the on-disk serialization, and
the prune applied immediately after load — RAM is never trimmed tighter than the
file. Pruning runs at load and once per save (never on the per-bucket write hot
path).

**When the file is written.** Changes are marked dirty and saved at most once
per 5 minutes (`SAVE_MIN_INTERVAL`, wall clock) on the poll tick. A final save of
any unsaved change also runs on **HA stop** (written at HA's final-write stage)
and on **unload/reload** of the group — so a normal restart never rolls back a
recovery, a suppression, a statistics reset or the last buckets. (Before 0.8.3
HA stop did not trigger it: up to 5 minutes were lost on every restart.)

**Edge flags survive a restart.** The saved per-entity state includes whether the
entity was **stale** and whether its signal was **poor**, so a restart does not
re-fire `stale` / `poor_signal` for a condition that began before it (and `stale_recovered` still reports when the data went stale), and one that
ended while HA was down fires its `stale_recovered` / `signal_ok` once on the first
refresh. Stale is restored only when staleness follows the entity's last *change*
(the default); with *use last updated* the age is re-read from HA's state each
poll, so nothing is restored. A restored stale flag is held for the first minute of startup grace while the entity is still
`unavailable` (it cannot be judged yet, so it is still counted stale during that
minute) and is then re-evaluated normally. A restored poor signal waits for the
first signal reading before deciding (a sensor still `unavailable` right after boot
is not read as a recovery); if no reading arrives by the end of startup grace the
edge is dropped silently, so a later poor reading fires `poor_signal` afresh.

> **History is not recovered by widening.** Narrowing a window discards buckets
> beyond the new (shorter) retention on the next save; widening the window again
> later does **not** bring that history back — it only begins retaining the longer
> span from that point. An options edit reloads the group from the persisted file,
> so the file is the single source of truth across any window change.

---

## 11. Reliability (MTBF / MTTR)

Two **opt-in** per-group sensors (disabled by default — enable in the entity
settings): **MTBF** (mean hours of uptime between failures) and **MTTR** (mean
minutes to repair an outage). They summarize the group's physical reliability,
separate from the availability percentage.

```
completed    = offline_event_count − (1 if currently offline else 0)
MTBF (hours) = observed uptime / completed
MTTR (min)   = total booked downtime / completed
```

Both read `None` until at least one outage has fully completed (opened **and**
recovered). An in-progress outage bumps the count at OPEN but books no seconds
until recovery, so it is excluded from the divisor — a currently-open outage never
skews the mean.

**The invariant.** Every outage that is *counted* must book exactly one recovery
of a **non-negative, in-window** downtime. The rules below all serve it:

- **In-window only.** An outage's start is backdated to the cooldown start for the
  `downtime_seconds` event payload (§3), but the reliability booking is floored to
  when monitoring began — a device cannot count as down before the integration was
  watching it (e.g. an entity already dead at a fresh install).
- **Backward clock.** A downtime delta can never be negative; a backward wall-clock
  jump (NTP correction, RTC-less host) books zero, never a negative that would
  inflate MTBF or show a negative MTTR.
- **Suppressed time is excluded — from MTBF, MTTR and the availability bar
  alike.** Suppression is a maintenance window: while an entity is suppressed the
  availability bar records no buckets, and reliability stops its clock the same
  way, so the three metrics treat the same stretch of time alike (the availability
  bar works in 5-minute slots, so it can differ from MTBF/MTTR by up to a slot at
  each edge; see §10).
  - **MTTR / downtime.** Only the portion of an outage observed **outside**
    suppression is booked as downtime — the part before suppression began **and**
    any part after it ends if the device is still down. An outage can never *open*
    while suppressed: a device that goes down while suppressed opens its outage once
    suppression ends, and only the part after suppression ended is booked, even
    though its "offline since" is the moment it actually went down. Suppressing and
    unsuppressing it more than once before the outage opens books each observed
    (unsuppressed) stretch once.
  - **MTBF / uptime.** Observed uptime is *time monitored − booked downtime −
    the in-progress outage − suppressed time*. Suppressed time is kept per device as
    `total_suppressed_seconds` (persisted; files saved before 0.8.3 load as 0, so
    suppressions that already ended are not back-filled and a suppression still
    active at upgrade counts from its recorded start; cleared by `reset_statistics`) plus the live stretch while a suppression is
    active. Without this a suppressed device would keep earning "uptime", and one
    suppressed forever would show an MTBF that grows forever. A timed suppression
    is counted up to its expiry time, so one that expired while Home Assistant was
    down is booked on the first refresh after restart, up to its end time rather
    than up to the restart.
  - **Outages entirely inside suppression are not counted** — no event count and
    no downtime. Suppressing a device means "ignore this device for now", so an
    outage that starts and ends while it is suppressed is deliberately invisible to
    reliability, as it is to alerts and to the availability bar.
  - **Events are unchanged.** The device's displayed "offline since" and the
    recovery event's `downtime_seconds` stay the full physical outage; only the
    reliability counters and the availability bar exclude the suppressed interval.
  - There is no option to count suppressed time. For planned maintenance, suppress
    the entity; `reset_statistics` afterwards is no longer needed.
- **Reset while down.** `reset_statistics` forgets the past (completed outages,
  booked downtime, suppressed time, buckets) but not the present: a device offline at reset time
  carries its live outage across as post-reset outage #1. One corollary — if that
  device is also suppressed at reset time and later recovers while still suppressed,
  its (never-observed-unsuppressed) outage is dropped and MTBF/MTTR return to `None`
  until the next real outage. That is correct, not a regression: nothing was
  observed after the reset.

**Where the per-entity numbers surface.** The MTBF and MTTR sensors stay
disabled by default. The same per-entity values — `offline_events`, `mtbf_hours`,
`mttr_minutes`, plus availability % per configured window — are also published on
the always-enabled **Group Summary** sensor's `reliability` attribute (keyed by
entity id, non-essential excluded, suppressed included — identical membership to
the MTBF/MTTR sensors). This is pure exposure: the numbers come from the same
`reliability_stats()` computation, so they match the dedicated sensors exactly and
no reliability math changed. The attribute is unrecorded; only a new offline event,
a recovery, or a suppression change (not per-tick uptime drift) refreshes the live
value, so it stays current within one event without adding recorder rows. MTTR
moves only when an outage is booked (recovery), so it is always fresh after one;
MTBF and availability % drift with uptime and refresh with the next such event. The **Reliability Table card** reads it.
