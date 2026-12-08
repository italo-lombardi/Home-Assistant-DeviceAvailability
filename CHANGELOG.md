# Changelog

All notable changes to this project will be documented in this file.

## [0.8.3] - Unreleased

### Fixed
- **Unsaved state is now flushed when Home Assistant stops.** Home Assistant does not unload integrations on shutdown, so the final save only ran on reload/unload; a restart could lose up to 5 minutes of changes — a recovery (re-firing `recovered` after boot and inflating MTTR), a suppression, a statistics reset, or the latest availability buckets. The group now saves any unsaved change on HA stop, matching the 0.7.1 promise that final state is flushed on shutdown.
- **Combined groups keep following their member groups after a member is edited.** Editing a member group's options reloads it with a new coordinator; combined entities stayed attached to the old one. The combined `any_offline` binary sensor froze once its members were reloaded, and every reload leaked the old coordinator. Combined entities now re-subscribe to the new coordinator immediately, release the old one, never reuse the old member's cached device map, and go `unavailable` when all members are unloaded.
- **Combined sensors no longer write recorder rows for unrecorded attribute changes.** They were polled by Home Assistant every 30 s, bypassing the write de-duplication, so each change to an unrecorded attribute (e.g. a signal level moving within the same band) wrote a new history row. They are now push-updated only, like the per-group sensors; entity lists, names and the per-member `groups` breakdown still republish when only they change.
- **Card: collapsed non-essential rows are hidden when non-essential display is off.** With device collapse on, a non-essential device's row stayed visible when the listed member was not the row's representative entity. On combined cards a suppressed non-essential entity was shown among the essential rows; the combined summary's `non_essential_entities` now includes suppressed entities, matching the per-group summary. When the same entity is non-essential in one member group and essential in another (two rows), the card now hides only the non-essential row, using the new unrecorded `non_essential_rows` attribute (row keys); previously the essential row was hidden too.
- **Combined cards show and can undo indefinite suppressions.** The combined summary's `suppressed_until` omitted entities suppressed without an end time (what the card's own suppress button does), so the card showed them as unsuppressed and could not unsuppress them. They are now listed with `null`, matching the per-group summary. Suppression on a combined card is matched by row, so suppressing an entity in one member group no longer marks that entity's row from another member group as suppressed.
- **MTTR no longer counts suppressed time for an outage that started while suppressed.** A device that went down while suppressed and was still down when suppression ended (expiry or unsuppress) had the whole outage booked as downtime, suppressed part included, so MTTR read e.g. 60 min instead of the 10 min observed after suppression. Only the observed part (any bad time before suppression began plus the time after it ended, each stretch once even across repeated suppress/unsuppress) is now booked, and MTBF while such an outage is still open no longer counts the suppressed span either, as documented since 0.8.0; `offline_since` and the recovery event's `downtime_seconds` still show the full physical outage.
- **An offline entity no longer also goes stale.** With staleness on, an entity that stayed unavailable longer than the stale threshold fired a `stale` event on top of `offline` (and a `stale_recovered` when it came back), and was counted in the `stale` event payload and the combined group's stale counts while the per-group stale sensors showed 0. Stale now applies only to reachable entities, as documented.
- **`stale_recovered` now reports when the data went stale.** Its `stale_since` carried the time of the fresh update that ended the stale period, so "stale for X min" notifications showed about 0. It now matches the `stale` event's `stale_since`, as documented.
- **Signal sensors flapping between poor and unavailable no longer spam events.** Each reading after an unavailable/unknown gap committed instantly, skipping the 60 s debounce, so a marginal link fired `poor_signal`/`signal_ok` pairs every few seconds. A poor reading after a gap now has to hold for the full 60 s like any other move into poor.
- **A newly monitored entity no longer starts at ~10 % availability.** Its first 5-minute slot counted the part before monitoring began as offline, so a healthy new entity (new group, new member, or newly labelled) read 10–12 % for its first five minutes. That lead-in is now credited with the entity's first observed state.
- **Group Summary entity lists no longer freeze when counts stay flat.** When one entity went low-battery, stale or poor-signal as another cleared in the same refresh (count unchanged), or a display name changed, the summary's unrecorded lists kept the old entity until some count moved, so the card showed the wrong device. These changes now publish, as they already did for combined groups in 0.8.3.
- **A signal reading hovering at the good/ok edge no longer rewrites the summary every refresh.** The combined summary republished each time a reading wobbled across the good/ok cutoff (that edge has no debounce), only to move the unrecorded `ok_signal_entities` list. That list now refreshes with the next real change instead.
- **Label groups follow entity renames and enable/disable.** Membership was re-resolved only when labels changed, so a renamed labelled entity stayed monitored under its old id (offline forever) and its new id was not picked up, and disabling or re-enabling one did not update the group until a restart or an unrelated label edit. Entity-id, enabled/disabled and device changes now re-resolve membership too.
- **Combined groups merge a shared entity with label groups correctly.** A label group's auto-detected signal sensor was invisible to the combined merge, so an entity shared with a classic group of identical settings was split into two rows (listed and counted twice in places). The merge now uses the label group's live signal map.
- **Turning battery monitoring off clears low-battery flags.** With `battery_threshold` set to 0, a device that was low at the time (or restored as low from storage) kept `any_low_battery` on and `low_battery_count` at 1 forever, since the flag only cleared on a numeric reading. It now clears silently on the next refresh (no `battery_ok` event).
- **MTBF is no longer stuck at 0.0 for entities suppressed before their first refresh or restored without a monitoring start.** Such an entity had no monitoring start time, so MTBF read 0.0 (and stayed 0.0 after later outages) until its statistics were reset. It now starts counting uptime from its first refresh.
- **A change made while a save is in progress is no longer lost.** The "unsaved changes" flag was cleared after the disk write, so a suppression, statistics reset or similar made during that moment was never saved if nothing else changed afterwards (including the final flush on shutdown). A failed or cancelled save now also stays marked unsaved so it is retried.
- **Editing a group's options can no longer empty it.** Clearing both entity fields and saving was accepted (the setup form rejects it), leaving a group that monitored nothing. The options form now shows "You must select at least one entity." in all 29 languages.
- **Restarts no longer re-fire `stale` and `poor_signal` for ongoing conditions.** Whether an entity was stale or had poor signal was not saved, so after every Home Assistant restart each still-stale or still-poor entity fired its event again (and a condition that ended during the downtime never fired its recovery). Both flags (and the time the data went stale) are now saved and restored.
- **The Group Summary's live MTTR refreshes when an outage recovers while suppressed.** The unrecorded `reliability` map only republished on a new offline event, so a recovery that booked downtime left the card showing the old MTTR until something else changed. A recovery (or suppression change) now publishes it.
- **Card: a hover tooltip no longer gets stuck on screen.** When a refresh removed the hovered row (e.g. the entity recovered), the browser sent no mouse-leave, so the tooltip stayed on the page until the next hover. The card now removes it after the re-render.
- **Reliability no longer books a phantom spell after a suppressed recovery.** A device that went bad, was suppressed, and recovered while suppressed kept its old cooldown start, so its next outage was back-dated to the dead spell and MTTR counted the gap. The cooldown now clears when the spell ends under suppression. Entities restored from old (pre-0.8) storage without a monitoring start also keep their observed outage time, and a restored poor-signal edge whose sensor never returns is dropped silently after startup instead of being kept forever.
- **Combined counts agree with each other.** The combined `any_offline` binary sensor listed and counted an entity offline in two member groups twice, listed every entity of a collapsed device instead of one row, and its on/off state could disagree with its own attributes for a shared entity offline in only one member group (state, attributes and `offline_count` now read the same combined rows); the combined `recently_offline`/`recently_recovered` `count` attribute counted an entity split into two rows (different member settings) twice; and the combined summary's `total_entities` counted hidden collapsed siblings. All three now match `offline_count` and the summary's own row counts.
- **Actions now work on combined groups.** Picking a combined group in the action editor's Group dropdown (suppress, suppress indefinitely, unsuppress, reset statistics) logged "Group not found" and did nothing while reporting success. Targeting a combined group by entry ID, name or slug now applies the action to every member group of the combined group (a regular group of the same name still takes precedence).
- **`any_low_battery` / `any_offline` binary sensors agree with the count sensors.** A low-battery device that went offline kept `any_low_battery` on while `low_battery_count` read 0, and with device collapse on, the binaries' `*_entities`/`*_count` attributes listed every entity on a device instead of one row. The binaries (essential and non-essential) now use the same rules and rows as their count sensors. **Behaviour change:** `any_low_battery` turns off when its only low device goes offline.
- **Card suppress buttons clear the whole row.** With device collapse on, Suppress Offline / Suppress All and the row bell suppressed only one entity of a device row (the list names a different member than the row), so the row stayed red. They now cover every entity in the row. On combined cards they target the combined group itself, so an entity shared by member groups is suppressed in all of them, low-battery-only entities are included, and Unsuppress All no longer touches groups outside the combined group.
- **Combined groups no longer drop events for entities shared between member groups.** The combined relay only accepted the event from the member group with the lowest internal ID, so when that group had not confirmed the change itself (longer cooldown, startup grace, or different battery/stale/signal thresholds), the combined `offline`, `low_battery`, `stale`, `poor_signal` events and their recoveries were silently lost. The relay now follows the combined group's own row for the entity (what its counts show): the going-bad event is relayed once when that row goes bad and the recovery once when it is good again, and the relayed count always includes the entity, and a member's recovery is never relayed without a matching going-bad event.

### Documentation
- Corrected docs that disagreed with the behaviour: individual groups fire events for non-essential entities (combined groups relay only essential ones); relayed `entity_id` is the transitioning entity (lists hold one row per device); `poor_signal`, `signal_ok`, `stale` and `stale_recovered` payloads are complete in the README and `AUTOMATION_EXAMPLES.md`; the battery-mapping fallback chain applies only to entities with no mapping row; **Suppress All** also covers low battery (card tooltip, README, `info.md`); `offline_count` attributes can exceed the recorder's 16 KB limit with roughly 85+ entities offline at once.

## [0.8.2] - 2026-12-06

### Added
- **Reliability Table card** — a companion Lovelace card (same bundle, no extra install) showing a per-entity table: **Entity | availability % per window | Events | MTBF | MTTR**, with status dots, clickable rows (more-info), tooltip/inline detail, optional per-row suppress bell and group action footer, and shared availability color thresholds. Reads a new always-on `reliability` attribute on the Group Summary sensor, so the per-entity numbers work **without enabling the diagnostic MTBF/MTTR sensors**. Optional `show_non_essential` section; MTBF/MTTR units auto-scale (min→h→d). Single groups only (combined planned).
- **`reliability` / `reliability_non_essential` attributes** on the Group Summary sensor — per-entity `{offline_events, mtbf_hours, mttr_minutes, availability}`, essential and non-essential tiers. Unrecorded; refreshes on a real outage/recovery (not every tick).

### Fixed
- **MTTR sensor no longer writes a recorder row every tick** — its `per_device` attribute is now unrecorded (matching MTBF). Affects only installs that enabled the MTTR sensor; no change to its value.

## [0.8.1] - 2026-11-30

### Performance
- **Combined group breakdown builds each member's device set once per rebuild instead of ~18 times.** The per-group breakdown in a combined group's summary attributes ran ~18 category predicates (online/offline/stale/low-battery/suppressed/poor-signal and their non-essential variants), and each predicate independently re-walked every device in the member group and re-applied the non-essential override. On a profile of a large install this combined attribute build was the integration's single largest steady-state CPU cost. The override-adjusted device set is now built once per member group per rebuild and every predicate filters that one set, cutting the non-essential-override work by ~83% and the per-rebuild time by ~72% on a synthetic worst-case (combined group over 24 member groups). No behavior change: every published attribute — including the per-category entity lists, where a collapsed device with an offline member and a stale member still appears in both lists under its own matching member id — is identical.
- **Area and device-name lookups are cached per registry change.** `resolve_area_name` and the device-name part of the display-name lookup walk Home Assistant's entity/device/area registries on every call, and the same entities are resolved repeatedly across every group's sensors each update — a cost that grows with the number of monitored entities, so it is heaviest on large installs. These registry-derived results are now cached and shared across all the integration's sensors, re-resolving only when a registry edit occurs (entity/device/area update). Entity friendly names are never cached — they are read live each time — so a renamed entity still updates immediately. No behavior change; purely removes repeated registry lookups.

### Fixed
- **Deleting a member group now cleans it out of every combined group that referenced it.** Previously, removing (or deleting-and-recreating) a group left its old entry id behind in any combined group's member list forever — it could not resolve, so the combined silently skipped it but logged a "missing group" every update and kept the dead reference in storage. Combined groups now prune a member id as soon as that group is deleted, drop any member whose config entry no longer exists when the combined loads (so existing stale references self-heal on the next restart), and no longer re-save a deleted member's id when you edit the combined. Only genuinely-deleted members are removed — a group that is merely unloaded (e.g. its integration is restarting) is always kept. No change to which live groups a combined monitors.

## [0.8.0] - 2026-11-25

### Performance
- **Combined groups rebuild their device map once per update instead of once per sensor.** A combined group exposes ~15 sensors (availability, offline/stale/low-battery counts and lists, group summary, affected areas, recently offline/recovered, signal, and their non-essential variants); each used to rebuild the identical collapsed device map every 30-second tick. The collapsed map is now built once per combined group per tick and shared across that group's sensors — cutting device-map build calls by ~83% (measured: 2342 → 408 over a capture), for a modest reduction in the integration's steady-state CPU on installs with large or overlapping combined groups. No behavior change: every published sensor value is identical; the saving is pure removal of redundant recompute.

### Added
- **Label groups — monitor every entity carrying a Home Assistant label, resolved live.** A new entry type (chosen on the "Create Entry" step alongside "Monitor entities" and "Combine groups") builds its membership from one or more HA labels instead of a hand-picked entity list. Membership = every entity carrying a selected label **directly**, plus every entity of a **device** carrying it, deduped. The set re-resolves automatically within seconds as you tag or untag entities and devices — no restart, no re-save. Both the **Labels to Monitor** and the optional **Non-Essential Labels** fields accept MULTIPLE labels (an entity matches any-of); non-essential labels ADD members that are monitored but flagged non-essential, exactly like a classic group's non-essential entity field. Every existing group feature works identically (essential/non-essential split, battery threshold + auto-detection, signal/RSSI monitoring, staleness, suppression, availability windows and history, combined-group inclusion). A label group can be added to a combined group just like a static group.
  - **Per-member auto-detection.** Because the member set is dynamic, battery and signal sensors are auto-detected per member (device-registry sibling, then naming convention). You can still open the group's options at any time to review or override the battery/signal bindings for the members resolved at that moment.
  - **History on label removal.** When an entity loses the label and leaves the group, its stored availability history is pruned on the next save — the same behavior as removing an entity from a static group. Re-adding the label starts its history fresh. A transient empty resolve (registry momentarily returning nothing for a non-empty label set) is ignored and does not prune.

### Fixed
- **Duplicate availability events after reloading a group are gone.** Reloading a group entry (or an options-save, which reloads it) could leave a *second* coordinator running in the background: it kept polling on its own 30-second timer with its own copy of every device's state, so a single entity going offline-then-online fired the `entity_availability_offline` / `entity_availability_recovered` events **twice** — once from the live coordinator and once, a few seconds later, from the leaked one. Automations keyed on those events ran twice. The root cause was that the coordinator's unload cleanup never cancelled the base poll timer; it now always does, and it also closes two narrower races where a label re-resolve or a state-change burst arriving during unload could re-arm the timer after cleanup. Existing installs clear any already-leaked coordinator on the next reload or restart.
  - No change to event payloads, timing, or behavior for a group that is simply running — this only affects the unload/reload path.
- **MTBF / MTTR now compute correctly across suppression, reset, fresh installs, and clock jumps.** The reliability sensors (both opt-in, disabled by default) shared one flawed assumption: that every counted outage would later book exactly one non-negative, in-window recovery. Four cases broke it, each producing silently wrong numbers for the users who enable these sensors:
  - **An entity already offline before monitoring began** (routine on a fresh install, or after reloading the integration while a device is unavailable) booked downtime measured from when the device *actually* dropped — which could predate when the integration started watching it. The out-of-window downtime drove computed uptime negative, masking MTBF to `0.0` and inflating MTTR many-fold. The reliability booking is now floored to the moment monitoring began (the event payload's `downtime_seconds` still reports the full physical outage, unchanged).
  - **A device that recovered while suppressed** booked zero seconds yet kept its outage count — a permanent "instant repair" that dragged MTTR toward `0.0` and inflated MTBF forever. Suppressed-spanning outages now count with their real **observed** duration (the portion monitored before suppression began, and any portion after it ends); the suppressed span itself is excluded, matching the availability percentage, which also records nothing while suppressed.
  - **`reset_statistics` called while a device was offline** left the live outage's eventual recovery booking seconds against a zeroed counter, inflating MTTR once a later outage completed. The live outage now carries across the reset as post-reset outage #1.
  - **A backward wall-clock jump** (NTP correction, a host without a real-time clock) during an outage could book negative downtime, producing a negative MTTR and inflated MTBF. Downtime deltas are now floored at zero, matching the clamp the availability/bucket path already applied.
- No effect on installs that leave MTBF/MTTR disabled (the default): the computation only ever runs for an enabled sensor, and the always-on offline/recovery bookkeeping it shares is unchanged.

### Changed
- **New behavior reference sections.** `BEHAVIOR_REFERENCE.md` now documents label-group membership (live label/device resolution, prune-on-leave, per-member auto-detection) and the MTBF/MTTR formulas and rules (in-window booking, observed-only suppression, reset-carries-the-live-outage, clock-jump floor), including the one intended corollary that a reset of a down-and-suppressed device can return MTBF/MTTR to `None` until the next real outage.
- **Group availability % is now time-weighted (both static and label groups).** The group availability sensor previously averaged each member's percentage with equal weight, so adding a member — or a member with only seconds of history — swung the group number as hard as a member with days of data, and the value shifted whenever the member count changed. It now sums every member's observed online-seconds and total-seconds over the window and divides once, so a member contributes in proportion to how long it has actually been monitored: a freshly-added device fades in smoothly instead of jolting the headline number. Per-device breakdown values are unchanged. This most visibly affects label groups (where membership changes often) but applies to static groups too — adding an entity no longer distorts the average.
- **Test-only:** reworked the EC89 live smoke check (combined-summary churn-only write-dedup) to a PASS/INCONCLUSIVE canary — it no longer has a FAIL branch, because a combined-summary write cannot be soundly attributed to attribute churn over HTTP (a legitimate cross-group collapse re-aggregation advances the combined with no observable source-group change). The genuine spurious-write guard now lives in a deterministic unit test (`test_combined_attr_churn_does_not_write`) with full in-process observability and a break-the-dedup mutant. Fixes a ~1-in-7 false failure under `--all` load; no product code changed.

## [0.7.5] - 2026-11-20

### Changed
- **Lower CPU on the availability hot path.** A live profile showed the `sensor.*_availability_*` path dominating integration CPU. Three changes, all output-identical: per-entity results are computed once per update and shared between the write-dedup compare and HA's attribute read (was twice); the per-window calculation walks each device's bucket history once (was four times); and the completed-bucket total — unchanged between bucket closings (~5 min) yet re-summed every ~30 s update — is now cached per entity/window and reused until the bucket set actually changes, recomputing only the still-filling current bucket. On a 7-day window (~2000 buckets/device) this is the bulk of per-update CPU; the cache alone removes ~77% of the remaining availability-read cost. A cache miss falls back to the full scan — only ever slower, never wrong.

### Fixed
- **`reset_statistics` reflects immediately again.** The per-update availability cache is keyed on the coordinator's update generation; `reset_statistics` cleared history and pushed an update but did not advance that generation, so the sensor kept publishing the pre-reset percentage until the next ~30-second update. Reset now advances the generation before the push, so the sensors drop to their cleared state at once.

## [0.7.4] - 2026-11-13

### Changed
- **Lower CPU for combined-group summary sensors on busy installs.** Each combined-group summary sensor rebuilt its full aggregated attribute table (many per-group passes over every monitored entity) more than once on every coordinator update — once for the internal write-dedup comparison and again when Home Assistant read the attributes to store them — and it did so on every update even when nothing had changed. The heavy table is now built once per update and reused within that update, so a group that flaps or a 30-second poll no longer pays for the same aggregation two or more times. The sensor's values and attributes are byte-for-byte identical to before; only the redundant recomputation is removed.

### Fixed
- **Setup no longer does a blocking file check on the event loop.** Installing the dashboard card performed a one-off `exists()` check on the loop thread; on Home Assistant 2026.x this trips the blocking-I/O detector and logs a warning. The check now runs in the executor. No functional change.
- **Internal teardown consistency.** The combined "any offline" binary sensor now chains its parent's removal handler on unload, matching the other combined sensors. No observable effect today; prevents a silent gap if a future base class adds teardown logic.

## [0.7.3] - 2026-11-11

### Fixed
- **The "Slow storage save" warning no longer fires for a garbage-collection pause (issue #145).** After 0.7.2 a user still saw `Slow storage save: 2387ms CPU` on a modest group. The 0.7.2 rework assumed only two causes for a slow save — the integration's own code (high CPU) or a host freeze (high wall-clock, low CPU) — and measured both. It missed a third: Python's garbage collector occasionally runs a full collection of the **entire** Home Assistant process, and because that runs on the same thread it is charged to the integration as if it were our CPU. The integration's actual work in that step is about a millisecond on a normal group, so a 2–3 second reading was the collector, not the save — which is also why it was unrelated to group size and the old advice to shorten windows or monitor fewer entities did not help. The save-timing step now detects when a garbage collection completed during the measurement and does **not** raise a warning in that case; a genuinely slow save (only reachable on a very large group) still warns, and there the shorten-windows/fewer-entities advice is correct.
- **Download diagnostics now count garbage-collection-contaminated saves.** The `storage` block adds a `gc_contaminated_save_count` so that the rare case of a genuinely slow save on a very large group that also coincided with a collection — which is suppressed from the warning on purpose — still leaves a visible trace instead of vanishing.

## [0.7.2] - 2026-11-11

### Fixed
- **The "Slow storage save" warning no longer blames the integration for a host freeze.** On a busy or memory-tight host (issue #145: a user logged `on-loop 3051ms (prune+snapshot)`), the save warning fired even though the integration's own work in that step costs only a few milliseconds. The warning timed the step with a wall-clock that also counts time the whole Home Assistant event loop was frozen by the host — an OS scheduling pause, swap, or a garbage-collection pause from elsewhere — so a host stall was mislabelled as our code being slow, with misleading advice to shorten windows. The step is now timed on two clocks: the actual CPU this integration burns (the only thing that can warrant "our code is slow") and wall time. A warning fires only when the CPU cost is genuinely high (which effectively never happens — the step is a few milliseconds even at the bucket ceiling); a high *wall* time with low CPU is recorded as a host stall in diagnostics and logged at debug level, never as a warning in the integration's name.
- **Download diagnostics now separate CPU from wall time for a save.** The `storage` block reports the last save's on-loop **CPU** and **wall** milliseconds, a running **stall count**, the worst stall's wall time, and the timestamp of the most recent stall — so a recurring stall is visibly attributable to host load rather than the integration, without another round of investigation.
- **A corrupt or hand-edited availability history file no longer crashes setup.** If the stored history file is damaged (bit-rot, a truncated write, a manual edit) — an out-of-range timestamp, a non-finite value, or the wrong shape — the integration now discards the unreadable history and starts that entity fresh, instead of raising during load and dropping the integration into a setup-retry loop. Both the new compact format and the legacy format are read defensively, and an over-long history array is bounded on read.

### Changed
- **Availability history is stored in a compact format — smaller files and faster restarts for continuously-running installs.** The on-disk availability history switched from one timestamped record per 5-minute bucket to a compact per-entity layout (a shared base time plus an array of values on the fixed 5-minute grid, whole seconds stored as integers). For a Home Assistant that runs continuously this is roughly **75–90% smaller on disk** (measured on a real install; the exact figure depends on how many buckets hold a whole-second value) and faster to load at startup (timestamps are reconstructed by arithmetic instead of parsing one string per bucket). An **intermittently-run** instance (for example a development box that is not always on) stores explicit gap markers for the 5-minute slots when Home Assistant itself was down; such a file is larger than the continuous case but is bounded by the existing per-entity history cap, decodes faster (gaps are skipped), and never loses or confuses data. Those gaps come from Home Assistant being down (or an entity being suppressed) — never from slow-reporting devices: a slow RTL-SDR or MQTT sensor still records a bucket every poll. The format upgrades transparently: an existing (pre-0.7.2) history file is read by the old reader on first load and rewritten in the compact form on the next save. Rolling back to an earlier version after upgrading degrades gracefully (the old version cannot read the new file and starts that history fresh — no crash).

## [0.7.1] - 2026-11-05

### Added
- **New "24h" availability window** — a rolling 24-hour lookback, offered in the availability-windows picker but **unticked by default**. This is the behaviour `today` had before this release (see Changed); tick it if you want a trailing-24h figure alongside the calendar day. Selecting it creates a `sensor.*_availability_24h`.

### Changed
- **`today` is now a calendar day, not a rolling 24 hours.** The `today` availability window is measured from **local midnight** (your Home Assistant timezone, DST-safe), matching what the label means, instead of the previous trailing-24h window. Just after midnight the value reflects "since midnight" (little data yet, so it may read low or briefly as unknown until the first post-midnight bucket closes). Existing `sensor.*_availability_today` entities keep their entity_id and history — only the computation changes. Want the old behaviour back? Tick the new **24h** window.
- **Availability history is retained only for the longest *selected* window.** Previously the store always kept a fixed 7 days of 5-minute buckets regardless of which windows you selected — so a "today"-only group still stored (and re-serialized on every save) a full week, and a group with no windows selected still persisted 7 days despite having no availability sensor. Retention now tracks the longest selected window: `today`/`24h` keep ~a day, `7d` keeps a week, **no windows selected persists nothing**. This bounds both memory and the on-disk file, and sharply cuts the per-save serialization cost that could stall Home Assistant on large groups. Buckets for entities no longer in the group are also dropped instead of being carried forever.
- **MTBF and MTTR sensors are now disabled by default.** These two advanced reliability metrics (mean time between failures / mean outage length) are no longer added as enabled entities for a new group — they are registered disabled, keeping a fresh group's entity list focused on the core offline/battery/stale/signal/availability sensors. Enable either one from its entity settings if you want it. This only affects **newly registered** entities; existing MTBF/MTTR sensors keep whatever enabled state they already have (the entity registry remembers), so current installs are unchanged. No performance impact either way — these are lightweight pull-computed sensors.

### Fixed
- **`availability_today` no longer flashes "unknown" for a minute at local midnight.** On the first poll after midnight (specifically when midnight lands on a 5‑minute bucket boundary, e.g. a UTC‑aligned timezone), the fresh in‑progress bucket's elapsed time rounded to zero while that poll's online seconds were already recorded — so the availability % was divided by zero and the sensor returned `unknown` for ~60 s, which made the card's **Today** bar disappear until the next poll. The in‑progress denominator is now floored at the online seconds already accrued (you cannot be online for longer than has elapsed), so the figure is valid from the first poll. A genuinely‑offline device at the rollover is unaffected — it still correctly shows no value until it has data, and a real outage after midnight is never masked. The rolling **24h** window was never affected.
- **`availability_today` no longer collapses to ~0% at local midnight.** When the calendar-day window reset at midnight (and in the first few minutes after setup), the in-progress 5-minute bucket was divided by the full 300-second interval instead of the time actually elapsed in it, so a healthy device read near 0% at the start of the window and climbed ~10%/poll until the first bucket closed — a spurious daily dip. The cold-start ratio now divides by elapsed time (clamped to 100%), so the figure is correct from the first poll after midnight. Completed-bucket history is unchanged.
- **Availability %, MTBF and MTTR history tooltips no longer show a long raw float.** The availability (`%`), MTBF (`h`) and MTTR (`min`) sensors never declared a display precision, so the Home Assistant history graph rendered the unrounded stored value (e.g. `99.23529%`) on hover even though the sensor state shows one decimal. They now carry `suggested_display_precision = 1`, matching the value's own rounding, so the tooltip and more-info dialog read `99.2%`. Display-only — stored state and history are unchanged, and the new precision applies retroactively to existing history.
- **Large groups could freeze Home Assistant periodically.** On a group with many monitored entities, every save re-serialized the entire bucket history for every entity *on the event loop*, blocking it for seconds at a time (a user with ~500 entities measured ~5 s per save). Two changes fix this: (1) retention is now bounded to the selected window and oversized history is pruned on load, so there is less to serialize; and (2) the serialization itself now runs in the executor instead of on the event loop — the coordinator freezes a point-in-time snapshot of the buckets (cheap) and the expensive build happens off-loop, so a save no longer blocks Home Assistant regardless of group size. Combined with the save-frequency fix below, large installs should no longer see periodic stalls.
- **The storage JSON encode is kept off the event loop on Home Assistant 2025.12+.** Home Assistant 2025.12 added a `serialize_in_event_loop` option to its storage helper that defaults to running the JSON encode on the event loop — which, for a large bucket history, would have reintroduced a periodic stall that earlier releases had moved off-loop. The integration now opts that encode back into the executor when the running Home Assistant supports the option (detected at runtime, so nothing changes on 2025.11, the current minimum, where the encode was already off-loop). The remaining on-loop cost of a save is the integration's own snapshot/prune step, which a future compact storage format will shrink further.
- **Diagnostics now report save/refresh timing, and a slow save is logged.** A download-diagnostics now includes a `storage` block with the last save's on-loop duration (the prune + snapshot step), total duration, bucket count, and the last refresh duration — so a heavy install is visible without guesswork. If a save's on-loop portion exceeds 2 seconds a warning is logged; it is peak-gated (only a new worst re-warns) so it never floods the log. Diagnostics-only otherwise; no behaviour change.
- **Availability data now persists at most once every 5 minutes, regardless of activity.** The save interval was gated on a coordinator-update *count* (every 10 updates), but a busy group fires an update on every monitored-entity state change as well as the 30 s poll — so a chatty group saved roughly every 40 s instead of the intended ~5 min, multiplying the per-save cost. Saves are now gated on wall-clock time: at most one save per 5 minutes no matter how active the group is. Quiet groups are unaffected (they already saved about every 5 min); the final state is still flushed on shutdown/reload so nothing is lost.
- **The card now shows the 24h availability column.** The Lovelace card's window list did not include the new `24h` window, so a group with 24h selected showed no 24h availability figure. Added it (between Today and 3 Days); `CARD_VERSION` bumped to 0.7.1.

### Notes
- **Narrowing a window discards history beyond the new retention; widening later does not recover it.** Switching a group from, say, `7d` to `today` drops buckets older than the new retention on the next save; re-selecting `7d` later starts retaining a week again from that point but cannot restore what was dropped.
- **Minimum Home Assistant version unchanged (2025.11.0).**

## [0.7.0] - 2026-11-03

### Added
- **Combined groups now fire all eight events** — a combined group relayed only four of the eight availability events (`offline`, `recovered`, `low_battery`, `battery_ok`); it now relays all eight, adding `stale`, `stale_recovered`, `poor_signal`, and `signal_ok`. An automation written against an individual group's events works identically on a combined group — only the matched `entry_id` differs. Payloads carry the combined-only `source_groups` list; event volume is unchanged.
- **All eight events are named triggers** — the eight `entity_availability_*` events now appear as first-class, UI-discoverable triggers in the automation editor's Triggers tab, no hand-written `platform: event` string needed. Each forwards the raw event payload unchanged; labels localized across all 29 locales. The underlying bus events keep firing, so existing `platform: event` automations are unaffected.
- **Optional group scoping on named triggers** — each named trigger has an optional **Group** field (classic and combined groups). Blank fires for any group; pick a group and it fires only for that config entry. Additive and non-breaking — unset scoping equals global firing.
- **New-entity hint on the edit battery-mapping screen** — editing a group lists entities newly added during this edit (not yet in your saved battery mapping) by full entity_id in the step description, so you can tell them from restored saved choices. Localized across all 29 locales; omitted when no entities are new.
- **Signal quality debounces poor-boundary crossings** — a poor↔non-poor transition must persist for `SIGNAL_DEBOUNCE_SECONDS` (60s wall-clock) before `signal_quality` commits, so a sensor whose RSSI swings across the poor threshold no longer flaps the tier, the poor-signal count, or the `poor_signal`/`signal_ok` events. The gate is wall-clock, not a refresh count, so it is immune to a chatty push sensor's refresh rate. Sustained ≥60s degradation still fires; `good`↔`ok` moves commit instantly.

### Changed
- **Explicit battery mapping now takes precedence over an entity's own battery reading.** A battery sensor mapped via `battery_entity_map` now always wins, even when the entity reports its own `device_class: battery` state (previously the own reading was consulted first). Map an entity to itself to keep its own level, or to empty to skip it. `battery_source` provenance is reordered in lockstep.
- **Minimum Home Assistant version is now 2025.11.0** (`hacs.json` floor raised from 2024.1.0). The named triggers need the Trigger platform surface that landed in HA Core 2025.11; 91.6% of installs already run ≥2025.11. No other code path requires it.

### Fixed
- **Combined group counts no longer double-count a shared entity** — an entity monitored by two member groups with differing config (one maps a signal sensor, the other doesn't) rendered as two rows and every combined count over it read 2 instead of 1 (headline counts, count sensors, and `{cat}_count`/`{cat}_entities` on relayed events). All combined counts now dedup by `entity_id`; the two-row split is kept for display.

### Tests
- Unit: combined bus relay (re-fires under the combined `entry_id` with `source_groups`, nesting guard, per-entity fan-out); `async_get_triggers` exposes all 8 slugs and forwards `event.data`; explicit battery map wins over own `device_class: battery` for value and source; edit battery-mapping step lists new entities by entity_id; `_commit_signal` wall-clock debounce (blip never commits, push storm never shortcuts the clock, held ≥window fires once, reversal clears, `None` gap resets — driven with `freeze_time`).
- Smoke EC136-EC137: a combined group relays a member's `stale` and `poor_signal` under its own `entry_id` with non-empty `source_groups` and integer `{cat}_count`.
- Live-verified on HA 2026.12.0.dev0: the 8 triggers appear in the editor and the relay forwards the payload.

## [0.6.2] - 2026-10-21

### Added
- **Source group provenance in combined cards** — the combined card's entity detail (tooltip or inline) now shows a *Group* / *Groups* row naming which source group(s) each entity row came from. A new `row_groups` attribute on the combined summary sensor maps each row to its owning group(s): a device collapsed from two groups shows the union; an entity monitored by two groups with different config (split row) shows only its own group per row. Collapsed device rows (`×N`) also show the *Group* / *Groups* row — previously the group field was suppressed for any multi-member row.
- **Entity Detail & Per-Entity Suppress Toggle exposed for combined cards** — the card editor now surfaces the *Entity Detail* (tooltip/inline) selector and the *Per-Entity Suppress Toggle* for combined groups. Both were already honored by the render path but previously only configurable via hand-written YAML.
- **Show Collapse Count toggle** — a new card option `show_collapse_count` (default on) controls the `×N` badge shown next to a device-collapsed row's name. Turn it off to hide the badge on every collapsed row; collapsing itself, member lists, and aggregated status are unaffected. Applies to both classic and combined cards, and the card editor exposes it as *Show Collapse Count (×N badge)*. Existing cards are unchanged — an absent option is treated as on.

### Changed
- **Combined card: richer inline detail for collapsed rows** — an expanded collapsed row now renders a full metadata block (Device, Area, Group(s), Condition, Battery, Signal) followed by a *Members* sub-section listing each member entity's state. Member labels drop the device-name prefix (e.g. *"Balcony Luminance Motion Sensor Occupancy"* → *"Occupancy"*) when the friendly name carries it, falling back to the full name otherwise. Compact inline mode adds the Group row alongside the single Condition line.
- **Card version alignment** — `CARD_VERSION` in the card JS is kept in sync with the integration `manifest.json` version; the stale header comment version was removed in favor of the single `CARD_VERSION` source.

### Tests
- Unit: `row_groups` shared-row union, split-row isolation, collapsed-device union, write-dedup signature on membership/name change, coordinator-replacement rebuild, cache lockstep invariant, and `_unrecorded_attributes` guard.
- Smoke EC126-128: `row_groups` present and a dict; values are non-empty group-name lists keyed by representative rows; every name is a known source group name.

## [0.6.1] - 2026-10-19

### Added
- **Storage cleanup on entry deletion** — deleting a config entry now removes its `.storage/entity_availability_{entry_id}` file via `async_remove_entry`. Previously the file was left on disk indefinitely after the entry was removed.
- **Orphaned storage purge on startup** — a one-shot scan at integration load removes storage files left behind by entries deleted before v0.6.1. No user action required; runs silently on first boot after upgrade.

### Tests
- Added 6 unit tests covering `async_remove_entry` and `_async_purge_orphaned_storage` (orphan deleted, active entry untouched, missing storage dir, OSError warning, `async_setup` calls purge, `Store.async_remove` called with correct key).
- Added EC125 smoke test (isolated, `EA_SMOKE_EC=125`): creates entry, waits for storage file to exist, deletes entry, asserts file removed.

## [0.6.0] - 2026-10-14

### Added
- **Single-step combined group config with per-group NE override** — combined group creation and editing is now a single step. Each existing group appears as a dropdown with four options: *Not included* (excluded from this combined view), *Included — use group settings* (default, respects each group's own essential/non-essential entity classifications), *Included — override: Essential* (treats every entity from that group as essential in the combined view), or *Included — override: Non-Essential* (treats every entity as non-essential). At least two groups must be included. The override affects display, counting, affected-areas, and suppression behavior in the combined view only — the source group's own sensors are unchanged. Groups are listed alphabetically. Existing combined groups default to "Included — use group settings" — zero regression for existing setups.

### Fixed
- **Combined card: "Show Health Columns" toggle had no effect on the entity list** — the editor's "Show Health Columns (Bat., Stale & Signal, when active)" checkbox was wired to `show_group_health`, which controls the Groups breakdown table. The entity list's `show_entity_health` toggle was hidden for combined groups, leaving battery and signal columns in the entity list permanently visible with no way to disable them. The editor now exposes a dedicated "Show Health Columns in Entity List (Bat. & Signal, when active)" toggle for combined groups, consistent with the existing toggle for regular groups.

## [0.5.7] - 2026-10-07

### Added
- **"All Offline" binary sensors** — two new per-group binary sensors complement the existing "Any Offline" pair: `binary_sensor.*_all_offline` is ON only when **every** monitored essential entity is offline, and `binary_sensor.*_all_offline_non_essential` is ON only when every monitored non-essential entity is offline. Both are OFF on a partial outage (the all-vs-any distinction) and OFF when their tier is empty (vacuous-truth guard: 0 offline of 0 monitored is not "all offline"). Membership mirrors the matching "Any Offline" sensor (non-suppressed; essential vs non-essential tier) but iterates the **collapsed representative row set** — unlike `any_offline`, an all-of check is sensitive to the denominator size, so (as with `offline_count` / `any_stale`, the #34 class) it must count the rows the card shows, not raw device states. Each exposes `monitored_count` and `offline_count` attributes. Useful for "whole area / whole group is down" automations (e.g. power cut, hub offline) that a per-entity "any offline" alert can't distinguish. Translated into all 29 supported languages. (#113)

### Changed
- **Combined card: independent "Group List Expanded by Default"** — the editor's "Entity List Expanded by Default" toggle previously seeded both the groups table and the entities list open-state (both `_groupsExpanded` and `_entitiesExpanded` read the single `entities_expanded` config). A combined card now has a separate `groups_expanded` option (default off), surfaced in the editor as a "Group List Expanded by Default" checkbox shown only for combined groups and disabled when the groups table is hidden. The entities list continues to seed from `entities_expanded`; the groups table seeds from `groups_expanded`, so the two sections' default open/closed state is set independently.

### Tests
- **All-offline coverage** — added unit tests (`TestAllOfflineBinarySensor`, `TestNonEssentialAllOfflineBinarySensor`: all-online→off, partial→off, all-offline→on, empty→off, suppressed excluded from denominator, essential/non-essential tier isolation; `TestAllOfflineCollapseDivergence`: pins both sensors to the collapsed representative set so an offline rep with an online sibling under device collapse reads ON, guarding the #34-class divergence a revert to raw `device_states` would reintroduce) and live smoke checks (EC113/EC114 essential: all-offline turns the sensor ON then a single recovery turns it OFF; EC115/EC116 non-essential: same, plus essential `all_offline` stays OFF while only non-essential entities are down; EC117 collapse-active group: `all_offline` ON with `monitored_count == offline_count` on the collapsed denominator). (#113)

## [0.5.6] - 2026-09-29

### Fixed
- **Battery levels missing from the card after an HA restart** — every battery-powered device (zigbee, RTL-SDR, MQTT) showed no battery level after a Home Assistant restart until the group was manually reloaded. On the first coordinator poll after startup, tracked entities are still `unavailable`/`unknown` before their integrations re-poll, so the "clear stale battery on a dead device" branch added in 0.5.4 (#103) treated every restored device as bad and wiped its persisted `battery_level`. The battery block now only *retains* a fresh reading; the stale-battery clear moved to the offline-transition edge and fires **only when there is no fresh reading** (a genuinely dead device), so a device that just restarted keeps its last-known level until its sensor reports again. The clear runs on the same coordinator write as the offline count so the (unrecorded) `battery_levels` attribute is not swallowed by write-dedup. Storage restore also drops a stale battery level for any device already persisted offline, sanitizing state written by <= 0.5.5 on the first boot after upgrade. Known ceiling: if a *mapped/companion* battery sensor outlives its tracked entity and only dies later, the already-offline device keeps its last percentage until it recovers-then-goes-offline again or HA restarts (a dedup-safe clear on a quiet poll would reintroduce the write amplification this change avoids). (#111)

### Tests
- **Restart battery-retention regression coverage** — added unit tests (`test_battery_survives_restart`: a restored, not-offline device keeps its `battery_level` through a transient-unavailable first poll in the startup grace window; `test_battery_retained_when_offline_but_reading_alive`: an offline device whose sensor still reports keeps its level; `test_load_storage_clears_battery_for_restored_offline_device`: the upgrade-path restore guard) and a live smoke check (EC94: battery survives a config-entry reload). Re-scoped `test_battery_cleared_when_entity_bad` to drive the device genuinely offline before asserting the dead-device clear, and fixed the EC90 smoke assertion to poll for the key drop (it now lands on the offline-transition write, not a snapshot). (#111)

## [0.5.5] - 2026-09-29

### Fixed
- **MTBF sensor bloated the recorder database** — `per_device.mtbf_hours` grows with elapsed uptime, so the map differed on nearly every coordinator tick and each write stored a new large attributes row (181 MB on one install). `per_device` is now in `_unrecorded_attributes`; it stays available on the live state. As with the summary sensors, a change to `per_device` alone no longer triggers a write. (#108)

### Tests
- **MTBF recorder-bloat regression coverage** — added a behavioral unit test (`per_device` drift alone must not rewrite the sensor; a `total_offline_events` change must) and a live smoke check (EC93: `per_device` present on the live state but no `last_updated` write-amp sawtooth) for the #108 fix. Also documented the dual role (recorder size + write-dedup comparison) of MTBF's `_unrecorded_attributes` to match the sibling summary sensors. (#108)

## [0.5.4] - 2026-09-25

### Fixed
- **Combined card: group and entity sections collapsed together** — on a combined card showing both a Groups table and an Entities list, the two collapsible sections shared a single expand/collapse state, so toggling one chevron also toggled the other. They now track independent state (`_groupsExpanded` vs `_entitiesExpanded`), each with its own toggle handler; both still seed from the `entities_expanded` config default so default open/closed behaviour is unchanged. (#103)
- **Stale battery level shown for a dead device** — when a device's battery died, its battery sensor read `unknown`, and the coordinator's "retain last-known level" branch kept the last good reading indefinitely — so the card displayed a stale `100%` next to a row that had been offline for 23h. The last-known level is now retained only while the *tracked entity* is healthy (which still bridges single-poll `unknown` flaps from RTL-SDR/MQTT/Zigbee battery sensors that report while online); once the entity itself is in a bad state the battery level is cleared to unknown, so no misleading percentage is shown. (#103)
- **Spurious "battery recovered" event when a low battery dies** — clearing a dead device's battery level to unknown made the low-battery check evaluate false, which would have fired a `entity_availability_battery_ok` ("battery recovered") event for a device whose battery had actually just died. The low-battery flag is now frozen while the level is unknown: only a fresh numeric reading at or above the threshold clears it and emits the recovery event. (#103)
- **`any_stale` binary sensor contradicted `stale_count` / `stale_entities`** — a device that was both offline **and** stale (its staleness age kept climbing while it sat `unavailable`, especially with "count attribute updates as activity" on) flipped `binary_sensor.*_any_stale` **ON** while `sensor.*_stale_count` stayed `0` and `stale_entities` read `"None"`. The binary iterated the raw device set with no offline filter; the count/list sensors iterate the collapsed representatives **and** exclude offline devices (an offline+stale device surfaces as OFFLINE, not STALE). The binary now routes through the same collapsed, offline-excluded predicate, so `any_stale` is ON **iff** `stale_count > 0`. Automations keyed on the binary no longer fire with no identifiable stale entity. (#105)
- **Open outages skewed MTBF / MTTR** — while a device was currently offline (outage not yet recovered), MTTR read too low and MTBF too high. The offline-event count increments when an outage **opens** but total offline time is only booked at **recovery**, so an open outage inflated the divisor with no matching downtime. Reliability stats now divide by the **completed**-outage count, subtract the in-progress outage's elapsed time from uptime (so ongoing downtime is never counted as uptime), and keep MTTR to completed repairs only. A device whose only outage is still open now reports `None` (matching the documented "None until a full offline→recovery cycle" contract) instead of a misleading `MTTR = 0.0`. (#105)
- **`availability_*` rolling-window sensors wrote a recorder row every poll** — the group availability-% sensors (`today`, `3d`, `5d`, `7d`) republished on almost every coordinator poll purely from rounding jitter, with no real availability change (~7000 rows/day for the battery `today`+`3d` sensors alone). The percentage is computed over 5-minute buckets; the current **in-progress** bucket accrued online time gradually while real (elapsed) time also grew, so its ratio wobbled every poll and the rounded whole-window % crossed a 0.1 boundary each poll. The ratio is now computed from **completed buckets only** — the in-progress bucket is excluded once at least one bucket has closed — so the value changes only when a bucket completes (a real 5-minute data point) and stays stable between polls. A brand-new entity with no completed bucket yet still shows a value immediately from its in-progress bucket (a one-time startup ramp, not steady-state jitter). Trade-off: the % lags reality by up to one bucket (≤5 min); `offline_count` and the binary sensors give instant status. The write-dedup comparison is unchanged (still on the rounded value). (#105, #106)

## [0.5.3] - 2026-09-14

### Fixed
- **Recorder write amplification on the combined summary sensor (~2200 writes/day)** — the combined `combined_summary` value oscillated between adjacent counts (e.g. 133↔134) all day with no real state change. The device-collapse key was built from **live sensor values** (`battery_level`, `signal_level` rounded to an int), so a signal reading naturally drifting across a boundary (e.g. −70↔−71 dBm) changed the key every poll, reshuffled which entities merged into one device row, and nudged the summary count by one — each nudge a recorder write. Collapse now keys on the **source** (which battery/signal *sensor* an entity uses — static configuration that never oscillates), not on the value. A drifting reading can no longer move a row. Multi-sensor devices are unaffected: two entities that use **different** battery sensors still render as two rows even when they share one signal sensor. (#99)
- **Threshold-boundary flag flapping on the recorded `low_battery` / `stale` / `poor_signal` counts** — a reading resting exactly on a threshold (battery at the configured %, staleness age at the minute, signal at the poor/ok dBm) flipped the derived flag every poll, oscillating the recorded count attribute and the status colour. Each flag now has a small de-jitter dead-band: it turns **on** at the threshold but only turns **off** once the reading clears the threshold by a margin (battery 3%, staleness 1 min, signal 3 units). A stable reading on the boundary stays put. Signal de-jitter covers the **poor/ok** boundary only — the sole signal boundary feeding a recorded count; the good/ok boundary is left as-is (a good↔ok wobble is display-only, not a recorder write). (#99)
- **A flat battery (`battery_level: 0`) read as a sibling's level** — an entity reporting a genuine 0% battery attribute was skipped (0 is falsy) and its battery silently sourced from a `device_class: battery` sibling or guessed sensor, so a dead battery could display as healthy. A 0% reading is now taken as the real level (own entity), matching the source-based collapse provenance. (#99)
- **Combined groups now respect each source group's own collapse setting** — combined severity lists (`offline_entities`, `low_battery`) previously collapsed a device's entities into one row whenever the owning group had **Show device names** on, ignoring that group's **Collapse entities by device** toggle; combined recovery lists (`recently_offline`, `recently_recovered`) went the other way and *always* deduped by device id regardless of either toggle. The two paths disagreed. Both now follow the same gate a standalone group uses — **collapse active = Show device names AND Collapse entities by device** — applied per source group. A device's entities merge in the combined view only when their owning group is collapse-active; otherwise they stay separate rows, exactly as they would standalone. When the same physical device appears through two *different* collapse-active groups it still counts once, and device-less entities always stay their own row. (This corrects the doubled name a real tenant saw on a collapse-**off** smart-devices group: the group is collapse-off, so both entities are kept — but the identical device-name strings now fold to `"<name> {N}"`, see below, instead of rendering `"Name, Name"`.) (#98, #99, #100)
- **Duplicate display strings in every list sensor now fold to `"<name> {N}"`** — when two rows resolve to the same display string (two entities on a device shown by device name, two device-less entities sharing a friendly name), the list rendered the name twice (`"Balcony, Balcony"`). All list sensors — single-group and combined, severity and recovery — now group identical display strings and render `"<name>"` for one row or `"<name> {N}"` for N rows. `N` is the post-collapse row count, so it agrees with the numeric count sensors; `{N}` is a render-time marker only and never part of a device or entity name. This keeps the recorded state string stable (no more per-tick flap between orderings of a doubled name) while still surfacing that more than one entity is behind the name. (#100)
- **Event-loop starvation / high CPU on large groups with many flapping entities** — a group monitoring hundreds of entities that were rapidly changing state (e.g. many entities stuck cycling through `unavailable`/`unknown`) could saturate the event loop and drive CPU up. Each state-change event armed its *own* debounce timer, and every timer fired a full group-wide refresh, so **K** entities flapping inside one debounce window triggered **K** full O(N) scans — O(N×K), quadratic in the worst case. State changes are now coalesced behind a single group-wide trailing-edge timer: any number of events inside the 0.5s window trigger **exactly one** refresh. An event that lands while a refresh is already running schedules exactly one trailing re-run, so no update is ever dropped. The per-entity `last_changed` capture stays synchronous (unchanged across restarts), and the 30s periodic full sweep is untouched. (#97)

### Changed
- **All severity list sensors are now name-sorted** (case-insensitive, entity-id tiebreak), matching the recovery lists — `offline_entities`, `low_battery`, `stale`, and `poor_signal` (single-group and combined) previously rendered in coordinator/dict-insertion order. Severity and recovery lists within a group now share one deterministic order, and a stable set no longer produces spurious recorder writes from drifting iteration order. (#100)
- **`DeviceState` now carries `battery_source` / `signal_source`** (which sensor supplied each reading). These are computed live each refresh and are **not** persisted (recomputed on load); they drive the source-based collapse above. Battery source honours the existing provenance chain (auto-detected `device_class: battery` entity → its own id; explicit map → the mapped sensor; otherwise none/wildcard).
- **`recently_offline` / `recently_recovered` output is now name-sorted** (case-insensitive, entity-id tiebreak) instead of dict-insertion order. The joined state string and the `entities` attribute are now deterministic across reads, which also reduces spurious recorder writes when the underlying set is unchanged but its iteration order drifted. (#98)
- **Per-event `*_count` / `*_entities` payloads are now computed once per sweep** instead of once per transition, removing a second O(N×M) cost inside the update loop. Behavioral effect: when multiple entities of the same category transition in a *single* coordinator sweep, every event fired in that sweep now reports the **final** count/entity-list for that category (fully consistent) rather than the partial mid-loop value each event happened to observe. Single-transition sweeps are unchanged. (#97)

## [0.5.2] - 2026-09-08

### Added
- **Card: translated state labels in HA State tooltip** — the "HA State" tooltip row now shows a human-readable label alongside the raw HA state. Binary sensors with `device_class: problem` display "Clear (off)" / "Problem (on)"; presence sensors show "Home (home)" / "Away (not_home)"; any entity type supported by HA's built-in translations benefits automatically. Falls back to raw state on HA < 2023.6. Numeric states and states where the label equals the raw value show no redundant suffix. (#96)

## [0.5.1] - 2026-09-05

### Fixed
- **Recorder write amplification on summary sensors** — the `*_group_summary` and combined-group summary sensors called `async_write_ha_state()` on every coordinator tick even when nothing recorded actually changed. Volatile-but-unrecorded attributes (`last_seen`, `signal_levels`, `battery_levels`, `offline_since`, `suppressed_until` …) advanced each tick and defeated the write-dedup guard, producing a redundant States row per tick per sensor (one class alone had accumulated ~729k rows). The dedup comparison now uses the *recorder-stored* view of the attributes — exactly the set Home Assistant strips (`_entity_component_unrecorded_attributes | _unrecorded_attributes`) — so a sensor only writes when a recorded value truly changes. Availability history is unchanged; this only stops the duplicate no-op rows. Forward-only: existing rows purge normally at the 40-day retention. (#95)

### Changed
- **Write-dedup attribute compare is now cheap on large groups** — the per-entity maps (moved to `_unrecorded_attributes`) are no longer part of the dedup equality check, so the comparison is over a handful of scalars instead of O(members) nested dicts. (#95)

## [0.5.0] - 2026-08-26

### Fixed
- **`last_seen` attribute crash when "Count attribute updates as activity" is enabled** — groups with `staleness_use_last_updated: true` raised `AttributeError: 'DeviceState' object has no attribute 'last_updated'` on every coordinator update cycle, leaving `*_group_summary` and combined sensors stuck `unavailable`. The `last_seen` diagnostic attribute now always uses `last_changed`; the staleness calculation itself is unaffected. (#85, #86)
- **Combined groups: suppression dedup is now deterministic** — when the same entity appears in multiple source groups, the combined view previously reflected whichever group was added first. Now: unsuppressed beats suppressed; if both suppressed, the longer/indefinite expiry wins. A per-group mute no longer silences the entity in combined when another group still monitors it actively. (#88)
- **Combined card: suppression tooltip on collapsed rows** — the suppressed-until tooltip was keyed by entity_id; combined rows use row_key which may differ. Now checks row_key first. (#88)

### ⚠️ Breaking

- **"Collapse entities by device" moved from the card to the group settings.** It's now a group option (Advanced Settings / Options) instead of a card checkbox, and it requires **Show device names**. When you turn it on for a group, entities that belong to the same device are counted as one everywhere — the sensor counts, the lists, and the notification events — so the numbers finally match what the card shows. Entities only merge when they share the same device, battery level and signal — entities on the same device with different battery or signal readings stay separate.
  - Automations that react to the offline/low-battery/stale/poor-signal events will see one entry per device (not per entity) for groups that use this option.
  - Availability %, MTBF and MTTR stay per-entity and are not affected.
  - Nothing changes until you turn the option on (it's off by default).

### Added
- **"Collapse entities by device" group option** — counts several entities of the same physical device as one across all sensor values, lists and events. Needs **Show device names** on; entities not tied to a device are never merged. (#81)
- **Combined groups: smart entity dedup and auto-collapse** (#84):
  - *Smart dedup*: the same entity in multiple source groups is counted once when all groups share identical configuration. If any setting differs, each group's interpretation appears as its own row.
  - *Auto-collapse by device key*: source groups with **Show device names** automatically collapse same-device entities in the combined view — no extra toggle required.
- **Card: collapsed device row improvements** — when "Collapse entities by device" is active (#88, #89):
  - **`×N` count badge** after the device name showing how many entities are in the row
  - **Hover tooltip** shows exact online/offline split (`1 entity offline for 3h · 4 entities: Online`), hides the misleading single-entity HA State row, and shows only the device name without redundant entity count
  - **Inline detail** (non-compact): shows per-member HA state list; compact mode shows a single Condition row

### Changed
- **Combined groups** count a device once even when its entities are spread across several included groups.
- **The card** now shows the numbers the integration reports (no client-side merging).

## [0.4.1] - 2026-08-07

> These changes were inadvertently omitted from the v0.4.0 release tag and are included here as a patch release.

### Added
- **Card: `collapse_devices` config key** — when enabled, entities sharing the same HA device, display name, and battery/signal values collapse into a single row showing worst-case status. Entities with no device assignment are never collapsed. Requires **Use Device Names**. Defaults to `false`. (#79)
- **Card: `show_groups` and `show_entities` split on combined cards** — `show_groups` independently controls the groups breakdown table; `show_entities` controls only the flat entity list. Sort selection drives both. Entity list expand/collapse is now independent of the groups breakdown toggle. (#78)

### Fixed
- **Combined sensor: recorder payload reduced** — high-cardinality list attributes moved to `_unrecorded_attributes`; only scalar counts recorded. (#76)
- **Combined card: Non-Essential stats row and full entity table** — `show_non_essential_stats: true` now renders correctly on combined cards; `show_entities: true` + `entities_expanded: true` renders the full per-entity table. Merged sensor attributes aligned. (#75)

## [0.4.0] - 2026-08-05

### Added
- **Signal strength monitoring** — optional feature (disabled by default, no migration required). Enable per group in Advanced settings → Enable signal strength monitoring. A new wizard step binds a signal sensor and network type to each entity. Supported protocols: Wi-Fi, Zigbee, Z-Wave, Bluetooth, Thread, LTE/4G, 5G, LoRaWAN, Percentage (0–100%), Generic/RSSI. Thresholds are validated against real-world engineering references per protocol.
  - Auto-detects signal sensors by device class (`SIGNAL_STRENGTH`) or naming convention (`*_linkquality`, `*_signal_strength`, `*_rssi`, `*_lqi`, `*_signal`) — Z2MQTT and BLE conventions supported out of the box. Signal sensor name ending in `_linkquality` or `_lqi` auto-selects "Zigbee (LQI)" network type.
  - 4 new sensors per group: `poor_signal` (list), `poor_signal_count`, `poor_signal_non_essential`, `poor_signal_count_non_essential`
  - 1 new binary sensor per group: `any_poor_signal` (Problem class) — ON when any essential, non-suppressed entity has poor signal; `any_poor_signal_non_essential` binary sensor also added
  - 2 new bus events: `entity_availability_poor_signal` / `entity_availability_signal_ok` on quality transitions
  - Signal level and unit exposed in `group_summary` attributes (`signal_levels`, `signal_units`, `poor_signal_entities`, `signal_enabled`)
  - Card: "Poor Signal: N" stat pill (hidden when 0); entity dot turns yellow; detail view shows signal value with correct unit (dBm or %)
- **Battery mapping accepts `binary_sensor`** — devices that expose battery status as a binary sensor (e.g. `binary_sensor.device_battery_low`) can now be mapped. `on` = low (0%), `off` = ok (100%).
- **`AnyLowBatteryNonEssentialBinarySensor`** — new binary sensor; ON when any non-essential entity has low battery
- **`EVENT_STALE_RECOVERED` payload** now includes `stale_since` field (ISO timestamp)
- **`group_summary` new attributes** — `essential`, `stale`, `stale_non_essential`, `poor_signal`, `poor_signal_non_essential` count aliases; `offline_entities` list (was count-only). Eliminates boilerplate in templates.
- **Combined summary expanded attributes** — full per-entity dicts now exposed: `battery_levels`, `signal_levels`, `signal_units`, `suppressed_until`, `offline_since`, `last_seen` (first-wins merge across sub-groups); `ok_signal_entities`; `status` (`"ok"|"degraded"|"offline"`) and `status_color` (`"green"|"yellow"|"red"`) for use in automations/templates. NE list attrs: `non_essential_online`, `non_essential_offline`, `low_battery_entities_non_essential`. Top-level lists: `stale_entities`, `poor_signal_entities`, `offline_entities_non_essential`, `stale_entities_non_essential`, `poor_signal_entities_non_essential`; `groups` dict gains per-group `offline_entities`, `stale_entities`, `poor_signal_entities` and NE variants.
- **Card: combined group entity detail table** — `show_entities: true` + `entities_expanded: true` now renders the full per-entity table (battery, signal, stale, suppress state) on combined cards, matching single-group behaviour.
- **Automation examples**: new `group_summary` template section in `AUTOMATION_EXAMPLES.md`
- **Card: icon mode for stats row** — `show_stat_icons` option (default off) replaces text labels with MDI icons in the stats row
- **Card: icon mode for entity list / groups table header** — `show_table_icons` option (default off) replaces column header text with MDI icons
- **Card: `show_entity_health` toggle** — hides/shows Bat. & Signal columns in the single-group entity list (default on); mirrors `show_group_health` on combined card
- **Card: sort by signal** — `signal_asc` / `signal_desc` sort options; dBm and % normalized to a 0–100 quality score so mixed-unit groups sort correctly; nulls last
- **Card: 3-button suppress actions** — replaces Suppress All / Unsuppress All with **Suppress All** (offline + stale + poor signal, 60 min), **Suppress Offline** (offline only, 60 min), **Unsuppress All**. NE entities included when `show_non_essential_stats` is on. Available on both regular and combined groups.
- **Card: `show_groups` config key** — independently controls the groups breakdown table on combined cards (previously `show_entities` gated both). Defaults to `true`; set `false` to hide the breakdown while keeping the entity list visible.
- **Card: `collapse_devices` config key** — when enabled, entities that share the same physical HA device (same `device_id`), same display name, and identical battery/signal values are collapsed into a single row showing worst-case status. Entities with no device assignment are never collapsed. Requires **Use Device Names** on the group. Defaults to `false`.

### Changed
- Signal `signal_enabled` toggle positioned directly below `battery_threshold` in Advanced settings
- All signal sensor display uses the correct unit for the selected network type (dBm or %)
- 28 supported languages receive full translations for all new strings
- Card: `show_actions` checkbox now available for combined group cards in the editor
- **Card: combined card `show_entities` now controls only the flat entity list** — previously it gated both the groups breakdown table and the entity list; use `show_groups` to control the breakdown independently.
- **Card: editor "Sort Groups By" renamed to "Sort Groups & Entities By"** — the sort selection now drives both the groups breakdown table order and the flat entity list order on combined cards.
- **Card: entity list expand/collapse on combined cards is now independent** — the entity list section has its own expand toggle, decoupled from the groups breakdown toggle.

### Fixed
- **Battery sensor state changes now trigger live updates** — mapped battery sensors (e.g. `sensor.device_battery`) were not subscribed to HA state change events; updates no longer require waiting for the next poll cycle.
- **Combined card: Non-Essential stats row was silently omitted** — `show_non_essential_stats: true` on a combined group card now renders the NE Online/Offline/Stale/Low Battery/Poor Signal row, matching single-group behaviour.
- **Card: entity list height cap removed** — groups with >50 entities no longer have Suppress buttons overlapping the last rows
- **Card: Suppress/Unsuppress buttons move above entity list for large groups** (>50 entities)
- **Card: `Signal: OK` status removed** — healthy-signal entities show `Online` (green dot); yellow reserved for degraded only
- **Card: status sort — stale entities now sort above online**
- **Card: combined group suppress was silently failing** — suppress handlers were passing the combined entry_id as `group=` to the service; each entity is now scoped to its source group's entry_id.
- **Diagnostics: new schema** — `counts`, `entities`, and `config` sub-dicts replace flat keys
- **Card: `show_entities` guard consistent across combined and regular render paths** — both now use `!== false`, preventing `show_entities: undefined` from silently hiding the entity list.
- **Card: "Entity List Expanded by Default" editor toggle now disables when `show_entities` is `false`** — applies to both regular and combined cards.


## [0.3.14] - 2026-08-02

### Added
- **Non-Essential entity tier** — mark entities as Non-Essential per group; excluded from all KPIs (availability %, offline count, MTBF, MTTR) and alerts. Zero migration: existing groups default to all-essential.
- **9 new sensors per group**: offline/stale/low-battery count+list for non-essential tier; `any_low_battery`, `any_stale`, `any_offline_non_essential` binary sensors
- **6 new bus events**: `entity_availability_stale/stale_recovered`, `entity_availability_low_battery/battery_ok`; combined groups fire offline/recovered; all payloads include `entry_id` and `source_groups`
- **Card: Non-Essential stats row** (`show_non_essential_stats`, default off) — opt-in row for NE Online/Offline/Stale/Low Battery counts; NE entities sorted to bottom of entity list
- **Card: Stale count chip** in stats row; hidden when zero
- **Card: per-entity suppress toggle** (`show_suppress_toggle`, default off)
- **Card: combined groups table** — Total column (entities per group), conditional Bat. and Stale columns (shown only when feature is enabled and count > 0); `show_group_total` and `show_group_health` toggles to hide those columns
- **Card: combined groups NE sub-row** (`show_non_essential_stats`, default off) — opt-in `↳ Non-Essential` sub-row per group showing NE total, Online/Offline and (when feature enabled) Bat./Stale counts; `show_non_essential_stats` toggle now available for combined card in config editor
- **Combined sensor: per-group NE breakdown** — `groups` dict now includes `non_essential_online`, `non_essential_offline`, `non_essential_stale`, `non_essential_low_battery`, `battery_enabled`, `staleness_enabled` per group; `total` now excludes non-essential entities (matches Online/Offline scope)
- **Sensor: `battery_enabled` / `staleness_enabled` attrs** — group summary and combined summary sensors now expose these boolean flags so the card hides battery/stale indicators when the feature is disabled (`threshold=0`), even if stale battery levels exist in entity state

### Fixed
- Suppressing an entity no longer affects historical availability %, MTBF, or MTTR
- Stale entities with healthy battery no longer counted as low battery (explicit `is_low_battery` flag)
- Card: stale entities now trigger yellow "Degraded" header (was "All OK")
- Offline/recovered events include `offline_count` and `offline_entities`
- Combined groups deduplicate entities across member groups
- Battery mapping no longer re-populates cleared entries on edit
- Low battery flag preserved when device also goes offline
- Card: space key no longer scrolls page when entity row is focused
- Card: non-essential entity indicator icon (◌) now renders correctly when `show_non_essential_stats` is off (default) — entities appeared in list without the icon
- Card: compact render stale count now correctly reads `stale_entities` array length for regular groups (was always 0, so stale entities never triggered "Degraded" status in compact mode)
- Sensor: `stale_entities` / `stale_entities_non_essential` attributes now exclude offline entities — offline entities with old timestamps were incorrectly included, causing them to show "just now" on the card instead of their actual offline duration
- Card: Lovelace resource URL now updates on HACS upgrade without requiring a full HA restart
- **Card: "last seen" time resets to boot time after HA restart** — coordinator now seeds `last_changed` on first poll for all entities regardless of staleness config, persists it to storage, and the card hides the battery column when `battery_threshold=0`. Resolves #34.
- **Card: battery/stale columns hidden when feature disabled** — setting `battery_threshold=0` or `staleness_threshold=0` now correctly suppresses those columns in both the entity list and combined groups table, even when battery levels exist in entity state.
- Card: combined groups table — groups with feature disabled show `—` instead of `0` in Bat./Stale columns; stats row order now matches table (Low Battery before Stale); columns stay visible on narrow screens; header separator borders aligned with data rows

### Changed
- Card entity rows and combined group rows are clickable (opens more-info dialog)

### Breaking Changes
- `suppressed_until` includes indefinitely-suppressed entities as `null`. Use `entity_id in suppressed_until` to check suppression status.


## [0.3.13] - 2026-07-22

### Fixed
- **Availability sensor recorder churn** — `AvailabilitySensor.native_value` and `extra_state_attributes` truncate `now` to minute resolution before computing the rolling window cutoff. Previously, sub-second precision advancing every 30s coordinator tick caused the computed % to drift fractionally on every update; even after 1-decimal rounding, high-churn groups wrote a new distinct value every ~35s (~2,400 writes/day per `_today` sensor, 821K total over 45 days across 17 groups). With minute truncation the cutoff moves at most once per minute, capping writes at 1,440/day per sensor. No user-visible impact: the 1-decimal display precision is preserved and the ≤59s window shift is smaller than the rounding resolution. - 2026-07-20

### Fixed
- **Combined group coordinator staleness** — combined sensors now resolve source coordinators from `hass.data` at every update instead of holding references captured at setup time. Coordinators that load after the combined entry (boot-order race) are automatically subscribed on first access (`_active_coordinators` late-subscribe path). `hasattr` guard replaced with a typed class-level `_on_coordinator_update: ... | None = None` annotation so the guard is safe even if properties are called before `async_added_to_hass`.
- **Combined group config flow entry filter** — the "Groups to Include" selector in both the create and edit flows now only shows entries in `ConfigEntryState.LOADED` state, preventing partially-loaded or errored entries from appearing as valid options.
- **`strings.json` out of sync** — `strings.json` was missing the `group` step, `selector.entry_type`, and `options` data descriptions introduced in 0.3.x. Synced to match `en.json`.

### Added
- **Staleness timestamp source** — new per-group option *"Count attribute updates as activity"* (in Monitoring settings). When off (default, unchanged behavior) staleness is measured from `last_changed` — only a change in the entity's main state resets the timer. When on, staleness is measured from `last_updated`, so any update from the entity — including attribute-only changes and repeated same-value reports — counts as activity. Turn it on for devices that report frequently but rarely change value (e.g. a temperature or power sensor holding steady), which were previously flagged stale despite still reporting. Resolves #24.

### Fixed
- **Stale entities miscounted as low battery** — stale entities whose battery was *above* the configured threshold were reported as low battery (e.g. a stale entity at 50% shown as low battery with a 40% threshold). The low-battery counters and lists used "degraded and has a battery reading" as a stand-in for "low battery", but degraded means low battery **or** stale, so any stale device with a battery reading was miscounted. Low battery is now tracked with an explicit `is_low_battery` flag set only when the battery is genuinely below threshold. Degraded status, staleness, offline/cooldown, and suppression are unchanged — this only corrects the low-battery count/list. Thanks to @dimatx for the fix.
- **Card: stale entities now trigger "Degraded" status** — groups with stale entities but no offline or low-battery entities were shown as "All OK" (green). The card header now turns yellow and shows "Degraded" when `stale_count > 0`, consistent with the backend `is_degraded` flag which already included staleness.

## [0.3.12] - 2026-07-13

### Added
- **Bus events on transitions** — the coordinator now fires `entity_availability_offline` and `entity_availability_recovered` on the Home Assistant event bus when a monitored entity crosses offline/recovered (after cooldown, outside the startup grace period). Event data: `entity_id`, `group`, plus `offline_since` / `downtime_seconds`. Use these as native automation triggers instead of watching sensor attributes with templates.
- **Reliability sensors (MTBF + MTTR)** — two new diagnostic sensors per group that flag devices which keep flaking out. **Mean Time Between Failures** shows how *often* devices break (in hours); **Mean Time To Recovery** shows how *long* each outage lasts (in minutes). Together they distinguish a genuinely flaky device from one that had a single long outage at the same uptime %. Both are `EntityCategory.DIAGNOSTIC` (grouped under the device's Diagnostic section, kept off the main dashboard) with `device_class: duration`. Each exposes `total_offline_events` and its own `per_device` breakdown as attributes (the MTBF sensor lists `mtbf_hours` + `offline_events`; the MTTR sensor lists `mttr_minutes` + `offline_events`). Derived from all-time event counters (no extra storage growth, no `state_class` so they do not generate long-term statistics). Values populate once an entity has completed at least one offline→recovery cycle. Combined-group counterparts are not included in this release.
- **`reset_statistics` action** — new service to clear availability history *and* reliability counters (MTBF/MTTR, offline-event count) for an entity or an entire group. Useful after planned maintenance so a known outage does not skew the numbers. Accepts optional `entity_id` and/or `group`, matching the suppress actions.

### Changed
- **Translatable sensor names** — all sensors now use `translation_key` instead of hardcoded English names, so their display names localize with the Home Assistant UI language. Names are provided for all bundled languages (de, es, fr, it, nl, da, nb, pl, pt, sv) with English fallback. Entity IDs and unique IDs are unchanged, so existing dashboards, cards, and automations are unaffected.

### Fixed
- **Statistics bloat: group summary sensors** — `Group Summary` and `Combined Summary` sensors no longer declare `state_class: measurement`. Their value is an entity count that only changes when a group is edited, so the recorder was writing ~288 identical rows per day per group to `statistics_short_term` indefinitely. They remain valid state sensors (current count still shown); only long-term statistics generation stops. The availability-% sensors are unaffected — those are legitimate time-series statistics.
  - **Existing rows:** this stops *new* statistics from being generated but does not delete the rows already accumulated. Home Assistant surfaces a **Settings → System → Repairs** issue for the affected `sensor.*_group_summary` / `sensor.*_combined_summary` entities ("... no longer has a state class"); resolve it to purge the orphaned statistics, or use **Developer Tools → Statistics** and delete them manually.
- **Card: empty filtered list** — when `entity_filter` is `offline` or `online` and no entities match (e.g. all healthy), the card no longer renders the dangling `Entity / State / Bat.` column legend. The section header still shows the filtered count (e.g. `Problem Entities (0)`) so the active filter stays visible.
- **Combined group creation: no group pre-selected** — the "groups to include" multi-select on the Create Combined Group form no longer auto-selects the first group. The `Required` field lacked a default, so Home Assistant's frontend pre-checked the first option; it now defaults to an empty selection (the ≥2 groups validation is unchanged). The edit/options flow already behaved correctly.

## [0.3.11] - 2026-06-29

### Added
- **Area sensors** — four new sensors per group and combined group exposing which physical areas are affected by offline entities:
  - **Affected Areas Count** (`affected_areas_count`) — integer count of unique HA areas containing ≥1 offline, unsuppressed entity. Entities with no area assigned contribute under the reserved sentinel `(No Area)` so `offline_count > 0` always implies `affected_areas_count ≥ 1`.
  - **Affected Areas** (`affected_areas`) — comma-separated sorted list of area names (including `(No Area)` when unassigned entities are offline). Attributes: `areas` (list), `count`, `unassigned_entities` (entity IDs with no area assigned).
  - **Areas Recently Offline** (`affected_areas_recently_offline`) — areas where ≥1 entity went offline within the group's `recovery_window_minutes`. Attributes: `areas`, `count`, `window_minutes`.
  - **Areas Recently Recovered** (`affected_areas_recently_recovered`) — areas where ALL non-suppressed entities are back online and the most recent recovery happened within `recovery_window_minutes`. Attributes: `areas`, `count`, `window_minutes`.
  - All four sensors appear on combined groups as well, with area deduplication across source groups.
  - Area resolution: entity `area_id` → device `area_id` → `(No Area)` sentinel. The `unassigned_entities` attribute on `Affected Areas` lists entity IDs with no area for diagnostics.
  - No new configuration required — sensors appear automatically on update and reuse the group's existing `recovery_window_minutes` setting.
  - Entities are excluded if suppressed, consistent with all other sensors.

### Changed
- **Card: Affected Areas pill row** — new opt-in section in the Lovelace card. When `show_affected_areas: true` (off by default), a compact pill row appears between the stats and availability sections listing offline area names. Named areas render in red; entities with no area assigned appear as italic "Unassigned". Works identically for regular and combined groups. Toggle via the card editor "Show Affected Areas" checkbox.

## [0.3.10] - 2026-06-28

### Added
- **Combined group: Offline Count sensor** — new `Offline Count` sensor for combined groups, matching the classic group sensor composition. Reports count of unsuppressed offline devices across all included groups. Exposes `entities` and `count` attributes.

### Fixed
- **Combined group: Combined Summary** — `Combined Summary` was reporting offline count instead of total entity count, inconsistent with individual `Group Summary`. Now correctly reports total monitored entities across all included groups.

## [0.3.9] - 2026-06-28

### Added
- **Device name display** (`use_device_names`) — new toggle in Advanced Settings. When enabled, offline/recovered sensor states show the HA device name (e.g. "Entrance Smoke Detector") instead of the entity friendly name (e.g. "Smoke Detector Density"). Applies to `Offline Entities`, `Recently Offline`, `Recently Recovered`, and `Low Battery` sensors, including their combined-group counterparts. Falls back to entity friendly name for entities not linked to an HA device (helpers, template sensors, virtual entities). Opt-in, default off — existing groups are unaffected.

### Changed
- Coordinator: state-change debounce reduced from 2 s to 0.5 s. The debounce coalesces rapid same-entity event bursts before triggering a coordinator refresh; false-alarm filtering is handled separately by the cooldown setting. 0.5 s fully absorbs real protocol flap windows (Zigbee/Z-Wave/WiFi all settle within 1 s) while cutting offline-detection latency by 75 %.

## [0.3.8] - 2026-06-21

### Fixed
- Sensor: `AvailabilitySensor.extra_state_attributes['per_device']` values are now rounded to 1 decimal (matching `native_value`). Previously the per-device floats were unrounded — the rolling-window numerator grew by ~`SCAN_INTERVAL` seconds per coordinator tick, so the unrounded value drifted by tens of thousandths of a percent every tick — defeating `WriteDedupMixin` (the attribute dict comparison always saw a diff) and producing one recorder row per tick on every `*_availability_today` sensor (~2880/day each). The group-level `native_value` was already 1-decimal-rounded; this matches the attribute precision to it. Public API unchanged: state is still a 1-decimal float. Fixes v5.5 audit finding F-EA-1 (1.45M states rows over 50 days).

## [0.3.7] - 2026-06-15

### Fixed
- Combined sensor: `sensor.*_combined_summary` attributes now include an `entities` key (flat list of all monitored entity IDs across all source groups) — required for the Unsuppress All card action to work on combined group cards
- Card: `show_actions` (Suppress All / Unsuppress All buttons) now rendered for combined group cards; previously the actions block was absent regardless of config
- Card: `_getOfflineEntityIds()` now uses the combined-group entity prefix when the card is a combined group — Suppress All was silently suppressing nothing on combined cards

## [0.3.6] - 2026-06-08

### Changed
- Sensor/BinarySensor: skip `async_write_ha_state` when both the native value and `extra_state_attributes` match the previously published pair. The coordinator still ticks every 30 seconds, but unchanged sensors no longer produce redundant recorder rows. Steady-state networks should see a large drop in recorder writes for the offline-count, offline-entities, low-battery, group-summary, recently-offline, recently-recovered, any-offline binary sensor, and their combined-group counterparts. First write after startup always goes through; any change in value or attrs still publishes immediately.
- Repo layout: moved screenshot/docs PNGs from `custom_components/entity_availability/docs/` to repo-root `assets/`. HACS clones the integration package into every user's `config/custom_components/` — non-runtime images now stay out of user installs.

### Fixed
- Sensor: include `available` in the dedup key and reset the cached pair on `async_will_remove_from_hass`, so availability flips and entity removal/re-add cycles always publish a fresh state.

## [0.3.5] - 2026-06-01

### Fixed
- Sensor/BinarySensor: group names containing forward slashes (e.g. "Motion/Presence Sensors") no longer generate invalid entity IDs — all non-alphanumeric characters are now replaced with underscores when building the entity ID slug. This fixes HA 2027.2.0 deprecation warnings.
- Services: suppress, suppress_indefinitely, and unsuppress handlers now skip non-coordinator values in `hass.data[DOMAIN]` — prevents `AttributeError` crash when the card is installed and a service call is made
- Init: removed redundant `resources.loaded = True` assignment after `async_load()` — HA manages this flag internally

## [0.3.4] - 2026-05-31

### Fixed
- Card: low-battery entities are now correctly included in `entity_filter: offline` view. Previously the card hardcoded a `20%` threshold that diverged from the integration's configurable `battery_threshold`, causing low-battery entities to be hidden when the configured threshold differed from 20.
- Sensor: `group_summary` exposes a new `low_battery_entities` attribute (list of entity IDs flagged as degraded by the coordinator) so the card no longer needs to reconstruct the threshold check.

### Changed
- Card: section title for `entity_filter: offline` renamed from "Offline Entities" to "Problem Entities" since the filter includes offline, stale, and low-battery entities.

## [0.3.3] - 2026-05-22

### Fixed
- Coordinator: timezone-naive `state.last_changed` values are now guarded with `.replace(tzinfo=timezone.utc)` in both the staleness check and `cooldown_start` assignment — prevents comparison errors on systems where HA returns tz-naive datetimes
- Sensor: `group_summary` `online` count no longer over-reports when entities have not yet been processed by the coordinator — count now iterates over `monitored_entities` instead of `device_states.values()`
- Init: `_card_installed` flag moved from a module-level global to `hass.data[DOMAIN]` — prevents cross-instance state bleed when multiple HA instances run in the same process
- Card: `CARD_VERSION` constant corrected to `0.3.3` (was mismatched with integration version)

### Changed
- Storage: unknown availability window strings now log a warning before falling back to 24 h

### Documentation
- README sensor table now lists all four availability window sensors (`today`, `3d`, `5d`, `7d`)
- Added dashboard example screenshot section to README

## [0.3.2] - 2026-05-20

### Fixed
- Card: `entity_detail` inline/tooltip now shows `unit_of_measurement` alongside the HA state value (e.g. `85 %` instead of `85` for battery sensors)
- Coordinator: entities with `device_class: battery` now use their own state as the battery level, so mobile companion app battery sensors are correctly tracked and displayed in the card
- Coordinator: `offline_since` now reflects `state.last_changed` when the entity was already in a bad state before the coordinator first polled it — offline duration shown in the card is accurate after HA restarts

## [0.3.1] - 2026-05-19

### Added
- Card: `group_sort_by` option for combined group cards — sort the group breakdown table by `name_asc` (default), `name_desc`, or `offline_desc` (most offline first, ties broken by name)
- Card editor: **Sort Groups By** dropdown shown when a combined group is selected; replaces the entity sort controls that are not applicable to combined groups
- Debug logging across coordinator, sensor setup, and storage — enable with `logger: logs: custom_components.entity_availability: debug` in HA configuration; logs cover state transitions, cooldown/offline/recovery events, suppression changes, battery detection source, storage load/save, and availability bucket lifecycle

### Fixed
- Card: fixed iOS Companion App "configuration error" — replaced `customElements.whenDefined("ha-panel-lovelace")` (lazy-loaded, may not fire on iOS WKWebView) with a multi-element bootstrap that tries `home-assistant-main` first (always in HA's initial bundle), falling back to `ha-panel-lovelace` and `hui-view`; also tries element registration immediately if any anchor element is already defined
- Card: `html`/`nothing`/`css` are now sourced from both the constructor and prototype to handle variation across HA bundle builds
- Card editor: group dropdown was empty when the config entry was renamed to remove the "Entity Availability" prefix — sensors now register with stable `entity_availability_` prefixed entity IDs regardless of entry title, so the card can always discover them; **note:** applies to new installs only — existing installs with already-renamed entries need to delete and re-add the integration to get stable IDs

## [0.2.0] - 2026-05-07

### Added
- Card: `entity_detail` option — `"off"` / `"tooltip"` / `"inline"` (replaces `show_entity_tooltips`)
- Card: `entity_filter` option — `"all"` / `"offline"` / `"online"` to filter entity list by health status
- Card: stale entity detection — grey dot + "Stale" for entities past the staleness threshold
- Card: human-readable durations and timestamps throughout (e.g. "2 hours ago", "today at 14:30")
- Sensor: `suppressed_until`, `stale_entities`, `offline_since` added to `GroupSummarySensor` attributes
- Translations: config flow help text added for all 10 supported languages

### Changed
- Card: entity status shows single-concern label (Suppressed / Offline for X / Stale / Low Battery / Online)
- Integration: card JS served directly from component directory, no longer copied to `www/`
- Integration: stale Lovelace resource entries cleaned up automatically on startup

### Fixed
- Card: custom element missing from card picker after fresh install
- Card: JS file loaded twice causing conflicts
- Card: entity tooltips clipped by overflow hidden
- Translations: non-English files were accidentally written in English

### Migration
- `show_entity_tooltips: true` automatically maps to `entity_detail: "tooltip"` — no action needed

## [0.1.1] - 2026-05-05

### Added
- Card: configurable entity sort order via `sort_by` option (`status`, `name_asc`, `name_desc`, `battery_asc`, `battery_desc`)
- Card: sort dropdown in visual editor
- 32 new unit tests covering all sort modes and edge cases

### Fixed
- `async_request_refresh` called without `await` inside a `@callback` debounce function, causing a `RuntimeWarning` about an unawaited coroutine — now scheduled via `hass.async_create_task()`

## [0.1.0] - 2026-05-04

### Changed
- Renamed integration from "Device Availability" to "Entity Availability"
- Renamed domain from `device_availability` to `entity_availability`
- Availability tracking uses 5-minute buckets (previously hourly)
- Battery monitoring requires explicit entity mapping via config flow step
- Low Battery sensor only created when battery threshold > 0
- Removed "All OK" binary sensor (redundant with "Any Offline")
- Battery entity selector shows all sensors (not filtered by device_class)
- Battery mapping uses suggested values — user can clear selections for non-battery entities
- Low Battery and Offline Entities sensors show "None" state when no issues (not empty/unknown)
- Lovelace card completely redesigned with dashboard-style layout

### Added
- Battery entity mapping step in config flow — auto-detects and lets user confirm/override
- Support for text battery states (`low`) in addition to numeric percentages
- "Any Offline" binary sensor (Problem device class) — ON when any entity is offline
- Group Summary sensor with total_entities, online, offline, suppressed, battery_powered, low_battery, entities, battery_levels attributes
- Low Battery Count sensor — numeric count for easy automation triggers
- Options flow includes battery mapping step
- Auto-detection of battery entities via device registry and naming convention
- Suppress/unsuppress services support `group` parameter for group-level operations
- Card: status icon (mdi:check-circle / alert-circle / close-circle) colored by group health
- Card: stats row with Online / Offline / Low Battery counts
- Card: all configured availability windows shown with colored progress bars
- Card: customizable bar colors and thresholds via visual editor (keys: `high`, `mid`, `low`)
- Card: expandable entity list with legend header, battery %, sorted by severity
- Card: optional suppress/unsuppress action buttons
- Card: suppressed entities banner
- Card: visual card editor with all options configurable
- Integration icon (icon.png, icon@2x.png) for HACS display
- Monitor entity availability with configurable groups
- Track offline, degraded, and suppressed entity states
- Availability tracking with configurable time windows (today, 3d, 5d, 7d)
- Suppress/unsuppress services for temporary exclusion from monitoring
- Sensors for offline count, offline entities list, degraded entities, and availability percentage
- Configurable bad states, cooldown period, staleness threshold, and battery threshold
- Persistent storage of availability data and suppression state
- Custom Lovelace card for visualizing entity availability
