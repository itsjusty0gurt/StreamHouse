# Hub profile compatibility and data integrity

Status: approved; implementation and release qualification pending. See the [decision](../decisions/0002-hub-profile-compatibility.md), [incident record](../DEVELOPMENT_STATUS.md#active-development-focus)
and the [public Alpha compatibility policy](development-policy.md). The native
hang investigation is separate. Twitch freeze, release promotion, and OBS
development remain suspended.

## Static persistence audit

Scope: durable Hub profile owners, shared storage primitives they call, and
Backup/Restore plus launch/install boundaries. This is a source audit on the
incident baseline, not a claim that every path reproduced against saved data.
Streamhouse AI-owned memory/training/reports and hosted relay storage remain
separate; changes to shared primitives must not silently change AI policy.

| Store or boundary | Finding and required treatment |
| --- | --- |
| `shared/streamhouse_runtime/json_store.py` | **Confirmed:** a generic validator failure can quarantine both primary and `.bak`; a valid backup can be automatically copied over the primary path. An incompatible backup does not prevent quarantining a rejected primary. `atomic_write_json` verifies serialization, not previous on-disk validity or that the caller loaded it, before copying the primary over `.bak`. Syntax, compatibility, referential validity, and I/O need separate outcomes. |
| Twitch activity triggers and First Message state | **Incident reproduced:** released 0.2.1-alpha and Develop both call the store v4, but the released executable does not recognize newer event types. One rejected definition hid the entire store. The current Twitch module has both an unsupported-schema reset path and an empty-on-error fallback. First Message bookkeeping is a distinct store: protect it too; semantic stream reset is not a recovery action. |
| Core, Music, and OBS triggers; routines and links | Trigger validators also depend on a separate routine snapshot; Core/Music startup and OBS module can continue with empty definitions after a load error. Routine load can normalize and write, and trigger/routine changes use ordered writes and compensating rollback. Missing links and unsupported capabilities must not trigger quarantine or save a projection of a partly loaded store. |
| Automation queues and Quick Actions | **Confirmed in source:** MainWindow calls queue `reset()` on broad load failures, and reset writes defaults. Queue assignment normalization can then affect routines. Quick Actions also uses the shared JSON boundary; protect layout and references even when target routines or providers are unavailable. |
| Core settings, module enablement, Custom Variables, Twitch commands and external commands, Channel Information | Strict-read stores share the JSON risks. Startup methods for Settings, Variables, Commands and Channel Information treat unsupported schemas as eligible for obsolete-data recovery/reset; make reset require an explicitly identified never-shipped format, not a version mismatch. Include managed-command/Channel Information paired writes and the external-command refresh path. |
| Counters: definition index and per-ID values | Both are durable stores; version rejection already has a distinct exception but downstream handling must retain it. A missing per-ID file currently permits an empty payload. Distinguish an authorized new counter from a missing established value file; block writes for the latter and protect lifetime values and definition/value ordering. |
| Viewer/stream data: chatter, user groups, sessions, activity | Startup can continue after load failures; ingestion, group migration/sync, retention and shutdown still have write paths. Validate all inputs before synchronization or pruning; a failed store must not become authoritative empty history. Verify legacy/partial parsing does not silently drop newer rows on the next save. |
| Soundboard, relay and OBS configuration | Soundboard pages may become empty and relay config may fall back to in-memory defaults on error. OBS config and relay config are paired with separately protected secrets. Disable affected writers and remote sync if authoritative config was not loaded; do not clear secrets on an empty/error projection. Include any profile-owned assets, and never move or overwrite user-selected external media as a side effect. |
| DPAPI stores: broadcaster, bot, OBS, relay | Separate current-user protected stores use atomic byte writes, not a JSON `.bak` contract. Authentication already distinguishes transient failures and explicit sign-out; preserve that ownership. Gate file replacement/clear separately from a missing, unreadable or incompatible secret. Do not add secrets to ordinary backups or logs. |
| Window/dock and Music Player preferences | Default Hub uses native QSettings; an explicit profile uses `hub-ui.ini`. Native preferences are a separate downgrade surface even if JSON moves. Preserve known values and establish a profile-private namespace without changing Streamhouse AI settings or letting invalid layouts write defaults back. |
| Automatic/manual Backup, Restore, transfer and safety archives | **Observed:** the post-incident automatic backup was a valid archive with zero Twitch definitions and unresolved links. `BackupManager` reads snapshots/contributors with missing-store defaults and rotates by age after publish. Archive integrity is not evidence of profile completeness. Protect the last healthy generation and gate selective import/restore, safety backups and retention; audit temporary staging, rollback and subsequent reload. |
| Diagnostics, support artifacts, runtime markers, and transient/external data | Logs, crash/active markers, support exports, probe/temp files and caches are not authoritative user configuration. Keep retention isolated and never apply it to quarantine or safety evidence. Hub-side adapters to AI or Music Player do not own their external data. Keep user-specified Automation files outside profile import/retention. |

## Core contract

**Preflight before any writable service.** Hub startup resolves a canonical
profile path without creating directories or write probes, then takes the
profile lock and reads a manifest and store headers before settings,
migrations, credentials, providers, recovery hooks, or backup schedulers
start. The manifest has a profile ID, storage epoch and required-reader
capability level independent of product version and individual store schema
numbers. Same-schema catalog additions that cannot round-trip on older
readers count as capability changes. A missing manifest on an existing root is
a legacy input, not a fresh profile. An unreadable or incompatible requested
profile must not fall back to a writable temporary or default profile.

**Classify before inspecting dependent data.** Owners return a typed outcome:
`new/absent`, `ready`, `supported migration required`, `incompatible`,
`corrupt`, `I/O or access unavailable`, or `cross-store inconsistent`.
Determine absence against expected membership and primary, backup, recovery
and transaction artifacts. Unknown version/type/required semantic capability
is incompatible even when the JSON parses. A missing routine link is a
dependency inconsistency, not proof of damaged bytes. Corruption is malformed
bytes or a proven invariant failure in a supported format; ambiguity protects
the original. Parsing and validation do not move, normalize, restore or save.

**Enforce a write permit, not a warning flag.** Only a genuinely new or fully
validated store generation gets a write permit, rooted in the authoritative
profile session. Bind permit checks to all save, delete, reset, repair, restore,
autosave and shutdown paths, including direct byte/QSettings writers and
remote side effects driven by incomplete state. Revalidate generation on disk
before publication and invalidate old permits on reload or external change.
An explicitly unavailable optional owner can be displayed read-only only if
its dependency closure, mutation paths and Backup contribution are blocked;
otherwise deny writable startup for the whole profile. Never expose failed
load defaults as editable data. Retain recoverable files in place during
classification; recovery is a separate explicit, validated, safety-backed
operation, not automatic deletion/replacement.

**Keep healthy backups and commit related stores together.** Validate existing
primary and backup independently. Do not promote an older snapshot over a
newer incompatible one, overwrite a healthy `.bak` with an unverified primary,
or turn a degraded export into the newest healthy backup. Initially skip
automatic archive publication and retention for any failed required component;
manual evidence export, if later provided, must be clearly non-restorable by
default and not enter healthy retention. Restore previews, validates and backs
up the complete affected dependency graph. For routine/provider writes and
other affected groups, use a durable journal or staged generation with one
publish boundary and deterministic crash recovery; a sequence of atomic
renames plus in-process rollback alone is not a transaction.

## Downgrade boundary and migration implications

A manifest, mutex, installer warning or schema bump cannot protect files from
an already shipped binary that ignores the guard and can still write the same
path. A blind schema bump is especially unsafe where that binary treats a
version mismatch as permission to reset. Recommend a **new default storage
namespace not discoverable by legacy default-path launches**, with its own
Hub Qt preferences. Treat the legacy default root as a one-time import source,
never as the current writable destination. Keep existing installers/shortcuts,
packaged and portable launches, and explicit data-root overrides in the test
matrix. Modern launchers/installers should reject unsafe downgrade or profile
selection, but are not the only protection. A legacy executable manually
pointed at the new root under the same Windows identity is outside this
guarantee; enforce that stronger boundary with a separate OS identity/access
control if required, not a promise that a marker or same-user ACL can do it.

Automatically import a supported, unambiguous legacy default profile on
first launch using a consistent snapshot and a
verified safety copy. Require the source to be idle or take the known
compatible lock and verify generation; do not assume every old binary
participates. Decode each supported public Alpha schema in isolated migration
code, preserve stable IDs and dependencies, and stage a complete destination.
Publish only after validating configuration, values, managed assets, private
preferences and DPAPI account separation. Never write plaintext or export
credentials. Design explicit ownership and retirement for any retained legacy
credentials/private data: no active dual writes, fallback, reimport, or
resurrection of sign-outs, deletions or revoked consent from older copies.
An explicit override to an existing unmarked profile identifies an input, not
permission to adopt it in place. Ambiguous or inaccessible inputs block
writable startup with a clear explanation. Failed migration leaves sources
byte-identical and no selectable partial
profile. Rollback selects a separately preserved compatible snapshot, not the
old executable over the new data. Do not incorporate incident quarantines or
overwrite the maintainer's repairs during implementation or upgrade testing.

## Independently testable implementation passes

1. **Launch boundary:** isolate the current default root and Qt preferences,
   enforce the canonical-profile mutex, preflight the manifest and recognized
   data semantics before writable startup, and explain blocked starts. Block
   existing legacy profiles until automatic migration is available; do not
   open a replacement empty default. Use a real released binary to test the
   default-path boundary and checked-in synthetic fixtures for guard tests.
2. **Fail-closed store contract:** introduce classified reads and gated writers;
   fix the shared JSON behavior, queue reset, provider-trigger load, dependent
   normalization and all startup/automatic-backup paths first. Cover the rest
   of the inventory, including bytes and Qt, before opening writable profiles.
3. **Staged forward import and group transactions:** add verified safety
   snapshots, scoped migration adapters, write-ahead recovery, and healthy
   backup/restore/retention. Retire legacy write paths after migration; no dual
   runtime or in-place downgrade.
4. **Packaged qualification:** exercise installed/portable boundaries using
   disposable profiles, with no live credentials, Twitch writes or existing
   quarantine recovery. Review release blockers separately from the hang.

### Pass 3 slices

| Slice | Scope | Independent gate |
| --- | --- | --- |
| **3A — Core recovery coordinator** | Cold-profile JSON transactions and startup recovery; no feature writers are moved yet. | Interrupted writes and replay, reader capability, profile identity, generation checks, and inert stale journals. |
| **3B — Automatic public Alpha migration** | Prove the released schema matrix, verify an idle source, convert a complete snapshot, and publish a separate profile with a one-time import record. Never alter the original source. | Real released Windows fixtures; byte-identical originals and no discoverable partial destination. |
| **3C — Paired stores, Restore, and transfer** | Route paired-store work through Core, preserve the dependency graph and recovery copies, and use restart-to-apply for Restore. Keep same-identity DPAPI data protected; portable archives exclude secrets. | Selected restore/transfer and paired-store crash tests; no old permissions, unrelated writes, or credential resurrection. |
| **3D — Combined qualification** | Run the combined fault matrix, uninterrupted full regression, and isolated package checks without using production profiles. | Installer and portable scenarios, released binary boundaries, archive retention, and Windows storage durability qualification. |

### Pass 3B released input matrix

The four Windows installers published on the [Hub Releases page](https://github.com/itsjusty0gurt/StreamHouse/releases)
were verified against the published SHA-256 digests. The actual embedded Hub
executables were extracted without installing. Their bundled serializers and
backup writers ran in disposable subprocesses using isolated native settings;
the legacy GUI and provider clients were never started.

| Shipped Alpha | Core/Automation evidence | Chatter history and group boundary | Additional published owners |
| --- | --- | --- | --- |
| `0.1.0` (tag `v0.1.0-alpha`) | Routines v5, Core triggers v2, queues v1, Variables v3 | Chatter v8, with inline manual groups | No Music triggers, user group store, Quick Actions or module enablement |
| `0.2.0-alpha` | Same | Chatter v9 with separate user groups v1; v8 reader present | Music triggers v1 |
| `0.2.1-alpha` | Same | Same | Same |
| `0.3.0-alpha` | Same | Same | Quick Actions v2 (v1 reader present); module enablement v1 |

All four also contain settings v4, Twitch triggers v4, First Message v2,
commands v6, and Counter index and values v2. A matching number is not by
itself proof of compatibility; for example, shipped Twitch trigger catalogs
do not include later events that use the same schema header. Native Qt
preferences are separate from the profile directory in the published builds.

`ProfileMigration` adds a cold-profile activation boundary, not another
runtime reader. It accepts a complete validated candidate from a migration
builder; the original source is locked and rechecked without writing to it.
Candidates live under an internal sibling path rejected by writable startup.
A durable pending receipt names the only stage eligible for a no-replacement
same-volume Windows rename. Restart checks its contents and identity before
replay. A completed receipt checks identity rather than comparing later
legitimate edits. A missing completed destination blocks reimport. This
protects against process interruption, not independently qualified power loss.

In 0.1 Chatters, an
explicit `Viewers` assignment prevented automatic placement in `Regulars`
but did not override bot detection or live moderator, VIP and subscriber
precedence. Omitting Regulars membership once does not retain that decision:
the current group owner can re-add the membership during observation. An
ordinary custom group can keep the label but cannot affect that classification.
The approved mapping uses an editable, protected membership keyed by stable
Twitch user ID in the current v1 user group store. Bots and Twitch-role
precedence are unchanged. The shipped 0.2 migration already omitted `Viewers`; if only a
later v9 profile remains, its missing override cannot be inferred reliably.

The staged builder validates the current dependency graph, keeps the legacy
root and its archives out of active retention, preserves DPAPI ciphertext by
role, and checks the native settings projection with a fresh read. Tagged
Alpha code identifies audio as a user-selected file and Soundboard web assets
as shipped resources, not profile-managed copies; fixture audio stays at its
original path. Unknown on-disk data still blocks rather than being discarded.
On Windows, automatic startup migration runs before diagnostics or writable
services, under both the destination lock and the published legacy default
lock during preparation. It only imports the recognized legacy default into
an absent destination. The frozen first-launch qualification exercised the actual
startup path with a disposable settings namespace and stopped before UI or
provider activation. It covered all four released inputs, interruption on
both sides of directory publication, and safe refusal when a completed
destination goes missing. Unsupported or ambiguous sources remain untouched.

Historical archives from all four released writers restore through the
existing Backup path. Checksums are checked before legacy payloads are
converted; v2 Core triggers and v8 chatter assignments become current data.
No portable archive restores DPAPI credentials. Existing Restore remains
unchanged in its publication guarantees; transactional Restore is Pass 3C.

To repeat the frozen gate, build `products/hub/tests/profile_migration_packaged_entry.py`
with PyInstaller `--onedir --console --paths .`, directing `--distpath`,
`--workpath` and `--specpath` into a disposable directory. Set
`STREAMHOUSE_PACKAGED_MIGRATION_DRIVER` to that executable and
`STREAMHOUSE_RELEASED_ALPHA_EXES` to the verified release-executable fixture
root (`<version>/StreamhouseHub.exe`). Run `test_profile_migration.py` through
the repository test runner. The driver requires an explicit disposable root
marker and synthetic Windows settings namespace; it is not a development or
release build of Hub.

### Pass 4 Windows installation qualification

Keep three checks distinct: running owners extracted from published packages,
running the current portable Hub, and exercising actual Windows installations.
The first two do not qualify installer replacement, shell shortcuts, or
uninstall. `LOCALAPPDATA` and `/DIR` overrides do not isolate native QSettings,
installer registration, Start Menu changes, or Restart Manager from the host.
Run the installed matrix in a disposable Windows guest with a fresh Windows
identity, no real tokens or user data, and no production profile mounted.

For each of `0.1.0`, `0.2.0-alpha`, `0.2.1-alpha`, and `0.3.0-alpha`:

1. Restore the guest baseline and verify the public installer's published
   SHA-256. Install it and launch through its actual shortcut. Seed synthetic
   data and protected per-role credentials under the guest identity; record
   the original profile, preference and backup generations without recording
   secret values. Do not authenticate or send provider traffic.
2. Build the candidate in that guest from the qualification commit using the
   release packaging mode (no development display marker) and the existing
   installer definition, without publishing it. Upgrade the installed copy
   and launch from the registered shortcut. Confirm automatic import into
   the separate default namespace, original profile preservation, stable
   links and observed behavior, private preferences, and same-identity
   credential restoration. Repeat launch; neither the import nor any deleted
   or signed-out legacy state should recur.
3. Test an ordinary legacy portable launch and an actual downgrade install
   as separate guest snapshot branches. Verify which executable the shortcut
   starts and which data and preference paths it touches. After a synthetic
   legacy write, compare the migrated profile and its backups byte-for-byte.
   Reinstall the candidate and verify it reopens the same profile. Record
   whether downgrade is refused or permitted with legacy-only access; do
   not infer executable replacement rules from namespace isolation.
4. Verify uninstall and subsequent reinstall preserve both profile roots.
   Separately interrupt first-launch publication and confirm a restart either
   completes the anchored import or blocks with evidence intact. Forced
   process interruption does not qualify physical power-loss durability.

Do not point an old executable at the new profile and count that as a safe
downgrade. An old same-user binary deliberately redirected by an explicit root
override is outside the namespace guarantee. Same-user DPAPI continuity is
not a guarantee of moving credentials to another Windows user or machine.

### Recovery evidence retention and cleanup contract

- **Pending:** retain the exact anchored journal or migration candidate and its
  decision record until recovery completes. If validation fails, preserve them
  and block startup; age, failed validation, and apparent file duplication are
  not grounds for deletion. Never rebuild a pending stage from the legacy root.
- **Completed:** after verifying the published data and atomically recording
  completion, retain only the opaque profile/operation identity and completion
  state needed for replay prevention. In particular, retain the migration
  receipt even if the destination disappears; do not keep private before/after
  images, credential fingerprints, or a second staged profile as history.
  Cleanup may remove the exact inactive payload after verifying its identity
  and retired authorization while holding the canonical lock. If cleanup is
  interrupted, restart rechecks the same authority before resuming it.
- **Abandoned preparation:** establish a verifiable, scoped ownership marker
  before writing private staged data. With the canonical lock held, remove
  only coordinator-owned work proven never to have been anchored, following
  no links and never using age/name as sole proof. Unknown, redirected, or
  malformed evidence is not deleted automatically. A cleanup failure is a
  sanitized diagnostic, not consent to erase unrelated data or reuse a stage.
- **Outside the policy:** original legacy profiles, user-selected files,
  quarantines, and verified recovery backups are not temporary transaction
  payloads and must never be pruned by either coordinator. Portable backups
  and support bundles continue to exclude runtime recovery evidence. Before
  connecting ordinary runtime writers, test interruption during cleanup and
  ensure privacy deletion cannot leave replayable or unnecessary private copies.
- **Legacy import:** recognized Twitch quarantine filenames, legacy v8 chatter
  safety snapshots, and exact diagnostic session markers can remain in the
  unchanged legacy root without entering the new profile. Recovery artifacts
  never replace active stores or supply trigger definitions or routine links.
  Where an artifact refers to a store, its primary must be present and pass
  normal staged validation. Unrecognized files still block automatic import.
- **Legacy preferences:** preserve settings unique to either the legacy profile
  INI or Windows registry. Equal values merge automatically, treating equivalent
  native and INI representations of known Hub settings as equal. If values
  disagree, writable startup stops before activation and explains the explicit
  one-time choice: launch with `--legacy-preference-source=profile` or
  `--legacy-preference-source=windows` to use that source for conflicts only.
  Both inputs must validate, and neither is modified. The verified merged result
  is written only to the staged new profile. A completed migration does not
  reapply the choice on later starts.

Migration publishes an ownership marker before stage creation. Transaction
writers publish one before writing a named preparation file. Cleanup removes
the marker last so a partial cleanup can resume. Existing unmarked and
unverifiable evidence is retained; a verified pending 3A journal can receive
an ownership marker only while its anchor still authorizes it.

### Pass 3A protocol

See [ADR 0004](../decisions/0004-durable-profile-transactions.md) for the
accepted journal and publication decision.

Hub Core runs recovery under the canonical profile lock, on its owning
thread, before normal validation of live stores or binding writers. The
coordinator accepts registered JSON primaries with expected byte fingerprints.
It validates the complete proposed JSON state with existing store validators
and verifies private stores in place. The immutable journal records the
before and after images, unchanged JSON and recovery-copy fingerprints, the
profile identity, and the preceding transaction ID. It contains no DPAPI or
Qt preference copies and is not part of a portable backup or support bundle.
Existing recovery copies are read and guarded; 3A cannot overwrite them.

The profile manifest supplies the commit decision. It first anchors the
journal ID and digest, the resulting inventory, and the new required
`profile-transactions-v1` reader capability in one replacement. Before that
replacement no live store changes. Recovery checks the entire generation and
journal before applying changes; each target must match its exact before or
after image. Already-applied changes are skipped. After validating the
result, Core replaces the manifest again to record completion and remove the
pending pointer. Unreferenced journals, including completed ones, are never
replayed. Missing or untrusted evidence blocks writable startup and archive
creation rather than guessing a recovery. Pass 2 rejects the new capability;
profiles that have not begun transactions do not acquire it.

Process interruption is tested separately from real power-loss durability.
This protocol does not protect against deliberate rollback of both the
authoritative manifest and journal, non-cooperating writers, or storage loss.
3A does not install migration adapters, alter credentials, switch any runtime
writer, or replace the existing Restore publication path. Temporary and
retained journal evidence is not pruned by this slice.

## Regression gates

- Replay the incident with synthetic v4 files, a newer event type, original
  kind of routine links, and primary/recovery pair. Launch an actual released
  old binary normally after staged upgrade; assert every new-profile hash and
  backup remains unchanged. Check portable/shortcut paths, aliases and overrides.
- Across every store family, cover truly new, expected-but-missing, current,
  each shipped migratable format, future version, same-version unknown type,
  invalid JSON, valid stale backup, incompatible backup, I/O denial and linked
  inconsistency. Assert no write, move, delete, backup rotation, or partial
  runtime publication on failed/incompatible loads; exercise startup, edits,
  background events, refresh, shutdown and concurrent attempts.
- Inject crashes between staged data, journal and commit pointer, and inject
  disk-full, access-denied and stale generation at writes. Reopen and prove
  only a complete old or new generation is visible. Validate restore rollback,
  backup pins/retention, and exact preservation of IDs, counts and healthy
  archives. Validate DPAPI with synthetic secrets and confirm no plaintext or
  accidental account restoration after sign-out.
- Run focused and full uninterrupted regression gates, then packaged clean
  start/restart plus an upgrade/rollback matrix for all public Alpha inputs.
  Acceptance requires byte-integrity evidence, not merely log assertions or a
  successful launch. Re-run the shared package's separate AI-boundary tests.
