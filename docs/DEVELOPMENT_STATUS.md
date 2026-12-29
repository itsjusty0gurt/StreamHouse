# Streamhouse development status

> Current working-state handoff. Update after meaningful milestones, branch
> changes, architecture changes, or validation results. Do not use this file as
> release history; Git tags and release notes remain authoritative.

## NEW SESSION HANDOFF

1. **What Streamhouse is:** a Windows-first, local-first streaming ecosystem.
   Hub manages integrations and Automation; Streamhouse AI is a separate optional
   local-AI application; the Soundboard Extension is separately deployed.
2. **Current architecture:** Hub Core owns Automation, registries, persistence
   orchestration, and the Qt shell. Trusted bundled modules contribute actions,
   tasks, triggers, Variables, tabs, and Backup data through Core contracts.
3. **Current architecture milestone:** OBS and Twitch are accepted bundled Hub
   modules. Twitch owns its catalogs, auth/transport lifecycle, UI, Commands,
   Variables, triggers, Backup contributions, reconnect, and shutdown.
4. **0.3 release state:** feature scope is frozen for `0.3.0-alpha`. The
   module-owned Twitch and OBS integrations, Core Live workspace, native
   dockable layout, Quick Actions, Twitch Account/onboarding, and the accepted
   Automation and stability fixes are integrated on `develop`.
5. **Live workspace milestone:** Core hosts the dockable Live workspace;
   Twitch contributes Chat, Activity, Chatters, Stream Overview, and Ad Manager,
   while Core owns persisted routine-backed Quick Actions. Native docking,
   reset/persistence, and Quick Actions strip behavior are accepted.
6. **Twitch milestone:** Twitch owns its complete module lifecycle and now
   exposes a dedicated Account tab for broadcaster and optional bot setup,
   authorization, recovery, and independent disconnect controls.
7. **Release blockers:** the accepted 0.3 blockers are cleared. Current release
   preparation is limited to metadata, notes, focused validation, and packaging.
8. **0.4 scope:** Twitch Passes 1–4 and the accepted stabilization work are
   integrated. The Twitch feature freeze is suspended as of 2026-12-07
   pending the live hang and trigger data-integrity investigation. OBS
   development and release promotion remain on hold.
9. **Read next:** [master reference](STREAMHOUSE_MASTER_REFERENCE.md),
   [architecture](ARCHITECTURE.md), [0.3 foundation](architecture/hub-0.3-foundation.md),
   [implementation map](architecture/overview.md), and
   [development policy](architecture/development-policy.md).

## Snapshot

| Item | Verified value |
| --- | --- |
| Date | 2026-11-10 |
| 0.3 release-prep baseline | `develop` at `eb1bc1740a4c8352cd2226681f324e411e832565` |
| Release scope | Frozen; accepted 0.3 feature and blocker work is integrated |
| Upstream | `origin/develop` |
| Working tree at task start | clean |
| Hub development version | `0.3.0-alpha` / Windows `0.3.0.0` |
| Latest published Hub tag | `v0.2.1-alpha` at `b1c25a21ef34de8029d6216eb96c47274c2a4c58` |

## Active development focus

**2026-12-29 — Legacy profile startup, Backup/Counter, and audio fixes integrated.**
`develop` fast-forwarded from `8a6e4a3` to the tested `972d873`
implementation before this documentation-only follow-up. The uninterrupted
headless repository gate passed **2,256 tests and 596 subtests** in 16:52,
with exit code 0 and no failures, errors, skips, or native exits. The
protected-profile MainWindow test that stopped the earlier run, all four
published Alpha migration fixtures, and the Backup/Counter regression
passed. Python compilation and `git diff --check` passed. Evidence:
`.test-tmp/legacy-recovery-full-20261229-090332/`. This qualifies the
integration gate, not final 0.4 release acceptance; the historical native
crash cause remains unconfirmed.

**2026-12-29 — Startup hang traced to a Backup/Counter deadlock.**
Two live thread samples showed the GUI refreshing Variable definitions
with the Counter index lock held while waiting for guarded publication.
The automatic Backup worker held that publication guard while validating
Twitch commands, and waited for the same Counter lock via the live
Variable catalog. Local stack evidence: `.test-tmp/hub-live-gui-stack-20261229-080345/`.

A synchronized, disposable-profile regression reproduced the lock cycle
before the correction. Twitch command snapshots now validate saved
routine links and template syntax on detached stores without consulting
the live Variable catalog. Backup keeps its publication guard and
source-generation checks; live command validation is unchanged.
Regression coverage checks concurrent catalog refresh and archive
publication, and rejects missing managed routines and malformed
templates without replacing the source. This is separate from the
historical native crash. The streaming profile and installed executable
were not changed.

Focused Backup, Twitch command, Counter, and protected profile tests
passed 115 tests and 34 subtests. The attempted broader test run stopped
with native exception
`0x80000003` in the Qt WebEngine chat view constructor during
`test_main_window_registers_modules_on_a_protected_profile`. That run
did not complete and does not qualify the regression gate.

The subsequent root `dist` package is labeled **Version 0.4.0-alpha —
Backup/Counter Deadlock Fix**. It includes the migration and startup
corrections below and Variable-based paths for Play Audio File. It was
built from the working tree before committing and has no embedded source
commit. The session log verified startup completion in 4.0 seconds and
successful automatic backup publication, with no errors or traceback.
The maintainer confirmed additional restarts, representative Automation
checks, and successful playback using a Variable path. The maintainer
also reported manually replacing the unresolved trigger link surfaced by
the backup warning; the upgrade does not automatically repair links.
That packaged validation was a branch checkpoint, not release
qualification. The later integration gate is recorded above.

**2026-12-28 — Populated migrated profile startup ordering corrected.**
OBS registered its trigger catalog before Core had loaded the routine
links; Twitch's later catalog startup could not retroactively fix the OBS
registration failure. Core now loads the shared routine store before
queues and provider catalogs validate references. The protected-profile
MainWindow regression reproduced the startup exception before the fix.
The focused run passed 35 tests; four artifact-dependent cases were skipped
in that run. A populated disposable legacy profile migrated with the
explicit profile preference choice, opened the full Hub window, ran a
linked startup routine, and restarted cleanly. The legacy files and
synthetic Windows preferences were unchanged. The rebuilt root `dist`
package then opened the same populated disposable profile twice and shut
down cleanly both times. Evidence is under
`.test-tmp/populated-migration-startup-20261228-170450/`. The streaming
profile was neither accessed nor launched during the fix and validation.
The full regression and final 0.4 release qualification remain open.

**2026-12-28 — Conflicting legacy preferences blocked the next upgrade attempt.**
Disposable reproduction showed that both the legacy profile INI and the
Windows preference source were valid, but the previous migration rejected
their coexistence before activation. Migration now retains settings unique
to either source and merges equivalent shared values. Disagreeing settings
require an explicit startup choice: `--legacy-preference-source=profile`
or `--legacy-preference-source=windows`. The choice applies only to
conflicts. Both originals remain intact; only the staged new profile gets
the merged settings.

Disposable startup coverage verified blocking without a choice, both
explicit choices, preservation of both inputs, and no replay on restart.
Focused release, migration, single-instance and preference validation
passed **119 tests and 10 subtests**, including fixtures from the four
released Alpha packages. No streaming profile or production settings were
accessed for that validation. The later combined package is recorded above.

**2026-12-28 — Legacy recovery artifacts blocked first launch of the 0.4 Develop build.**
The default migration rejected a legacy profile containing Twitch quarantine
files, a v8 chatter-history safety snapshot, and a diagnostics session-marker
backup. It refused writable startup without activating a new profile. A
disposable fixture reproduced the exact error. The correction recognizes only
the known artifact paths and released Twitch quarantine filename format.
These artifacts stay byte-for-byte in the legacy root and are not imported
into the new profile. Active stores still require normal validation; missing
primaries and unknown entries still block migration. Quarantined trigger
definitions are not restored and routine links are not rewritten.

Focused migration, transaction, persistence, and release validation passed
**196 tests and 10 subtests**, with no failures or skips. This includes fixture
profiles produced by the four published Alpha packages. The uninterrupted
full suite and a new installer have not been run for this correction.

The correction is on `codex/legacy-profile-recovery-artifacts`. Final
release qualification and remaining authenticated testing stay open.

**2026-12-27 — Automation Stability Pass 2D integrated into `develop`.**
`develop` fast-forwarded from `f376aef3` to the accepted `2549b77`
implementation before this documentation-only follow-up. The fresh,
uninterrupted gate passed **2,235 tests and 593 subtests** in 24:24,
with no failures, errors, skips, or native crashes. Pytest and its diagnostic
launcher both exited 0. Python compilation and `git diff --check` passed.

The isolated **Version 0.4.0-alpha — Automation Stability Pass 2D** build
from `2549b77` passed two signed-out, offscreen launches with clean shutdown.
Startup diagnostics reported the full source commit, and both Windows version
fields remained `0.3.0-alpha`. Another 44 tests passed using modules loaded
from the packaged executable. Logs and the package receipt are under
`.test-tmp/pass2d-full-20261227-000130/`. The earlier signed-out desktop
acceptance covered the same production code. Authenticated Twitch checks and
final 0.4 release qualification remain open; the historical native crash cause
remains unconfirmed.

**2026-12-23 — Automation Stability Pass 2D started from `f376aef3`.**
An isolated baseline probe confirmed that Launch Application's process check
and launch, and Close Application's process command, all ran on the Qt GUI
thread. The first Pass 2D slice moves those operations through ADR 0003,
preserves the existing external process launcher, and separates the check
from the launch so a cancelled or retired continuation cannot start the
second operation. A process check or close command times out after 10 seconds;
a timed-out close is not retried or reported as successful. No saved tasks
or protected profile stores changed.

The second slice moves external file tasks, local target and audio path
preflight, and Python Script process startup and cleanup off the GUI thread.
File operations resolved within the active profile stay with the existing
owner behind the publication barrier. Qt desktop and playback objects stay on
their owner. Script output still reaches Automation through the existing
validated bridge; cancellation of an awaited child does not roll back any
side effects it already produced.

Focused validation passed 151 tests and 4 subtests, including owner-thread
completion, independent queue progression during blocked I/O, cancellation
before launch or during an awaited script start, and the profile publication
barrier. No production applications were launched or closed. The uninterrupted
full suite passed **2,235 tests and 593 subtests** in 24:19, with no failures,
errors, skips, or native exits. Pytest and the diagnostic launcher both exited
0. Compilation and `git diff --check` passed. Diagnostic evidence is under
`.test-tmp/pass2d-full-20261223-002802/`; historical native crash causes remain
unconfirmed. The 0.4 feature scope remains closed.

The isolated **Version 0.4.0-alpha — Automation Stability Pass 2D** build
passed two signed-out offscreen launches with clean shutdown. A further
44 tests passed using runtime modules loaded from the packaged executable.
Both Windows version fields are `0.3.0-alpha`. Because the build is from
a verified but uncommitted snapshot, the startup log correctly omits a
source commit. The package receipt is in the same diagnostic directory.

**2026-12-26 — Pass 2D signed-out desktop acceptance passed.** The same
isolated package opened on a fresh disposable profile. The Automation Add
Task menu and its Core submenu remained responsive while an awaited Python
script was running and an independent queue completed a file read/write round
trip. Dismissing the menu added no task. Stop Current Routine cancelled the
awaited script, its child exited, and neither the late output nor the next
task ran. The isolated Hub shut down cleanly; the original Hub window and
streaming profile were left alone. That acceptance qualified the feature
branch before integration. Authenticated Twitch checks and final 0.4
release qualification remain open.

**2026-12-23 — Development build identity in startup logs.** The remaining
production change from the earlier live-session diagnostics branch
(`00f7c7b`) is carried forward without replacing the newer Twitch credential
diagnostics. Packaged development builds log their Dashboard label and a full
source commit only when packaging verified a clean Git checkout; otherwise
the source commit is reported as unavailable. Official release versioning is
unchanged. Focused release and path validation passed 41 tests and 10 subtests.
The metadata generation path distinguished clean and modified checkouts, and
the isolated offscreen package logged its label and unavailable source commit
and shut down cleanly on a disposable profile. No authenticated Twitch activity
was performed.

**2026-12-22 — Automation Stability Pass 2C integrated into `develop`.**
`develop` fast-forwarded from `558152b4` to the accepted `d966ce6e`
implementation before this documentation-only follow-up. The integration
gate passed **2,222 tests and 588 subtests** in one uninterrupted run
(24:02), with no failures, errors, skips, or native crashes. Pytest and
the diagnostic launcher both exited 0. Compilation of the 16 changed
Python files and `git diff --check` passed.

The isolated **Version 0.4.0-alpha — Automation Stability Pass 2C**
package matched the accepted code snapshot and passed two signed-out,
offscreen launches on a disposable profile, including Automation
startup/shutdown and clean exits. Both Windows version fields remain
`0.3.0-alpha`. Logs and the package receipt are under
`.test-tmp/pass2c-full-20261222-233445/`.

Visible desktop acceptance and authenticated Twitch write validation
remain open. Historical Qt crash causes remain unresolved. Pass 2D
has not started.

**2026-12-22 — Automation Stability Pass 2C accepted headlessly.** The
legacy Twitch Automation writes now use ADR 0003 continuations: Chat Send
and pin, commercial/Snooze, title/category, shoutout, moderation, and
redemption updates. Sender and destination are pinned, retired work cannot
start another request in a compound write, and ambiguous failures are not
retried. Explicit bot-chat 401 recovery may retry once for the same current
sender and channel. AdsService still owns write exclusion, uncertainty, and
cooldowns, even if the initiating routine is cancelled. The existing Twitch
worker helper uses `QThread.isMainThread()`. No profile schema or persistence
policy changed; publication and cache adoption still gate continuation.

The fresh uninterrupted regression passed **2,222 tests and 588 subtests**
in 24:20, with zero failures, errors, skips, or native crashes. The pytest
process and diagnostic launcher both exited 0. On disposable profiles the
isolated **Version 0.4.0-alpha — Automation Stability Pass 2C** package
passed two signed-out offscreen launches, expected timer rejections,
Application Started/Closing, and clean shutdown. Both Windows version
fields remain `0.3.0-alpha`. Another **17 tests** passed with runtime code
loaded from the executable, using mocked Twitch requests. Regression and
build receipts are under `.test-tmp/pass2c-full-20261222-185329/`.

Authenticated Twitch writes and visible desktop acceptance were not run.
Historical Qt crash causes remained unresolved at feature acceptance.

**2026-12-20 — Automation Stability Pass 2B integrated into `develop`.**
`develop` fast-forwarded from `d9d94ea2` to the accepted `fa427248` snapshot
before this documentation-only follow-up. ADR 0003 still owns provider-neutral
continuations, per-queue ordering, cancellation, and owner-thread completion.
The ADR 0004 publication barrier holds both new work and pending continuations
until cache adoption settles. Shutdown drains publication before retiring
continuations and final profile saves. The canonical profile lock, generation
guards, migration, anchored recovery, and backup implementation remain intact.

The uninterrupted integration gate passed **2,206 tests and 588 subtests**
(29:04; pytest and diagnostic launcher exited 0; no failures, errors, skips,
or native faults). It included all four published Alpha migration fixtures.
All 18 changed Python files compiled and Git whitespace checks passed. The
same hash-verified isolated Windows package passed two fresh signed-out
offscreen launches on a disposable profile, with the four expected timer
outcomes and clean shutdown both times. The regression and smoke records are
under `.test-tmp/raid-original-order/full-gates-20261220-132346/` in the main
checkout and `.test-tmp/packaged-headless-acceptance-20261220-135315/` in the
acceptance worktree, respectively.

Authenticated Twitch reads and physical desktop/menu interaction were not
exercised. The Raid viewport probe returned the expected widget; historical
Raid/Account native Qt crashes remain unresolved. This integration does not
restart Twitch freeze, release promotion, Pass 2C, or OBS development.

**Automation Stability Pass 2B — reconciliation from `e2f6a3a9` with
`develop` at `d9d94ea2`.** The isolated integration kept the accepted
profile write guards, cache adoption, recovery, and UI shutdown ordering.
The constructor conflicts retained both task continuation wiring and the
publication admission guard. A gated read regression reproduced premature
continuation and cancellation delivery during publication. The dispatcher
now holds those results until the publication and model handoff settle;
direct event-loop exit retires continuations after publication drains.
The existing Qt ownership and Windows process-liveness corrections remain
in place. No Twitch writes or new task families were migrated.

The combined focused check passed **99 tests and 44 subtests**. Before the
handoff correction, all three new publication ordering cases failed; they
passed with the correction. Compilation and diff checks passed. Two
consecutive full regression gates and a fresh isolated packaged check are
required before publishing. The historical native access-violation cause
remains separately tracked and unconfirmed.

Full gate 1 passed **2,206 tests and 588 subtests** (16:05, exit 0).
Gate 2 completed with **2,205 passes, 588 passing subtests, and one failure**
(16:45, exit 1). In
`test_refresh_preserves_active_raid_message_and_cards_while_loading`,
`RaidPage._reflow()` received a `QThread` wrapper from `viewport()` instead
of a widget; the traceback also reported the native page wrapper deleted.
Neither run terminated natively. Raid production code and its fixture are
unchanged from `develop`; a three-test adjacent sequence subsequently passed
on both the unchanged `develop` and the candidate. That does not prove the
failure unrelated to accumulated suite state or establish a connection to
the historical `0xC0000005`. The two-pass requirement remains unmet; no
fresh package, commit, push, or merge followed. Logs and test ledgers are
retained in `.test-tmp/async-2b-reconcile/.test-tmp/`.

Acceptance follow-up: the four Raid tests around the failing refresh were
replayed 16 times per tree in their original order, with deferred deletion
and explicit collection between cases. Both the reconciled tree and
unchanged `d9d94ea2` passed all rounds; each page was deleted during fixture
teardown and each new viewport had the expected widget type. The observed
worker and GUI `QThread` wrappers reported that Python did not own them in
both runs. This differs from the earlier native capture, which actually
recorded wrapper deallocation destroying the GUI thread before a later
event-loop fault. The observations do not rule out an intermittent binding
or lifetime defect under full-suite state. A candidate-only bounded mix of
continuation, publication, MainWindow, OBS completion, Raid, and Account
tests passed **88 tests and 18 subtests** without triggering the failure-only
wrapper diagnostics. No new defect sufficient to justify a code change was
demonstrated.

The bounded debugger-assisted replay then ran the first **1,144 tests**
in gate 2's original order through the failing Raid refresh: **1,144 tests
and 254 subtests passed**, 1,062 tests outside the prefix were deselected,
and the process exited 0 without a native fault (19:20). The live probe
observed the expected `QWidget` on the target call. It did not hit a wrapper
mismatch, so there is no native stack or dump for the Raid failure. A
separate synthetic breakpoint verified the capture path only. The order
ledger, pytest report, and probe output are retained under
`.test-tmp/raid-original-order/candidate-valid/` in the primary checkout.
The original failure remains unexplained. This replay does not count as a
full gate and does not justify a source change. For the next acceptance
attempt, retain the failure-only probe for one uninterrupted run of the
unchanged candidate, and require a second consecutive clean full run and
fresh isolated packaged acceptance before publication.

The first full headless follow-up stopped before Raid at the Quick Action
subtest of `test_twitch_read_entry_points_keep_gui_and_another_queue_responsive`
(785 tests and 203 subtests passed, one subtest failed; no native exit).
A controlled event-based replay reproduced the same missing success event:
the independent task completed, but the fixture withheld the mock read
until queue polling returned. Its original two-second watchdog raised an
assertion; the worker result was delivered once on the UI thread as a task
failure, with the publication barrier clear. The fixture now releases the
read on successful independent task completion, not after queue UI work.
The held-poll replay passed all four entry-point subtests with the same
deadline and order assertions. Production dispatch and queue code were not
changed. Trace evidence is retained under `.test-tmp/raid-original-order/`
in the primary checkout.

Focused validation then passed **37 tests and 8 subtests**. The repeated
uninterrupted gate passed the Quick Action test, then stopped with **999
tests and 254 subtests passed, one failure, no errors or skips and no
native exit**. The Alpha 0.1 fixture subprocess could not save to its
randomly named disposable Windows QSettings namespace. That is a separate
qualification blocker; its cause was not investigated further in this
pass. The second gate and packaged acceptance did not start. Evidence is
under `.test-tmp/raid-original-order/full-gates-20261219-150905/gate-1/`.

The Alpha 0.1 failure reproduced in isolation on both unchanged `develop`
and this candidate. The migration test and QSettings factory were
byte-identical across the trees. A fresh, independently named HKCU probe
returned Windows error 5 and QSettings reported `AccessError` under the
restricted runner, before any shared fixture or retained Qt handle was
involved. With registry access granted for the headless fixture runs, the
write probe and all four released Alpha migration cases passed on both
trees (4 tests each), including frozen-driver validation. The test's UUID
namespace and `finally` cleanup remain intact; no fixture, assertion,
registry ACL, production profile, or migration code changed. Comparison
reports are in `.test-tmp/raid-original-order/alpha-compare-*/`.

With registry access, the next headless full run passed all four release
fixtures and the earlier Quick Action and Raid cases. Pytest reported
**2,206 tests and 588 subtests passed** in 34:42; JUnit reported zero
failures, errors, or skips. The Raid probe saw a `QWidget` and no native
fault was captured. The diagnostic launcher's 35-minute outer limit
expired after the pytest summary but before a normal debuggee exit was
recorded (launcher marker 124). This is an incomplete acceptance gate,
not a test assertion failure or evidence of a native crash. Gate 2 and
packaging did not start. Preserve the individual test deadlines on the
next attempt and allow sufficient time for the process-scoped diagnostic
launcher itself to observe shutdown. Evidence is under
`.test-tmp/raid-original-order/full-gates-20261219-163425/gate-1/`.

**2026-12-19 — Pass 2B headless feature-branch acceptance.**
The unchanged reconciled snapshot passed two consecutive uninterrupted
full suites, each **2,206 tests and 588 subtests**, with zero failures,
errors, skips, or native exits. The actual pytest processes and diagnostic
launchers both exited 0 (27:01 and 25:15). The Raid probe saw the expected
`QWidget` both times; the historical native fault remains unconfirmed.

The isolated Windows package (Dashboard `Version 0.4.0-alpha — Automation
Stability Pass 2B`, Windows product/file version `0.3.0-alpha`) ran all
four signed-out timer fixtures on two launches using a disposable profile.
Both launches emitted the expected signed-out results and shut down with
exit 0, clearing their active-session markers. An earlier launch under the
restricted runner exited `0xC0000005` during Qt startup, before Automation;
the approved offscreen runs did not reproduce it and do not establish its
native cause. Separately, **13 tests and 10 subtests** ran existing Automation
and Qt fixtures with first-party runtime modules loaded directly from the
same executable's embedded archive. With mocked requests they checked
queue independence, continuation ordering, publication and cancellation,
entry-point and context-menu responsiveness, and teardown. These were
frozen-code checks in the test host, not authenticated executable actions.
Physical desktop/menu interaction and live Twitch reads were not exercised.
No production profile, normal distribution, or running application was
used. Gate reports and the executable manifest are under
`.test-tmp/raid-original-order/full-gates-20261219-174036/` in the primary
checkout; packaged logs are under `.test-tmp/packaged-headless-acceptance-*/`
in the acceptance worktree. Pass 2C has not started.

**Core Data Integrity — integrated into `develop`.** The integration keeps
the accepted profile and transaction implementation at `1a998753` and the
Automation context-menu ownership fix already on `develop` at `b0b216de`.
The merge required no conflict resolution and did not import Automation
Stability Pass 2B. The separate canonical profile, single-writer lock,
fail-closed store generations, staged Alpha migration, anchored recovery,
and verified backup protections are unchanged from the accepted branch.

Integrated validation passed **137 focused tests and 6 subtests**, including
all six real Qt menu scenarios, and **2,194 tests and 582 subtests** in one
uninterrupted full run (exit 0, 17:18; no failures, errors, skips, or native
exits). The full run included the four verified Alpha artifacts. Compilation
and Git whitespace checks passed. The isolated `Version 0.4.0-alpha — Core
Data Integrity Integration` package passed two acceptance cases across five
disposable-profile launches, including startup, interrupted Restore and
routine transfer recovery, stable linked IDs, unchanged recovery archives,
and clean shutdown. Windows file and product versions remained `0.3.0-alpha`.
Normal `dist`, the host installation, and production profiles were untouched.

The historical `0xC0000005` investigation remains separate and unresolved.
These checks do not establish physical power-loss durability or restart OBS
development, Automation Stability Pass 2B, or release promotion.

**Core Data Integrity Pass 4 — installed qualification accepted from `c7100580`.**
Focused qualification passed **136 tests and 3 subtests** using all four
released Windows executable payloads and a newly frozen migration driver.
Each released payload generated disposable input using its bundled owners;
the current migrator preserved the original bytes, stable routine/trigger
links, Counter and Variable values, native preference projection, and
same-Windows-identity DPAPI credentials by role. Historical archives were
restored without credentials. The Alpha 0.1 explicit Viewers behavior
retained its regular-classification suppression. Frozen startup covered
one-time import for all four versions, process interruption before and
after destination activation, and refusal to reimport a missing completed
destination. These scenarios did not authenticate or exercise live tokens.

Each actual released resolver chose the legacy root and a synthetic write
there left the distinct current profile, including private preferences,
unchanged. The isolated, accepted Pass 3D GUI package matched the current
runtime and repeated **two packaged cases / five launches** on disposable
profiles, including Restore and routine transfer interruption recovery and
clean shutdown. Neither test executes a released installer, legacy GUI,
or an installed shell shortcut.

The full, unpartitioned gate with the release fixtures and frozen migration
driver passed **2,193 tests and 576 subtests**, exit 0 in 19:25, with no
failures, errors, skips, or native exits. Python compilation and
`git diff --check` passed. Run records: `.test-tmp/p4-qual/`.

The previously blocked installed matrix passed in four fresh, offline
Windows Sandbox guests after approved Sandbox enablement and a host restart.
All four published installers matched their saved checksums and launched
through their registered Start Menu shortcuts. The candidate installer was
compiled in Sandbox with signed Inno Setup 6.7.4, using the release-mode
Hub bundle from isolated `c7100580` sources. The candidate executable hash
verified replacement at the installed shortcut target even for `0.3.0-alpha`,
whose displayed version matches the candidate. All four upgrades opened the
separate current profile without changing the legacy source. Synthetic
broadcaster and bot DPAPI bytes were unchanged and each role decrypted under
the guest identity. All four installed downgrades launched the corresponding
older executable without changing the current profile snapshot. Candidate
reinstall and uninstall preserved both profile trees; uninstall removed the
app and shortcut, and a subsequent reinstall launched cleanly. No installer,
profile, or shortcut changes were applied to the host Hub.

Installer SHA-256:
`d35e68138a815f111024acffb15e8e1553b2e968e643528ffe945f40c1a7fcb1`.
Local guest logs and receipts: `.test-tmp/p4-qual/guest-results/`.
Installed smoke checks complement, but do not replace, the richer
artifact-backed data/behavior and interruption checks above. Separate
legacy portable coverage was resolver-level, not four additional GUI runs.
These results do not qualify physical power loss, deliberately overriding
an old executable into the current root, cross-user DPAPI portability,
or live credentials. The historical native-access-violation cause remains
unresolved. Pass 4 is not merged into `develop`.

**Core Data Integrity Pass 3D — accepted on the Pass 3 branch.** The final
candidate passed one uninterrupted full regression gate: **2,190 tests and
576 subtests**, exit 0, with no failures, errors, skips, or native exits.
Focused validation passed **196 tests and 12 subtests**. Earlier failed and
interrupted runs remain recorded below. The historical native Windows
access violations (`0xC0000005`) remain unresolved; these results do not
establish their cause or show permanent resolution.

A fresh isolated Windows package from the validated sources passed both
packaged acceptance cases (**five offscreen launches**) using disposable
profiles. It verified protected-profile startup and repeat launch, clean
shutdown, interrupted Restore and routine transfer recovery, stable linked
IDs, unchanged recovery archives, and idempotent restart. This verifies
process-interruption recovery, not physical power-loss durability or an
installer upgrade. The Dashboard identifier is `Version 0.4.0-alpha — Core
Data Integrity Pass 3D Acceptance`; Windows product and file versions are
both `0.3.0-alpha`. Local package and evidence: `.test-tmp/p3d-final/`;
executable SHA-256:
`02a065305bbaafe1ca69d31d495923f57bf1deb7c79d7889eb80feecee495b8a`.
Production data and the normal distribution were not touched. Pass 3 is
not merged into `develop`; Pass 4 has not begun.

**2026-12-13 — Core Data Integrity Pass 3D — acceptance corrections.**
MainWindow now constructs the publication owner before module registration.
Protected-profile startup is exercised with the actual catalog and an
exclusively owned disposable profile, not only an unbound widget fixture.

Activity and stream-session observations update their existing live models
while publication is busy, then persist with the original guarded generations.
An unsuccessful or stale flush leaves observations pending; it never reloads
or overwrites a newer generation. Ordinary close stops the save timer and
flushes after publication settles. If Qt exits directly, the process drains
publication and applies its queued cache handoff before attempting the final
observation saves or releasing profile ownership. Recovery-required profiles
skip these writes.

The equivalent-wait review covered First Message and group/chatter saves,
Counter refresh, stream-session transitions, automatic Automation admission
and queue polling, and Core If reevaluation. Pending automatic routines keep
their event context in the normal queue; store-backed Variables are read
after publication. Conditions coalesce pending dependency notifications.
This does not migrate already-running Automation tasks or certify all
nested Qt event-loop behavior; those limits remain outside this correction.

The isolated `Version 0.4.0-alpha — Core Data Integrity Pass 3D Acceptance`
package (`0.3.0-alpha` Windows file and product versions) passed **five**
offscreen GUI launches and clean shutdowns across a clean protected profile,
repeat launch, interrupted Restore, interrupted transfer, and repeat
recovery. The tests verified stable routine/group/trigger links and unchanged
selected and safety backup bytes. No installer or physical power-loss test
was run; the recovery result is for process interruption.

The focused migration, persistence, queue, condition and lifecycle gate
passed **220 tests and 18 subtests**. A separate condition-runtime run passed
**9 tests**, including the additional publication-resume case. Python
compilation and `git diff --check` passed.

The uninterrupted full gate **did not pass**. Its first attempt lost the
terminal session before a final result could be verified. The preserved run
reached 32% and then exited with Windows access violation `0xC0000005`
(`-1073741819`) in MainWindow fixture setup while constructing the Twitch
Account `QNetworkAccessManager` (`account_page.py:236`). Pytest produced no
final totals or JUnit report; the fault trace is preserved locally in
`.test-tmp/pass3d-corrections/final-regression/pytest.log`. The Account page
and its factory are unchanged from `566a66e3`, and the historical records
include access violations at the same constructor. This does not establish
the cause of this crash or rule out indirect effects from the current
changes. At that point Pass 3D was still unaccepted. A targeted baseline
comparison should retain active test names and native crash diagnostics;
another uninstrumented full-suite retry would not explain the failure.

The suspended Automation Pass 2B checkpoint `e2f6a3a9` contains an independent
thread-predicate change *for its existing Pass 2A dispatcher*: it substitutes
`QThread.isMainThread()` for comparing temporary thread wrappers and rejects
construction on a worker. The archived native watchpoint shows wrapper
deallocation destroying Qt's GUI thread before a later `QEventLoop::exec`
fault. Neither the dispatcher nor its continuation infrastructure exists at
`566a66e3` or in the Pass 3D corrections. The Qt predicate can be
used independently at a proven GUI-only call site, but the dispatcher hunk
cannot be transplanted here, and the Account and Raid constructors do not
perform that comparison. Remaining wrapper-based checks are not evidence
that any of them caused the constructor faults. No ownership change or
Automation continuation code was imported.

The bounded Windows debugger comparison used Python 3.13.14 and
PySide6/Qt 6.11.1 with separate disposable profiles. Untouched Pass 3C
(`566a66e3`) printed 761 pass markers before the diagnostic time limit
stopped the process, with no native fault captured and no pytest summary.
The Pass 3D replay ended at the baseline's last completed test,
`test_twitch_event_trigger_executes_connected_routine`. Its 765 cases
preserved baseline order and included four additional Pass 3D cases. It
finished with **764 passes, 192 passing subtests, one failure**, exit 1,
and no native fault captured.

The separate assertion in `test_network_backed_command_runs_off_the_qt_thread`
was the one-second wait for the mocked stream lookup to start, not the
responsiveness assertion. The same five-test slice without a debugger
reproduced the identical assertion on both trees (**4 passes, 1 failure**
each). The baseline's longer replay passed that test. This demonstrates
that the assertion failure can occur without the Pass 3D changes; it does
not establish its cause or connect it to the native exit. The test and its
deadlines are unchanged. Logs and ledgers are retained under
`.test-tmp/pass3d-corrections/native-comparison/`. No blind full-suite
retry was run. The constructor crash mechanism and the full gate remain
unresolved at that point; that diagnostic step did not build or publish.

**Pass 3D follow-up — command test synchronization and Qt teardown.** A paired
trace on Pass 3C and Pass 3D showed the command worker starting promptly off
the GUI thread. Store-backed Variable snapshots and routine preparation took
roughly 0.9–1.0 seconds before the mocked lookup, straddling the test's
one-second start assertion. The fixture now uses a local empty registry for
unrelated ambient providers; the original routine, worker path, deadlines,
and reply assertion remain. It explicitly checks the lookup is off the GUI
thread and releases/drains the worker even when an assertion fails. This
corrects what the test measures; no Twitch runtime change was made.

Both pages construct a page-owned `QNetworkAccessManager` on the GUI thread.
Account uses a page-bound avatar completion slot and generation checks. Raid
cancels pending thumbnails on normal shutdown; its standalone test fixture
only called `processEvents()` after `deleteLater()`. A real Qt probe showed
the Raid manager was still valid after that fixture had cleaned up its
temporary storage. The fixture now delivers deferred deletion explicitly.
Regression coverage checks a pending Raid reply and both managers in
MainWindow teardown. The Raid fixture runs after the MainWindow constructor
crash window in the normal suite order, so this defect does not explain that
earlier crash. No production ownership change was supported by the audit.

Focused validation passed **196 tests and 12 subtests**, exit 0. All 15
changed Python files compiled and `git diff --check` passed. No product
changes were added in this follow-up.

One subsequent uninterrupted full gate passed **2,190 tests and 576
subtests**, exit 0 in 19:40, with no failures, errors, skips, or native
exits. It used the established runner with both released-binary fixture
inputs, fault-handler output, and an unfiltered test-order ledger. The
records are under `.test-tmp/pass3d-corrections/full-after-test-isolation/`.
The earlier interrupted and failed gates remain part of the record. This
pass cleared the regression gate but did not establish or resolve
the historical native crash cause. The existing isolated package still
matches all nine changed runtime sources; no new package was created for
these test-only corrections at that stage. A fresh package was then built
for the final acceptance recorded above.

**2026-12-13 — Core Data Integrity Pass 3D — combined acceptance blocked.**
Qualification used the clean Pass 3C checkpoint `566a66e3` and disposable
profiles only. The combined migration, persistence, Restore, transfer,
shutdown and backup gate passed **217 tests and 22 subtests**, including all
four published Alpha serialization fixtures. Four additional injected
disk-full/access-denied cases passed: a failure before the manifest decision
preserved the old state; failure after the first target publication recovered
the complete new state. The known-good backup stayed byte-identical.

Two acceptance blockers reproduced:

- **Protected-profile packaged startup:** the isolated Windows build fails
  during MainWindow module registration. `MainWindow.__init__` calls
  `_initialize_modules` before it creates `self.profile_publication`. The
  context factory evaluates that missing attribute when inventory is bound;
  unbound widget fixtures take the other branch. Both a clean profile and an
  interrupted-Restore package probe failed to complete; the clean-profile
  startup log identifies the exact exception site. A source test using
  real protected-profile admission reproduced `AttributeError: 'MainWindow'
  object has no attribute 'profile_publication'`. The UI could not be accepted.
- **Close while publishing:** a controlled Qt probe held the publication
  gate on the worker and delivered a synthetic Twitch activity save before
  a queued close. The close did not reach Qt before the watchdog released
  the gate. `ActivityHistoryStore.add()` synchronously saves via the same
  guard the worker holds. This is a reproduced event-loop stall, not evidence
  of profile corruption or a permanent lock deadlock. The regular First
  Message deferral does not cover this path.

The isolated acceptance executable was built from `566a66e3` with Dashboard
label `Version 0.4.0-alpha — Core Data Integrity Pass 3D Acceptance`; both
Windows version fields are `0.3.0-alpha`. It was not accepted or copied to
the normal distribution output. The newly built frozen startup driver
(without MainWindow) passed all **four**
released-Alpha cases, including interrupted activation and repeated launch.
A second frozen-driver check recovered an interrupted Restore and a subsequent
routine transfer, preserved the selected archive and safety backup byte for
byte, and kept the same completed receipt on the next restart. This is
pre-UI package evidence, not a substitute for opening the actual Hub.

The uninterrupted full regression (`tools/development/run_tests.ps1 -q`,
with offscreen Qt, disposable data/LocalAppData, and loopback access) passed
**2,183 tests and 576 subtests** in **16m 27s**, exit code 0. No native exit,
failure, error, or skip was reported. The two failing acceptance probes were
run separately against the same source checkpoint and remain blockers.

The process-exit tests and injected I/O errors qualify only their tested
ordering/recovery boundaries. File contents are flushed before replacement;
these tests do not prove ordering or persistence of Windows directory and
volume metadata through a sudden power cut. No power was interrupted and no
installer qualification, release promotion, merge, or Pass 4 was undertaken.
The follow-up needs a bound-profile startup regression and a live activity
save/close regression before rebuilt packaged acceptance. `git diff --check`
passed; only this status record changed, and it was not committed or pushed.

**2026-12-13 — Core Data Integrity Pass 3C — transactional publication.**
The implementation connects the paired OBS and relay configuration/DPAPI
edits, provider definition/routine links (including Twitch First Message state),
managed command and Channel Information edits, queue deletion/reassignment,
and Counter creation/deletion to a Core publication worker. Standalone
fixtures can still exercise unbound stores. Live editors adopt matching
validated snapshots and write permissions on Qt before accepting another edit;
a stale editor or plan cannot overwrite newer bytes. Counter retirement
preserves both validated value generations before removing active files and
applies viewer erasure to the retained records.

Ordinary window close is deferred without waiting on the GUI thread. The
application also drains publication workers if the Qt loop exits directly,
before it releases the canonical profile lock. The Qt close test reproduced a
related stall when a First Message save tried to take the gate from a Twitch
callback; the store now defers that save, retains newer in-memory observations
when it adopts a published cache, and flushes after the worker. A protected
pair test also caught the old credential permit reporting a legitimate clear
as a missing file. The successful publisher now loads the authorized retired
generation with a fresh permit. No credentials are included in portable data.

Viewer Merge was the confirmed remaining paired writer. It now anchors
history and group memberships together using ADR 0004. The UI adopts both
permissions and merges the still-live records once instead of replacing the
cache with a worker snapshot. This retains concurrent source, target, and
unrelated observations. A snapshot requested before the handoff can still
contribute presence without recreating the removed row or transferring a
source account's Twitch roles. This does not create permanent Twitch identity
aliases. Observations made after capture retain their normal in-memory save
lifecycle; an abrupt process exit can still lose observations not yet saved.

The bounded review covered provider/routine links, managed Channel Information
commands, queue reassignment, Counter index/values, and OBS and relay protected
pairs. The old viewer-group schema migration runs on an isolated staging
profile. Privacy erasure spans activity, backup copies, and runtime/optional
services; it is not represented as a reversible paired publication and its
existing storage contract is unchanged.

The previous live Restore/hot-reload path was removed. Restore now closes Hub,
creates a safety backup and queues the journal after shutdown writes drain, and
applies it when Hub is next opened. Transactional routine transfer stages the
new group, routine, and provider links together. Both UI entry points are enabled.

Pass 3C focused acceptance: 363 persistence tests and 60 subtests; 32
MainWindow checks with loopback access; and 18 post-cutover Viewer Merge,
Restore, transfer, and cache checks passed. The restricted MainWindow run
denied the local Twitch simulator connection (`WinError 10013`); the same
selection passed with loopback access, without changing the tests. No full
regression, packaged acceptance, merge, or Pass 3D work was performed.

**2026-12-12 — Core Data Integrity Pass 3B.** Pass 3A was pushed as implementation checkpoint
`a6191416`, not final acceptance. All four public Alpha installers were
matched to their published SHA-256 digests and the actual embedded store
serializers exercised on disposable profiles. The
[released input matrix](architecture/hub-profile-compatibility-proposal.md#pass-3b-released-input-matrix)
records compatibility findings. The isolated 3B coordinator stages outside
the writable destination, checks source and candidate generations, and
replays only a recorded migration decision. It never replaces an existing
destination, reimports a missing completed destination, or rewrites the
legacy source. Core trigger v2 conversion preserves IDs and routine links.
Interrupted preparation, process exit after the durable decision and after
activation, stale candidate rejection, and repeat launch behavior have
focused coverage. The wider focused gate passed **172 tests and 14
subtests**. The final migration-specific rerun passed **14 tests**, including
all four artifact-backed cases and the reserved-work-directory source
guard. Compilation and the diff check passed.

**Follow-up:** the maintainer approved preserving the explicit 0.1 `Viewers`
choice as the editable, protected **Never auto-classify as Regular** membership
in the current Twitch group store. The isolated builder projects v8 into
v9 without `manual_group`, retaining the same user IDs and leaving bot and
Twitch role precedence unchanged. Releasing the override permits future
automatic classification. A later v9 file cannot independently recover an
override that a prior public upgrade already omitted.

The builder now stages recognized owners as a complete candidate, leaves
legacy archives outside current writable retention, separately checks all
four DPAPI role paths, and preserves native preferences by comparing both
source generations and the staged values. Its released-artifact fixtures
exercise routine/task/trigger/queue IDs, counters, Variables, protected
credentials, native preferences, and external audio without moving it.
The combined focused gate passed **213 tests and 41 subtests** (exit 0);
Python compilation and `git diff --check` passed. It ran all four released
artifact cases without starting the legacy GUI or authenticating.
The [recovery evidence contract](architecture/hub-profile-compatibility-proposal.md#recovery-evidence-retention-and-cleanup-contract)
distinguishes live recovery payloads, completed receipts and abandoned work.
Windows startup now automatically migrates a supported legacy default only
when the current default is absent. A frozen qualification driver exercised
the real pre-service startup path with all four published fixtures, native
settings isolated, and no UI or provider clients initialized. First launch,
interruption before/after activation, repeat launch, dependency and DPAPI
preservation, and refusal to reimport a missing completed destination passed
in all **4** release cases (exit 0) in the rebuilt driver using the enabled
default startup path.
The final focused regression passed **199 tests and 16 subtests** (exit 0),
with no skips, failures, or native exits. Changed Python files compiled and
`git diff --check` passed.
Historical all-eligible archives generated by each release restored into
disposable current data through the existing Restore path without credentials.
Cleanup now requires verified ownership and removes the marker last; anchored,
unverifiable and unrelated evidence is retained. This does not qualify loss of
power or make existing Restore crash-atomic. No production profile was opened
or written. Pass 3C has not begun.

**2026-12-11 — Core Data Integrity Pass 3A implementation checkpoint; not
final acceptance.** Branch `codex/hub-data-integrity-pass-3` starts at accepted
Pass 2 `2ee1511e`. [ADR 0004](decisions/0004-durable-profile-transactions.md)
records the manifest-anchored journal and the
[3A–3D slice boundaries](architecture/hub-profile-compatibility-proposal.md#pass-3-slices).
The Core coordinator runs against an exclusively held, unbound profile.
It stages registered JSON primaries, preserves existing recovery copies, and
replays only the manifest's pending commit before writable startup. Backup
refuses a profile with a pending commit. Unanchored journals and completed
receipts cannot replay over later writes. Pass 2 refuses enrolled profiles
through the required reader capability.

On disposable profiles, the focused gate passed **159 tests and 14 subtests**
(exit 0). Subprocess termination at preparation, commit, each target
publication, and completion exercised exact replay, including another
interruption during recovery. Tests also covered stale/corrupt evidence,
unexpected generations, blocked backup, and an injected write failure.
Compilation and `git diff --check` passed. Focused checkpoint review verified
that recovery precedes runtime profile binding and that ordinary Backup and
support diagnostics do not export transaction journals. Anchored evidence is
retained for replay; unanchored and completed evidence is inert and is not
pruned in 3A. The retained JSON images can contain private user data (base64
is not encryption); DPAPI files and preferences are not journaled. Before 3C
enables runtime writers, define disposal of inactive evidence and its handling
under user deletion without removing evidence needed for recovery. Pass 3B
migration, 3C writer adoption, and 3D combined qualification are separate
gates. Existing profiles and other branches were not modified.

**Core Data Integrity Pass 2 — started 2026-12-11.** Development is on
`codex/hub-data-integrity-pass-2`, based on untouched, accepted Pass 1
(`c977c663`). The first slice is a non-mutating, typed JSON inspection API
in the shared storage boundary. It validates the primary and backup
separately, never promotes a backup, and does not treat rejected data or a
missing established store as new. It retains a fingerprint of each validated
generation for the write guard. The caller still supplies authoritative
membership and any evidence not represented by recognized recovery files.
This initial classification-only slice passed 42 focused tests, including
the resolver extracted from the installed public 0.2.1-alpha executable
without launching its GUI. This initial slice did not qualify Pass 2 on its own.
Automation Stability Pass 2B is suspended at
unaccepted checkpoint `e2f6a3a`; Twitch freeze, release promotion, and OBS
development remain suspended.

**Core Data Integrity Pass 2 — guarded Automation stores.** Queue writes
and Core, Music, OBS, and Twitch event-trigger writes, including First
Message state, now use a shared permission tied to the inspected primary and
backup bytes. Failed loads and stale permissions cannot reset or quarantine
files, replace backups, or start a trigger link mutation. New saves retain
an existing known-good backup; the first backup is seeded only by a
validated prior primary. Normal profile startup uses the same guards for
validation before writable services. Marked profiles block automatic backup
and manual restore when sources cannot be validated. Core v2 trigger inputs
are preserved for the staged migrator rather than being rewritten at runtime.
Missing custom queues referenced by routines block startup without reassigning
those routines. Competing guarded writers in the same process cannot both
publish from one generation.
The focused gate passed **244 tests and 86 subtests**, exit 0, including
Hub preflight, the installed legacy package resolver, the guarded stores,
backup/restore rejection, and existing AI shared-storage consumers. Changed
Python files compiled and `git diff --check` passed.
Cross-store crash atomicity, other store owners, and packaged/full validation
are outside this slice and remain outstanding.

**Core Data Integrity Pass 2 — extended Hub JSON coverage.** The same
generation-bound guard now covers routines and nested tasks, global Variables,
Twitch commands and External Commands, Hub settings and module enablement,
Counter definitions and individual values, Quick Actions, Channel Information,
viewer and session stores, Soundboard, and the OBS/relay configuration JSON.
Timer definitions already use the guarded Core trigger store. Rejected inputs
stay in place; a missing file for a known Counter cannot become zeroed data.
Routine normalization takes effect in memory but does not publish on load.
Paired Channel Information and chatter/group writes check all permitted
generations before publishing and compensate ordinary I/O failures.
Automatic Backup checks the marked profile before and after staging, checks
the archive itself, and rotates only verified automatic archives. A failed
source or unreadable archive cannot consume a healthy archive's retention slot.
Focused validation: **129 tests and 26 subtests** for Automation, Variables,
commands' Channel Information writes, and user groups; **88 tests and 14
subtests** for archive retention, profile preflight, guarded stores, shared
storage, and OBS; **18 tests** in the MainWindow-focused run (which also
selected the new persistence regressions); **33 tests and 15 subtests**
for Soundboard with localhost access; and **254 tests and 68 subtests** for
settings, Counters, Live workspace, Twitch command/module and history stores,
and provider triggers and timers. Those final focused runs exited 0 with no
native exit. Python compilation and `git diff --check` passed. These are
overlapping focused runs, not the full regression or packaged acceptance gate.

**Core Data Integrity Pass 2 — private stores and restart detection.** All
four DPAPI owners now require a validated ciphertext generation before
replacement or explicit deletion; they do not copy secrets into backups.
Bound Hub preferences stage Qt INI updates and validate typed values and layout
headers. If Qt rejects an opaque layout during restore, the preference owner
is blocked from saving, including at shutdown. The profile manifest records
established stores before their first publication; missing recorded files
block startup and archive publication even when no recovery copy remains.
Optional stores are not listed until first use, and explicit deletion retires
the applicable entry. Focused coverage includes real disposable Windows DPAPI
rotation and sign-out, stale writes and clears, optional first-run stores,
restart detection, interrupted publication, and Qt save/restore.

Final coverage audit: the manifest's allowlist covers all primary Hub JSON
stores, named Counter values, the four protected secret files, and the
profile-local preferences file. Existing Backup restore publication tracks
explicitly established or retired members without adding a recovery
transaction. Session logs, support bundles, runtime markers, user-selected
external files, the standalone Music Player's data, and Streamhouse AI
data are not profile stores. Hub still uses its own private INI namespace.
Final focused runs passed **233 tests and 42 subtests** for persistence,
startup, authentication, Backup, and preferences, plus **17** selected
MainWindow/Raid tests. Both runs exited 0 without a native exit. All 59
changed Python files compiled and `git diff --check` passed.

Remaining: no recovery history can be inferred for files that disappeared
before inventory adoption, or if the entire profile and its manifest are
removed. An interruption between reservation and publication
may block the next launch without changing the original data. There is no
automatic repair. Crash-atomic multi-store migration, restore and transfer
remain Pass 3.

**2026-12-11 — Core Data Integrity Pass 2 accepted; not merged.** The first
acceptance review found a missing-primary settings incident: startup and
automatic backup refused the damaged source, but manual backup published
schema-only settings that Restore accepted. Manual, safety, and automatic
backups now use the same marked-profile source validation and generation
checks, and validate the staged archive before publication. Manual preview
explains why a source is blocked. No healthy archive is replaced by a failed
attempt. Tests cover a missing established settings primary with and without
its recovery copy, valid and invalid source changes during staging, and
restoring a healthy archive with the normal safety backup enabled. The
release Backup/Restore fixture now loads the current settings generation
before saving; the write guard is unchanged.

Focused validation passed **87 tests and 14 subtests**. The full suite passed
**2,071 tests and 576 subtests** in one uninterrupted run, exit 0, with no
failures, errors, skips, or native exits. All 60 changed Python files compiled
and `git diff --check` passed. The isolated Windows package
`Version 0.4.0-alpha — Core Data Integrity Pass 2` passed an offscreen cold
start and restart, both with clean shutdown and persisted preferences. Tests
executing the bundled startup and backup code verified byte-for-byte
preservation on rejection and successful restore for all three archive types.
Windows product/file versions remain `0.3.0-alpha`. Executable SHA-256:
`2fd6c59a44de65006d3b0c25fc0e6d8cbabfade4f85a27f74a4bdd176718e322`.
No production profile, normal distribution, or live Twitch session was used.
Pass 3, release promotion, Twitch freeze, and OBS development remain suspended;
this is Pass 2 acceptance, not release qualification.

**Core Profile Compatibility Pass 1 — packaged acceptance passed; separate
from release qualification.** Hub holds the canonical profile mutex before
admission or writable services. The new default namespace and its Qt settings
are isolated from legacy defaults. The guard reports incompatible manifests,
current-schema unknown Twitch events, and detected storage or linkage failures
without replacing rejected profile data with defaults. The test package
`Version 0.4.0-alpha — Core Profile Compatibility Pass 1` passed disposable
fresh default startup and reopen (same manifest, two clean exits, profile-local
Qt settings), held-mutex rejection, legacy default refusal without an empty
replacement, and same-schema unsupported Twitch event refusal. Primary,
backup, and other fixture bytes remained unchanged in the rejected cases.
The regression fixture executes the path resolver from the installed public
`0.2.1-alpha` Windows binary; the old GUI was not launched because it uses
native user settings. See the [approved contract](architecture/hub-profile-compatibility-proposal.md).
The focused gate passed 53 tests; the full uninterrupted gate passed 2,034
tests and 551 subtests (exit 0, no failures, errors, skips, or native exits).
Python compilation and Git whitespace checks passed. The isolated acceptance
executable reports Windows product/file version `0.3.0-alpha` and SHA-256
`63124a1a5f51811faf43e20e8ded4a5ac09a8335e7c020611662f4ba4065dc7a`.
Automatic migration and complete per-store write protection are not implemented
by Pass 1. The hang investigation remains separate. Twitch freeze, release
promotion, and OBS development stay suspended.

**2026-12-07 — Critical release blocker: live hang and Twitch trigger data integrity.**
The installed `0.2.1-alpha` instance briefly opened the newer streaming profile
on December 6 at 17:24:07 Edmonton time. It rejected valid v4 trigger data that
contained event types it did not support and moved the primary and backup into
quarantine. Offline replay with the 0.2.1-alpha validator and preserved routine
links reproduced both moves byte-for-byte. The affected live snapshot contained
20 definitions associated with 19 routines; the backup contained 21 definitions.
A later automatic backup recorded zero Twitch definitions and 20 unresolved
dependencies. The December 7 repaired primary contains 18 definitions and
validates against the repaired routines; it is not a recovery of the old IDs.
One archived Keyword / Phrase definition still has a saved routine reference
but is absent from the repaired primary. It was left untouched.
Earlier unresolved-trigger incidents used the same quarantine mechanism, but
the initiating cause of each older incident is not established.

Windows recorded a separate AppHangB1 for the root `dist` build from
`3e91cc66ad0cee44ea157f41c86e9a9178202e80` on December 7 around 08:41:45 Edmonton
time. No stack or exception proves the hang cause. The earlier quarantine
predates the hang; there is no evidence the hang caused that quarantine.
Both original December 7 session logs were nonempty; the support export's
warning/error/critical-only filter emitted empty entries for them. A local
evidence snapshot preserves the bundle, originals, archived trigger files,
backups, executable, and Windows event metadata. No production recovery,
implementation change, or rebuild was performed. Keep the Twitch freeze,
release promotion, and OBS development suspended pending the blocker review.

**2026-12-07 — Automation Stability Pass 1: context-menu ownership.** In a
disposable real-Qt probe, the right-click Trigger and Task menus could expose
an invalid native `Add` submenu or child action before any reward was sent.
Holding the original wrapper alone did not help. The popup now explicitly
parents and retains `Add` and releases the menu tree after dismissal. Root Task
and nested If branch menus share this path; action callbacks and routine/queue
behavior are unchanged. The existing viewer-refresh reentrancy fix is preserved.
The new regression failed all six attempts before the fix and passed all six
after it: on each of three menu surfaces, twice, a simulated Channel Point
redemption executed another routine while `Add → Twitch` was visible; dismissal
did not add or alter triggers or tasks.

Signed-out Windows package stress passed with a disposable profile: Trigger,
root Task, and nested Else cascades opened and dismissed (including a Trigger
reopen) while a separate offline two-second timer routine kept executing. The
edited routine retained its original trigger and task counts, and Hub shut down
cleanly. The package check used the timer, not a live Twitch event; the
reward-specific overlap is covered by the automated regression above.

Focused validation passed 7 tests and 6 subtests, including the earlier
viewer-refresh regression. Two adjacent menu checks also passed. The first
restricted full run was stopped after loopback HTTP failures; the unchanged
Core HTTP test module passed all 28 tests with Windows loopback available. The
subsequent uninterrupted full repository gate passed **2,019 tests** in
16:55, with no reported failures, errors, skips, or native exits. That run's
report did not enumerate successful subtests separately. Python compilation
and `git diff --check` passed. The accepted implementation (`196d18c`) was
fast-forwarded into `develop`; the integration check passed 11 focused tests
and 6 subtests, plus compilation and `git diff --check`. The 2,019-test result
is the uninterrupted acceptance gate on the identical code, not a second run.

This confirms and corrects a Qt submenu lifetime defect, **not** the root cause
of the December 7 live AppHangB1. The incident has no native stack proving the
cause. Synchronous Automation I/O and the separate profile-integrity work were
not changed; the Twitch freeze, release promotion, and OBS work stay suspended.

**Automation Stability Pass 2A — first resumable task.** The Core queue pump
can now suspend an active routine at Twitch Get Stream Information while its
prepared read runs off the GUI thread. The same execution resumes on the
Qt owner with its Variable context and queue reservation intact. See
[ADR 0003](decisions/0003-automation-task-continuations.md) for the completion,
concurrency, definition snapshot, and cancellation contract. Other blocking
tasks are not changed; the December 7 live hang cause is still unproven.

The signed-out isolated Windows package ran a disposable timer routine twice:
the existing unavailable-stream result reached its downstream If branch and
log task, then Hub shut down with exit code 0. Product and file versions
remained `0.3.0-alpha`. Injected latency with and without menus is covered in
the automated tests, not by live Twitch activity in the package check. The
focused gate passed 67 tests and 24 subtests; compilation and diff checks
passed. The complete regression gate passed uninterrupted: **2,023 tests and
557 subtests**, exit 0, with no failures, errors, skips, or native exits.
Pass 2A remains on its feature branch pending integration.

**Automation Stability Pass 2B — Twitch read operations.** Resolve User,
Get Follow Relationship, Get User Clip, and Get User Information now use
the existing Core task continuation. Each task captures one broadcaster
identity for all its Helix calls, then checks that the result still belongs
to the current session before publishing Variables. This preserves existing
lookup outcomes and queue/routine semantics. Poll, Prediction, and Hype
Train reads already use workers. Social Links uses the loaded store; Twitch
write operations were not migrated.

**Suspended (2026-12-11), WIP checkpoint only.** The existing feature branch
preserves the async reads, GUI-thread ownership correction, Soundboard test
synchronization, and Windows diagnostics liveness correction. It is not
accepted or merged. The historical Raid and Twitch Account network-manager
construction crashes remain unexplained; the latest full gate also logged
an unidentified failure before the native exit. Two consecutive clean,
uninterrupted full suites and fresh packaged acceptance on this combined
checkpoint are still required. Local fault logs, test-order ledgers, and
native dumps remain under `.test-tmp/` at the locations cited below. Do not
publish the raw dumps or disposable profiles. The per-executable WER policy
is diagnostic only and remains scoped to the named test executable. Core
Data Integrity resumes separately from accepted Profile Compatibility Pass 1.
Twitch freeze, release promotion, and OBS development remain suspended.

Focused validation with loopback available passed 101 tests and 51 subtests,
including Test Task, Test Run, Quick Actions, and Soundboard with injected
latency and an independent queue. Compound lookups used the original
broadcaster for both requests and discarded results after account replacement.
An earlier focused candidate run exited with `0xC0000005` in the existing Qt
context-menu test; an untouched Pass 2A run exited with the same code during
OBS setup. Those are different stacks, not proof of a shared cause. The
historical native instability remains open, as does the December 7 hang cause.

The isolated Windows package, labeled Automation Stability Pass 2B, ran
four signed-out timer fixtures with disposable data. Resolve User and Get
Follow Relationship published their existing `error` outputs; both compound
lookups reported their expected signed-out failures, and Hub shut down
with exit code 0. Both Windows version fields remain `0.3.0-alpha`.
No authenticated requests were used. Compilation and diff checks passed.

The first uninterrupted candidate suite exited at 13% in the existing Core
HTTP Request test. Process-scoped Windows dumps for that fault and the small
compound-read account-switch reproduction show the same `0xC0000005` read of
`0x8` in `Qt6Core!QEventLoop::exec+0x28`. In the smaller reproduction the
mocked Twitch worker was still waiting: account replacement and the queued
completion had not occurred yet. A hardware write watchpoint identified the
preceding write: Python garbage collection called `SbkDeallocWrapper` and
`QThread::~QThread`, clearing Qt's GUI-thread pointer before another event
loop used it. The same premature pointer clear was also captured on an
untouched Pass 2A test prefix, followed by the same native fault in Core
HTTP Request. The shorter untouched Pass 2A comparison passed its 32 tests;
it had neither of the new compound-read cases. The captures used Windows 11
x64, Python 3.13.14, and PySide6/Qt 6.11.1.

The dispatcher now checks GUI-thread identity directly with
`QThread.isMainThread()` rather than materializing two borrowed `QThread`
wrappers. Construction is explicitly GUI-thread-only, and the queue test
checks both GUI ownership and worker rejection. The corrected 34-test
async-task/HTTP reproduction passed under the native watchpoint, which
observed Qt clearing the thread pointer only at process exit. An isolated
predicate-only probe through the original Core HTTP crash point also passed
on Pass 2A (278 tests) and Pass 2B (280 tests, both with 85 subtests), with
the watched pointer cleared only at process exit. These diagnostic prefixes
are not full regression gates. The correction isolates the observed
premature deletion path, not the origin of every historical
Qt crash or the December 7 live hang. No tests were skipped or weakened.
The first uninterrupted run with the correction passed the previous Core
HTTP Request failure point but stopped after the 37% progress marker with
`0xC0000005` (exit `-1073741819`). The Python fault-handler stack points to
`QNetworkAccessManager(self)` in `RaidPage.__init__` during MainWindow test
setup, the same construction site reproduced on the untouched Pass 4
baseline `3ae13f9`. The new run has no native stack for this fault, so the
same cause as the event-loop failure is not established. The full suite
did not produce a final test/subtest summary. The second full gate and
fresh packaged validation did not run; nothing was committed or pushed.
Fault logs and dumps are retained locally under `.test-tmp/pass2b-debug-*`;
the original full-run log is `.test-tmp/automation-pass2b-full.log`, and the
corrected candidate log is `gate-1.log` under
`.test-tmp/pass2b-final-gates-10f86097a7804634bf187f0470b45fa0/`.

A follow-up ordered prefix under a process-scoped native debugger passed
810 tests and 189 subtests on Pass 2B. The matched Pass 2A snapshot passed
807 tests and 185 subtests with only the known GUI-thread predicate
substituted at runtime; its files were untouched. An unmodified Pass 2A
run again hit the Core HTTP event-loop fault before reaching MainWindow.
Neither of the completed prefixes captured a Raid fault. The historical
Raid construction crash remains unexplained; these prefixes do not clear
the full gate or justify changing Raid ownership.

**2026-12-08 — Resumed Pass 2B regression gates.** Two uninterrupted
`tools/development/run_tests.ps1 -v -ra` runs used separate disposable
profiles, offscreen Qt, and `PYTHONFAULTHANDLER=1`. The first passed all
2,026 tests (exit 0). The second finished with 2,025 passes and one failure
(exit 1): `test_client_falls_back_to_pre_rebrand_relay` still saw
`Connecting` at its three-second deadline. Its loopback log shows the
modern-route 404 followed by HTTP 200 on both the legacy configuration write
and poll. No socket abort was reported, so the older early-close mechanism
is not established for this failure. Neither resumed run had a native exit;
neither reproduced the historical Raid crash, which remains unresolved.
The invocation did not report a separate count of passing subtests. Logs
are in `.test-tmp/pass2b-resumed-gates-111e3fee8eea4c3db7f5279f7e072594/`.
Two consecutive passing gates were not achieved; no fresh packaged
acceptance, commit, push, or merge followed.

**2026-12-09 — Soundboard fallback fixture.** Git blob checks matched the
relay client, listener, early-close helper, and original test to Pass 2A.
Normal timestamped localhost runs on both versions passed 33 tests and
15 subtests and showed the worker publish `Connected` immediately after
the successful legacy poll was read and parsed. A separate probe showed
the installed PySide6 `QTest.qWait` holding Python execution while a
worker was ready. With a temporarily wider interpreter thread-switch
interval, the original test missed the unchanged three-second deadline
on both versions, then reached `Connected` once polling stopped. This
demonstrates a pre-existing test scheduling defect; it does not prove
the exact instruction timing of the earlier full-run failure. The test
now waits on a thread-safe event set by the real worker's `Connected`
notification. The original deadline, status, routing, headers, and
configuration assertions remain; no production relay code changed.

The corrected fallback passed under the same controlled schedule. The focused
Soundboard, loopback HTTP, and async Automation checks passed 57 tests and
19 subtests. The first uninterrupted gate passed 2,026 tests and 561 subtests
(exit 0). The second stopped after the 25% progress marker with Windows
`0xC0000005` (exit `-1073741819`) constructing the Raid page's
`QNetworkAccessManager` during MainWindow setup, before the Soundboard group.
No matching Windows Application Error/Reporting record was found for the
test process. The Python trace matches the historical Raid construction site,
but does not establish the native cause. Logs and exit codes are in
`.test-tmp/pass2b-relay-gates-1f6d0cd8b654494e994727c28d3c1546/`.
The acceptance gate remains blocked; no fresh package, commit, or push.

A 560-case debugger replay through the latest failure region passed 560
tests and 140 subtests, exit 0. It did not reproduce Raid or produce a
native fault stack. Its test order and debugger log are preserved in
`.test-tmp/pass2b-debug-raid-after-relay-fixture-610f8431-d7b0-4745-9a0c-d53505038889/`.
The same 560-case replay with a hardware watchpoint on the GUI-thread
slot passed 560 tests and 140 subtests (exit 0). The watchpoint armed and
recorded no write during the run; Raid did not fault. This does not prove
that the historical Raid fault shares or does not share the earlier
thread-ownership mechanism. See `.test-tmp/pass2b-debug-raid-gui-thread-watch-66c154d6-88fc-42e9-b03f-3b210634d0d9/`.

**2026-12-11 — Unattached full gate with Windows Error Reporting.** A
per-executable LocalDumps entry scoped Windows minidumps to a uniquely
named copy of the same Python 3.13.14 interpreter, using the existing
virtual environment and a disposable profile. The uninterrupted run
finished with 2,025 passes, 561 passing subtests, and one failure (exit 1).
MainWindow and Soundboard passed. Raid did not crash and no dump was
created. The Windows single-instance forced-termination test saw `Active`
instead of `Abnormal` after the owner process exited. The test and its
diagnostics code match Pass 2A. The Windows liveness probe currently uses
`os.kill(pid, 0)`; in this CPython runtime zero is `CTRL_C_EVENT`, and
the Windows branch calls `GenerateConsoleCtrlEvent`, not a liveness
query. This establishes a separate diagnostics defect, not the precise
console conditions that exposed it on this invocation or any cause of
the historical Raid crash. No product code was changed. The log and exit
code are in `.test-tmp/pass2b-wer-gates-3e44a9fc0e96452090e82df4b49575ce/`.
The second gate and fresh package remain blocked.

**2026-12-11 — Windows diagnostics liveness correction.** Diagnostics now
opens Windows processes with synchronization and limited query access, checks
exit state without waiting, and compares creation time with the existing
marker timestamp before treating a live PID as the previous owner. Access
denial or unavailable identity stays `Unknown`; a missing marker is `Clean`,
a verified owner is `Active`, and a stale marker from an exited or replaced
owner is `Abnormal`. No process signal, marker format, or mutex change is
required. The forced-termination test now waits for the real test owner PID
reported by the child, not the Windows venv redirector PID. A local probe
verified that those PIDs differ with the standard venv launcher. These
corrections are separate from the unresolved Raid native access violation.

The standard focused run passed 69 tests and 21 subtests, including the
Soundboard and Automation checks. The WER-enabled interpreter independently
passed 30 diagnostics and single-instance tests and six subtests. The first
uninterrupted full gate reported a MainWindow failure marker, then exited
with `0xC0000005` (exit `-1073741819`) during construction of the Twitch
Account page's `QNetworkAccessManager`, after the 31% progress marker. It
did not reach a pytest summary or print the earlier failed assertion. This
is not the Raid constructor call site; their native causes have not been
established. No matching WER event or local dump was produced despite the
per-executable policy. The fault-handler log is in
`.test-tmp/pass2b-liveness-final-49fe34faa94c486787cb26e327c141e4/`.
The second full gate and fresh packaged acceptance were not run.

**2026-12-06 — Hub 0.4 Twitch feature freeze declared.** The approved
[roadmap](STREAMHOUSE_MASTER_REFERENCE.md#approved-hub-04-twitch-completion-order)
is complete through Twitch acceptance and freeze. No confirmed Twitch defect
blocks the freeze. The [permanent runbook](hub/twitch-final-acceptance.md)
records the remaining live gaps and explicit deferrals. The targeted freeze
check passed 157 tests and 73 subtests, and the latest production gate passed
2,018 tests and 551 subtests. This is not a release sign-off or authorization
to begin OBS development.

**2026-12-06 — Twitch credential lifecycle diagnostics accepted and integrated.**
At 11:07 a.m. Edmonton time, the session log records a broadcaster channel API
401, a queued recovery, and the broadcaster reauthorization-required warning.
The old warning did not identify the failing stage or Twitch's reason. Later
auth-state changes do not prove that renewal succeeded or that saved credentials
were deleted. No authentication defect was established from this incident.
The existing auth service now logs fixed broadcaster/bot outcomes for renewal,
reactive recovery, restoration, and a pending credential retry. It distinguishes
replacement validation, protected-store persistence, and deferred validation;
routine successful maintenance validation remains quiet. Authentication and
storage behavior are unchanged. Mocked tests cover both roles, restore without
renewal, recovery failures, and stale callbacks. The focused Twitch auth,
service, and Account tests passed (101 tests, 38 subtests) with local loopback
access and a disposable profile. The uninterrupted repository regression at
`6f5f81f42796cf523ccb57b09f61658b5e112eaa` passed 2,018 tests and 551 subtests
(exit 0; no failures, errors, skips, or native exits). That exact Windows build
passed signed-out packaged acceptance with a fresh disposable profile: the
Dashboard showed `Version 0.4.0-alpha — Twitch Credential Lifecycle Diagnostics`,
both accounts showed Not connected, no credential outcome was logged, and the
application shut down cleanly. Windows product and file versions remained
`0.3.0-alpha`. Authenticated credential lifecycle acceptance subsequently
passed for both roles on December 6: each replacement was naturally renewed,
validated and saved, and the diagnostics build subsequently restored and
validated both saved credentials on the same streaming data profile without
reauthorization. Account health showed connected Auth/API, Chat and broadcaster
EventSub. See the [Twitch acceptance runbook](hub/twitch-final-acceptance.md)
for timestamps, the intervening launcher caveat and remaining live checks.
No authorization failure was forced.

**2026-12-06 — Twitch live acceptance reconciled.** The three session audits
verified inbound Chat, unexpected EventSub recovery with subsequent event
delivery, and two Daily Yogurt redemption-to-Counter credits. The maintainer
separately confirmed manual Chat Send, bot sign-out and reauthorization,
Stream Information updates and conflict handling, Polls and Predictions,
Snooze and Run Ads, and clip creation. These results are not an exhaustive
matrix of variants. Automated regressions cover broadcaster EventSub continuity
during bot changes and Twitch task/service sender routing. In live logs,
neither uninterrupted broadcaster EventSub across an exact bot change nor
the attribution of a confirmed bot write to a specific routine could be
established. Both exact checks are deferred for 0.4, not marked as live passes.
See the [reconciled runbook](hub/twitch-final-acceptance.md).

**2026-12-06 — Unresolved Automation trigger visibility accepted and integrated.** Routines
now count and show every saved trigger link. An unresolved link has no loaded
definition; a known trigger whose provider is disabled or unavailable remains
a separate state. Remove Trigger can explicitly unlink a selected unresolved
reference after confirmation. Nothing is pruned, restored, or relinked on
load, and valid trigger execution is unchanged. Existing Twitch and OBS event
editors show their fixed event as a heading instead of a disabled selector.
Historical evidence identifies all four previously audited orphan links in
quarantined Twitch stores. The archived files use the same schema version as
the live store; current validation can read three archives with today's
routine links, and rejects the fourth for a separate unlinked entry. This
does not establish the original failure of each historical validation.
The original scoped regression passed 145 tests and 29 subtests. The first
acceptance gate found one regression: the OBS card builder no longer returned
its provider-unavailable warning directly, although the list still showed it.
`11a26766af766f6b94799b12430604ba40100561` restores the builder contract and
keeps one warning in the list. The original failing assertion was unchanged.
Focused correction validation passed 34 tests and 6 subtests. The first
correction run stopped after 550 passes with `0xC0000005` constructing the
Twitch Account Qt network manager, after the corrected OBS test passed. The
adjacent test pair passed on both unchanged Develop and the feature checkout.
One uninterrupted retry passed **2,015 tests and 544 subtests**, exit 0;
compilation and `git diff --check` passed. The historical native crash cause
remains unconfirmed.

Signed-out packaged acceptance used a disposable profile only. Cancel kept
all four links, and confirming a single synthetic unlink reduced the count
to three and persisted after restart. The saved routine ID, tasks, valid
trigger definitions, other routines, queues, and module settings were
preserved. On the rebuilt package from `11a2676`, the OBS card showed one
Unavailable badge, the unresolved card remained distinct, and both fixed
event headings and clean shutdown were verified. No production data or
authenticated Twitch behavior was changed or tested.

**2026-12-03 — Twitch final acceptance preparation.** Passes 1–4 and the
credential retention, Chat Send, bot transport, and Qt ownership corrections
are integrated. The latest production-code gate passed uninterrupted
(2,013 tests and 544 subtests); the one-time Pass 4 exception does not carry
forward. The historical native `0xC0000005` remains separately tracked with
its cause unconfirmed. The [final acceptance runbook](hub/twitch-final-acceptance.md)
groups outstanding live checks by impact and distinguishes prior automated
and signed-out evidence from authenticated results. Preparation is not live
acceptance or a feature-freeze decision.

**Ad Manager restart safety accepted as a 0.4 limitation, not resolved.**
Mocked service reconstruction demonstrated that a new instance can submit
another commercial during a previously known cooldown or after an ambiguous
commercial; a fresh eligible schedule can permit a second Snooze. The mock
establishes local request eligibility, not that Twitch would accept a second
commercial. An ad schedule cannot identify a specific earlier write or
recover its commercial cooldown. Hub retains its in-process guards and
no automatic retries; no ad safety state is persisted. Restart is not
reconciliation. Check Twitch before retrying and do not rerun an ad routine
just because Hub restarted.

**2026-12-03 — Twitch Bot Transport Continuity integrated; signed-out
packaged acceptance passed.**
Bot auth previously used the full Twitch disconnect/reconnect. That closed
both EventSub sockets, cancelled pending broadcaster registration, and
restarted the local listener. The injected bot sign-out regression reproduced
the loss before the fix. Chat and broadcaster activity now have separate
socket ownership even when the broadcaster authorizes both. A bot identity
change replaces only chat; a healthy same-account reauthorization keeps it,
while an unhealthy chat session can reopen without touching broadcaster
activity. Socket generations and pinned auth slots reject retired callbacks.
No scopes, credential-storage rules, task IDs, or event catalog entries
changed. Focused validation passed 171 tests and 46 subtests. The uninterrupted
full regression run passed 2,013 tests and 544 subtests (exit 0; no failures,
skips, or native exits). Python compilation and `git diff --check` passed.
At integration, the focused gate again passed 171 tests and 46 subtests.
The bounded review found no blocker: bot handoffs keep broadcaster
registrations intact, native transfers retain subscriptions, fresh sessions
register only their own transport, and retired callbacks do not dispatch
Automation. The historical native crash remains unresolved.

The isolated Windows package from
`a45e7d0782d2d2092c244b6a9ed867744d4fcb8d` showed
`Version 0.4.0-alpha — Twitch Bot Transport Continuity` on the Dashboard.
Both Windows version fields were `0.3.0-alpha`. With a fresh disposable
profile, both Account cards showed Not connected and Live showed an empty
activity feed and disabled Send. The test instance exited cleanly without
leaving credential files or crash artifacts. No authentication or live
Twitch actions were performed. Authenticated bot change, sign-out and
reauthorization, including broadcaster delivery and reconnect continuity,
remain to be verified against Twitch.

**2026-12-03 — Twitch Chat Send responsiveness integrated; signed-out
packaged acceptance passed.**
The manual broadcaster composer called the blocking Helix send directly
from the GUI slot. With an injected delayed response, a pending Qt timer
could not run until that call returned. The current composer submits one
message at a time through the existing Qt worker pool and leaves the editor
usable. The request is tied to its broadcaster and connection/auth session.
An earlier slash action retains priority, and the successful completion
clears only the unchanged submitted draft. Failures keep the draft and
report the existing error; stale results cannot alter a new session's UI.
Queued work is cancelled at shutdown. An already-issued POST is not retried
or recalled. No live Twitch writes were made.

The focused MainWindow gate passed 18 tests and two subtests; the related
service, authentication, input, and Wiki gate passed 132 tests and 52
subtests. The first full run completed with 2,007 passes, 541 passing
subtests, and two failures in older composer fixtures that still mocked
the synchronous wrapper. The fixtures were updated to assert the same
behavior at the Helix boundary, without production changes between runs.
The final uninterrupted gate passed **2,009 tests and 541 subtests**,
exit 0, without failures, errors, skips, or native exits. Compilation and
`git diff --check` passed. The focused acceptance rerun passed all 18
composer tests and two subtests without touching live Twitch.

The isolated Windows package from
`78ca3c4dcd5a0dcc7ffdc244dfdd2dd77cd2f20e` displayed
`Version 0.4.0-alpha — Twitch Chat Send Responsiveness` on the Dashboard.
With a fresh disposable profile, Live → Twitch Chat displayed the
disconnected prompt and the composer with its message field and Send
disabled. The isolated session exited normally, leaving no credential
files, crash artifacts, or test processes. No authentication or live
Twitch write was performed. Authenticated delivery remains outstanding;
the historical native crash cause remains unconfirmed.

**2026-12-03 — Native regression gate stabilization (separate from Twitch
credential retention).** The historical Windows access violations happened
in both MainWindow deferred deletion and Qt network-manager construction.
Untouched builds reproduced both sites, but the available Python stacks do
not identify a common native cause. The earlier OBS application-type abort
and the fault-handler state leak are distinct issues.

A matched 12-test MainWindow replay on `816e240` showed four combo-box
popup containers and one hidden AI workspace surviving each native window
destruction. The AI workspace was a parentless application widget; parenting
it to MainWindow while keeping it hidden fixes this product ownership
defect. The replay also showed detached Qt menu bars surviving the
fixture's window-specific deletion and `processEvents()`. A minimal
generated-UI probe showed that a deferred-delete drain then removed the menu
bar. The MainWindow fixture now drains those pending deletions before
releasing test data and patches. Neither correction changes Twitch or OBS
behavior.

The preceding Live Workspace test module independently left 25 top-level
widgets (including popups) at the first MainWindow setup. It now closes
and destroys only newly created standalone test workspaces, panels, and
dialogs, leaving pre-existing widgets alone. That comparison reached the
same MainWindow setup with zero top-level widgets. The fixed 12-test
MainWindow sequence also finished each fixture with zero top-level widgets.
The two MainWindow regressions failed before their fixes and passed
afterward. The focused ownership/Account run passed 18 tests and four
subtests; the matched MainWindow replay passed 12 tests and four subtests;
the Live Workspace to MainWindow sequence passed 31 tests. These establish
specific product and fixture lifetime defects, not that any one defect
caused the historical access violations.

The full suite on the stabilization worktree passed uninterrupted:
**1,993 tests and 529 subtests**, exit 0, with no failures, errors, skips,
or native exits. The run used the standard test wrapper with offscreen Qt
and fault handling enabled on Windows 11 build 26300, Python 3.13.14,
and Qt/PySide6 6.11.1. It passed the previously implicated teardown and
network-manager setup cases in their normal order. Python compilation
and `git diff --check` also passed. The full log is retained in
`.test-tmp/native-regression-uninterrupted.log`.

**2026-12-03 — Stabilization acceptance.** Bounded review found no blocker
in the three demonstrated corrections: ownership of the hidden AI
workspace, MainWindow fixture deferred deletion, and disposal of standalone
Live Workspace test widgets. Those defects are resolved. The repeat
uninterrupted gate passed **1,993 tests and 529 subtests**, exit 0, with no
failures, errors, skips, or native exits and no partitioning. The repeat
log is retained in `.test-tmp/native-regression-acceptance.log`. These two
clean runs confirm the gate passed on this stabilization change; they do
not establish the historical `0xC0000005` root cause, prove permanent
resolution, or clear the separate credential-retention branch's gate. If
the native fault recurs, capture a process-scoped native stack at the fault
instead of repeatedly retrying the suite.

**2026-12-03 — Twitch credential retention integrated; signed-out
packaged acceptance passed.**
Startup validation, periodic maintenance, and API 401 recovery no longer
delete protected credentials on network, API, or ambiguous failures.
Hub keeps a still-valid session where it can; it suspends unvalidated or
explicitly rejected tokens and retries temporary failures with the existing
maintenance timer. Confirmed rejection requires reauthorization but retains
the encrypted file. Successful refresh rotation is saved for the same
identity; if validation is temporarily interrupted, a known identity's
rotated grant can be saved without activating it. Explicit sign-out clears
only its own store, and stale workers cannot save after sign-out or identity
replacement. No scopes, schedules, or token-file formats changed.
Injected failures, Windows DPAPI restart recovery, Account presentation,
and existing Twitch transport paths passed focused validation (131 tests,
43 subtests); the separate MainWindow auth slice passed six tests and five
subtests. Compilation and diff checks passed. The feature-only uninterrupted
run did not pass: Windows raised an access violation in MainWindow setup while
constructing the Raid page's `QNetworkAccessManager`, a site that also
failed on an earlier untouched baseline. The matching site does not establish
the cause of that run. The isolated Windows build from
`dfbd6baeda043bfba25af104ad36688d7e93d27a` passed signed-out acceptance:
the Dashboard build identifier and both disconnected Account cards matched
before and after restart with the same disposable profile, and both sessions
shut down cleanly. Authenticated Twitch validation remains outstanding;
no live Twitch test or intentional production disconnect was performed.

The combined integration with the accepted Qt ownership and teardown fixes
at `f6acb3f4bd64e32c36c717f4837bd3cfc07bd509` passed the full suite
uninterrupted: **2,001 tests and 539 subtests**, exit 0, with no failures,
errors, skips, or native exits. Python compilation and `git diff --check`
passed. No prior regression-gate exception was applied. The run is recorded
in `.test-tmp/credential-retention-combined-regression.log`. The historical
`0xC0000005` root cause remains unconfirmed.

**Twitch Pass 4 — Stream Information; signed-out acceptance passed and merged into `develop`.** Core Live
hosts the optional Twitch Stream Information dock through the existing module
registry. Twitch owns the form and shares the existing channel API operations
with Automation. Authoritative Helix reads underpin the published view;
`channel.update` v2 triggers reconciliation without creating new Automation
events. An in-memory draft is kept separately for each broadcaster. Apply
checks for same-field changes, sends only the intended fields and individual
label toggles, and verifies the outcome with a read-back. No new OAuth scopes,
schemas, task IDs, or trigger IDs were added. The saved Channel Information
page is unchanged. See the [Twitch guide](hub/twitch.md#stream-information-pass-4)
for the offline checklist and limits.

The Pass 4 focused runs passed 263 tests and 16 subtests. The uninterrupted
full gate passed 1,970 tests and 518 subtests (exit 0; no failures, errors,
skips, or native exits). All 10 changed Python files compiled and Git diff
checks passed. Mocked coverage includes the exact PATCH fields, account
replacement, stale reads and searches, EventSub reconciliation, local
drafts, partial verification, and Qt teardown. All 39 Twitch tasks and 42
trigger entries remain. No live Twitch writes were performed. This run
predates the final polish. The historical native `0xC0000005` remains open.

The Pass 4 UI polish keeps the same draft, conflict, and write verification
paths. The dock now has a compact published card, cover art with a fallback,
a live title counter, a screen-bounded click-to-select category dropdown,
and removable tag cards. Category search is debounced; Enter never selects
or applies changes. The polish uses the existing Search Categories call and
adds only a read-only category-by-ID lookup for the published cover. No new
permissions or saved-data formats were added. See the Twitch guide for the
signed-out acceptance checklist and its limits. The final polish gate passed
273 focused tests and 16 subtests, then 1,980 tests and 518 subtests in one
uninterrupted run (exit 0; no failures, errors, skips, or native exits).
All six changed Python files compiled and Git diff checks passed. This gate
does not cover the later Chat and small-window corrections.

The follow-up visual polish replaces the dock's duplicate heading and routine
status notices with compact bordered editor sections, and shows the selected
category with its artwork separately from the published category. It restores
native tab stacking in Core Live without changing saved dock IDs or the
default split layout. Narrow Twitch Chat docks place the message field above
the Variable Picker and Send; wider docks keep the composer on one row.
No Twitch service, authorization, draft reconciliation, or Automation behavior
changed.

The final focused gate passed 225 tests and 33 subtests. The first complete run
of the final code passed 1,983 tests and 518 subtests, but the unchanged
Soundboard legacy-relay test failed with Windows socket error `10053` after a
local HTTP 404 (exit 1; no native crash). The individual test passed three of
three attempts on both the edited checkout and the untouched `3ae13f9`
baseline. No relay behavior or test expectations were changed.

**2026-12-02 — Pass 4 gate investigation (relay).** The unchanged legacy-relay
test double sent a modern-route 404 without reading the configuration PUT
body. The Hub client only switches to a legacy route after receiving the
HTTP 404; a socket abort instead leaves it waiting for the relay. A controlled
loopback probe sent the headers, waited for the 404 and accepted socket close,
then sent the body. The HTTP status read reproduced `WinError 10053` for both
the PUT and POST on untouched `3ae13f9` and on the edited checkout before
the fixture correction. This confirms a pre-existing, Windows-sensitive
fixture race, not a new Pass 4 regression; the saved full-run log does not
prove that exact socket ordering. Only the legacy test double was changed:
it uses the existing bounded early-response drain for PUT and POST. The
regression now requires the original 404 JSON and observes the started drain
and subsequent socket close. The hosted relay and Hub client are unchanged.
The ordinary baseline Soundboard module passed 32 tests/13 subtests; the
corrected combined Soundboard, loopback, Stream Information, Chat, and Live
workspace gate passed 132 tests/43 subtests.

The uninterrupted retry stopped after 571 completed tests with Windows access
violation `0xC0000005`. The fault-handler log places it during MainWindow
setup for `test_live_chat_starts_local_reply_decision`, while constructing
the Raid page's `QNetworkAccessManager`. The preceding and active tests
passed together on both the edited checkout and the untouched baseline;
the stack location does not establish the cause. These two runs did not
clear the full regression gate. The historical native crash remains open.

**2026-12-02 — Pass 4 gate investigation (native).** The original suite
order was replayed through the failing test in separate processes, first on
untouched `3ae13f9` and then on the edited checkout. The baseline reproduced
`0xC0000005` after 486 tests and 123 subtests, in setup for
`test_activity_filter_sync_retains_cards_that_remain_visible`, at the exact
same Raid page `QNetworkAccessManager` construction as the edited full run.
The preceding MainWindow, Raid page, and Raid network manager were reported
destroyed; the event-listener count and active global Qt pool were zero.
The sampled top-level widget count grew from 71 to 101 across the last six
baseline setups, with one Python thread at each sample. This establishes
pre-existing instability at the same construction site, not the mechanism
behind the access violation or the significance of that widget count.
Archived Account construction traces failed at its separate network manager
and are consistent with a history of similar failures, not proof of a shared
cause. No Qt/production code was changed in this investigation.

The edited replay completed its targeted prefix (572 tests, 134 subtests,
exit 0), including both the baseline's crash case and the original edited
crash case. At the same two setup boundaries, both runs counted 95 then 101
top-level widgets. The observed accumulation is not specific to the polish;
the comparison does not measure crash frequency. No additional whole-suite
run was used to chase the deferred crash. The full regression gate remains
open. The diagnostic logs are retained under `.test-tmp`.

**2026-12-02 — Final Pass 4 acceptance correction.** The user reported the
other manual checks passed, with excess vertical space above and below the
Chat composer as the remaining layout issue. The Chat history now gets the
vertical stretch; the composer stays at its one- or two-row height and
updates its size hint when it reflows. A MainWindow regression reproduced
the original gap (203 pixels assigned to a 46-pixel composer) and now checks
the bottom anchor, history growth, tab switching, and narrow/wide floating
layouts without losing an unsent draft. The final isolated package uses the
build-time Dashboard label `Version 0.4.0-alpha — Twitch Stream Information
(Pass 4)`; release metadata remains `0.3.0-alpha`. The follow-up packaged
check found the small-window case documented below.
The focused acceptance gate passed 316 tests and 53 subtests without a
native exit. Changed Python files compiled and the Git diff check passed.
No new full-suite run was used for this layout correction; the documented
full regression gate remains open.

**2026-12-02 — Small-window Pass 4 correction.** The packaged Chat spacing
check passed at normal size but exposed overlapping tabs and composer controls
at approximately 858 × 437. Qt was squeezing the Live dock host below the
native dock layout minimum. The Live dock viewport now scrolls only when
needed instead of shrinking the dock tree below that minimum. The workspace
controls stay fixed; the main window minimum, existing dock IDs and state,
and bottom-anchored responsive composer are unchanged. The focused gate
passed 31 tests and four subtests, including landscape 858 × 437, 520 × 360,
portrait resizing, access to the composer, and preservation of a draft.
Changed Python files compiled and Git diff checks passed.

The uninterrupted full attempt collected 1,990 tests and stopped after
483 passes at `test_accepted_slash_action_clears_input_without_sending_raw_chat`
with `0xC0000005` in the MainWindow fixture's deferred-delete cleanup. The
ordered replay on the unmodified `0ee004e` package source reproduced that
same exit, in the same test and cleanup call, after the same 483 passes.
This establishes that the failure occurs without the viewport correction;
it neither establishes the native root cause nor clears the full gate.
The edited replay completed the same ordered prefix: 489 tests and 125
subtests passed. This supports proceeding to isolated signed-out acceptance,
not treating the interrupted full suite as a pass.

**2026-12-02 — Pass 4 acceptance and integration.** Signed-out Windows
acceptance passed on the isolated package built from
`fd99b64e6e0ab62d9053a8a779441136bc826bba`. At 858 × 437, scrolling
exposed the stacked Chat controls without tab overlap; tab switching,
floating/redocking, Portrait mode, the Dashboard label, and clean shutdown
were also verified. No Twitch writes were made. The user accepted that
commit and explicitly authorized a one-time integration exception because
untouched `0ee004e` reproduced the same native crash at the same teardown
call. The feature was fast-forwarded into `develop`. The final full suite
**did not pass**; the focused and ordered-prefix passes do not replace it.
Track the unresolved native MainWindow teardown crash separately. Live
broadcaster authorization, Helix read/search/artwork and writes with
read-back, and EventSub delivery and reconciliation remain unverified.
Final Twitch functional acceptance and OBS development review have not begun.

**Twitch Pass 3 — Engagement UI and Activity Feed; offline accepted and merged into `develop`.**
The Twitch workspace adds Polls, Predictions, and read-only Hype Train in
the Engagement tab. The broadcaster's current or latest results come from
the existing Helix services. The page reconciles on open, reconnect while
visible, manual refresh, and countdown expiry, and projects subsequent
EventSub notifications without emitting new Automation events. Polls and
Predictions share their existing service and a per-broadcaster, per-family
in-flight write guard with Automation. Management controls require the
corresponding existing scopes; resolution also requires a named winning
outcome and confirmation. Live Activity adds lifecycle entries and Hype
Train level advances, not routine progress. No new scopes, persistent data
schema, task IDs, or trigger IDs were added.

See the [Twitch guide](hub/twitch.md#engagement-pass-3) for the offline checklist
and live-verification limits. Manual offline acceptance passed for the Windows
build from `fafef1662b600c722caa6d186dae6a3e22d648be` (product and file version
`0.3.0-alpha`). On 2026-12-01, `develop` fast-forwarded from
`c35c56038e55cda718a6e63f8a2d41d3dc9fbfbe` to that accepted implementation.
The final integration gate passed 267 focused tests and 39 subtests, followed
by 1,946 tests and 518 subtests in one uninterrupted repository-wide run
(exit 0; no failures, errors, skips, or native exits). Compilation of all 12
changed Python files and Git diff checks passed. Automated coverage includes
permissions, management and uncertain writes, stale responses, account
replacement, EventSub ordering, countdown reconciliation, feed filtering,
and worker teardown. All 39 Twitch tasks and 42 trigger entries remain.
No live Twitch writes were performed, and authenticated Twitch behavior remains
unverified. The historical native `0xC0000005` is unresolved and deferred.

**Twitch Automation Pass 2B — offline accepted and merged into `develop`.**
Fifteen approved tasks bring the Twitch executable catalog to 39 with no
new triggers or storage schema. See the [Twitch guide](hub/twitch.md#general-purpose-twitch-automation-pass-2b)
for IDs, menus, scopes, shared service ownership, routine outputs, and the
offline checklist. Just two new permissions are requested:
`moderator:manage:shield_mode` and `clips:edit`. Authenticated live
operations remain unverified. No live Twitch write was performed.

Validation passed 425 focused tests and 168 subtests, including 66 new
general-task cases and one new Raid page regression. The full gate passed
1,889 tests and 501 subtests uninterrupted (exit 0; no failures, errors,
skips, or native exits). All 15 changed Python files compiled and Git diff
checks passed. The historical native Qt crash remains unresolved.

Pass 2B offline acceptance found two follow-up defects. Test Selected and
Test Routine now describe all 14 new Twitch writes, plus the missing older
Shoutout, Poll, and Prediction write warnings. No execution path changed.
An explicit Hub `STREAMHOUSE_DATA_DIR` now isolates window, dock and other
Hub Qt preferences in that folder's `hub-ui.ini`, without native fallback.
The normal store and Streamhouse AI are unchanged. Packaged offline
acceptance passed on `add232197955d777cfae75fb320ecef0ef65b185`; live Twitch
writes remain unverified.
The follow-up passed 325 focused tests and 84 subtests (38 new cases), and
the uninterrupted full gate passed 1,927 tests and 501 subtests (exit 0,
no failures, errors, skips, or native exits). Python compilation and Git
diff checks passed.

The final-merge attempt stopped on five subtest failures in one MainWindow
uptime test. A controlled clock boundary reproduced all five on both
unchanged `develop` and the accepted feature commit: the mock added 42 to a
real floating-point monotonic reading, which could subtract back to just
under 42. The test now supplies exact start and end readings and verifies
that 41.875 still displays as 41 completed seconds. Production is unchanged;
the prior packaged acceptance remains applicable. The boundary and related
checks passed 36 tests and eight subtests. The uninterrupted full gate then
passed 1,927 tests and 501 subtests (exit 0; no failures, errors, skips, or
native exits). Compilation and Git diff checks passed. The historical
Windows access violation remains unresolved.

On 2026-11-30, `develop` fast-forwarded from
`ccf3dd4c82b7c10588b6e1fbcade95335cae3724` to
`c823555ab4676c217df2d3ae105bb14a221a0cad`. Final validation passed 326
focused tests and 92 subtests, then 1,927 tests and 501 subtests in one
uninterrupted repository-wide run (exit 0; no failures, errors, skips, or
native exits). All 20 changed Python files compiled and `git diff --check`
passed. The regression runner was
`tools/development/run_tests.ps1 -PytestArgs @('-v','--tb=short',...)` with
offscreen Qt, disposable Hub profiles, and JUnit output. The restricted run
was stopped after
Windows denied loopback connections; the complete gate ran with localhost
access. The focused run selected the Twitch task, settings/window, editor,
lifecycle, and uptime tests. The historical
`0xC0000005` remains unresolved and deferred. No authenticated Twitch writes
were tested.

**Twitch Automation Pass 2A — complete and merged.** `develop` was
fast-forwarded to the accepted implementation
`95b3b241cd4e9eb7d56d0555e88449f0000d48e0`.
The eight tasks bring the executable Twitch catalog to 24 with no new triggers:
Create Poll, End Poll, Get Poll Information, Create Prediction, Lock Prediction,
Resolve Prediction, Cancel Prediction, and Get Prediction Information.
Poll and Prediction operations share a Twitch-owned service for later
Engagement reuse; no new data is persisted. See the [Twitch guide](hub/twitch.md#poll-and-prediction-automation-pass-2a)
for inputs, scopes, outputs, and failure handling.

Manual offline acceptance passed on the isolated Windows build from that
commit (product and file version `0.3.0-alpha`). Authenticated live Poll and
Prediction operations remain unverified; no live Twitch writes were performed.
On 2026-11-30, final integration focused validation passed 224 tests and
39 subtests, including all 66 new engagement cases. The full gate passed
1,822 tests and 486 subtests in one uninterrupted process (exit 0; no
failures, errors, skips, or native exits). All 10 changed Python files compiled
and Git diff checks passed. Historical native Qt instability remains unresolved.

**Latest user-confirmed stabilization acceptance:** the Automation queue
correction resolved the responsiveness incident involving 109 simultaneous
audio playback requests; Hub shrinks when moved to a smaller display and
mixed-DPI/multi-monitor resizing passed. Broadcaster and bot sign-out and
reauthorization both passed, connection/token behavior appeared stable
across two recent streams, Counters worked live, and the HTTP early-close
correction was accepted and integrated.

**Still unverified or deferred:** live Ad Manager acceptance, forced Twitch
token expiry, and recovery from an unexpected disconnect were not specifically
demonstrated. Advertisement uncertainty remains in memory only. Historical
native `0xC0000005` remains unresolved and is deferred unless it resurfaces.

**Twitch Ad Manager reliability — Phase 1 (merged into `develop`).**
The compact Live → Chat controls and remembered 30–180-second duration
(default 180) are unchanged. No OAuth scopes were added.

| Capability | Verified behavior and limits |
| --- | --- |
| Read schedule | Helix GET `/channels/ads`; broadcaster `channel:read:ads`. Empty/failed responses no longer present an actionable stale schedule. UTC countdowns accept Unix seconds and RFC3339. |
| Snooze | Helix POST `/channels/ads/schedule/snooze`; broadcaster `channel:manage:ads`. The UI requires a known upcoming automatic ad and a remaining snooze. The returned schedule is applied immediately and then refreshed. |
| Run Ads | Helix POST `/channels/commercial`; broadcaster `channel:edit:commercial` and an eligible live channel. Success comes from Twitch, not worker submission. Only Twitch's returned `retry_after` sets the local cooldown; the schedule does not establish a cooldown. |
| Ad start | The existing authenticated WebSocket subscribes to `channel.ad_break.begin` v1 with `channel:read:ads`. Delivery uses the existing EventSub message-ID deduplication; reconnect cannot recover missed events. |
| Ad warnings/end | The existing 5/3/2/1-minute warnings are estimates derived from the schedule; Ads Ended is estimated from the EventSub start and duration. Neither has an independent Twitch EventSub notification. No new triggers or schedule-change notification were added. |

Mocked requests demonstrated a repeated POST after an ambiguous failure, a
45-second Twitch cooldown incorrectly raised to 480 seconds by a schedule
refresh, and active-ad state surviving offline. Ad POSTs no longer replay on
failure; one write at a time is allowed across Ad Manager and Automation.
Schedule revisions and account/request guards prevent old responses overwriting
new state. Worker results use receiver-owned Qt slots and are ignored after
shutdown or account replacement. Ad triggers use the existing deferred
Automation queue rather than running routines inline from the UI clock.

Twenty retained session logs and eight log entries in four support bundles
contained no ad-specific error markers; two session log entries concerned
general channel API authorization recovery, not a proven Ads failure. Still verify
the broadcaster's granted scopes, eligibility and actual ad schedule on an
authorized test profile. A lost write response can leave the result unknown;
check Twitch before retrying. No live commercial, snooze, or reauthorization
was performed during this audit. See the
[Twitch Ads API](https://dev.twitch.tv/docs/api/reference/ads) and
[Ad Break Begin contract](https://dev.twitch.tv/docs/eventsub/reference/channel#channel-ad-break-begin).

Offscreen validation: 479 focused tests and 97 subtests; 1,718 tests and
427 subtests in one uninterrupted full suite, with no failures, skips, or
native Qt exits. The new regressions cover non-replayed writes, cooldown
preservation, stale schedule rejection, snooze eligibility, warning deduplication,
account changes, and late worker completion. Compilation and diff checks passed.

Merge review blocked integration after reproducing a Snooze race: a failed or
empty schedule read was ignored while Snooze was pending, then a timed-out POST
cleared the UI's pending flag without invalidating the cached schedule. This
restored the old countdown and enabled a possible duplicate manual Snooze.
The fix invalidates cached eligibility and advances the schedule revision
on failed writes. It distinguishes explicit rejection from an unknown outcome
and never replays the POST. Only a valid schedule requested afterward for the
current broadcaster and token can restore eligibility. That read does not
prove whether the earlier write succeeded. Deterministic regressions cover
callback ordering, obsolete reads, reconciliation, and continued write safety.
Offline packaged acceptance applied to `0fa9871cd6a1dc7b8d7e817a23b4f183cf934b39`
only; the corrected build awaits acceptance. No real Twitch Snooze, commercial,
or authenticated live ad timing was verified.

Snooze blocker revalidation: 253 focused tests and 100 subtests passed. The
first full run exited with Windows access violation `0xC0000005` at
`test_first_message_editor_shows_shared_raid_suppression_settings`, after
542 logged test passes. The dialog/lifecycle check passed on both the accepted
commit and the correction (3 tests each); the native cause is unverified.
The unchanged full-suite retry passed in one process: 1,724 tests and 444
subtests, no failures, skips, or native exits. Compilation and diff checks passed.

The next merge review reproduced the same pending-to-failure defect in Run Ads.
When a commercial POST timed out, the shared pending flag cleared but stale
schedule data and both write controls became actionable. Failed and empty reads
while the write was pending reproduced it; the new regression also covers a
valid concurrent read, a late read, and no concurrent read. Offline packaged
acceptance of the Snooze follow-up (`a20e7778dccc756da798d3600b6f001a735ea3d8`)
applies only to that earlier build.

Both writes now use the same in-memory pending and failure checks in
`AdsService`, including calls from Automation. Explicit rejections display
Twitch's reason. Ambiguous writes invalidate the shared schedule, disable
both actions, and are never replayed. A valid read initiated after the failure,
for the current broadcaster and token, can restore Snooze where eligible.
Commercial success preserves the exact returned `retry_after`; a schedule
read never changes that known deadline. After an ambiguous commercial (or
a commercial 429), Twitch's schedule cannot confirm the original stream's
remaining cooldown or rule out a write still being processed. Hub keeps Run
Ads disabled until it sees a different confirmed stream with no ad recorded;
it does not guess a timeout. The guard is in memory, not persisted across
Hub restarts. Neither a fresh read nor the new-stream reset adjudicates the
earlier write's outcome. No live writes or live eligibility timing were tested.

Shared write-safety validation: 284 focused tests and 121 subtests passed.
An earlier focused run exposed an old cooldown test that set only a widget
flag; its setup now uses the production live-state path, with the assertions
unchanged. The early full run was stopped after that test issue. The final
uninterrupted run passed 1,731 tests and 461 subtests with no failures,
errors, skips, or native exits; the historical Qt access violation did not
recur. Python compilation and `git diff --check` passed.

Final merge review on `8438368` exposed an A → B → A bypass: different
credentials replaced the entire ad state. Returning to A in its original
stream discarded a still-unresolved commercial cooldown and allowed a second
write to mocked Helix. The new regression failed both A → B → A and
A → B → C → B → A on that commit.
Separate probes on that source also reproduced obsolete-token snapshots and
foreign broadcaster stream notifications overwriting the active stream ID.

`AdsService` now retains unresolved write state and the confirmed commercial
deadline in memory by stable Twitch broadcaster ID. Account switching creates
a fresh presentation, never a cached schedule. The originating broadcaster
owns a write's late success, rejection, or timeout even if a different account
is visible. Queued work cannot retarget a different account. Schedule callbacks
must match the current request, broadcaster and token; old-token reads and
foreign lifecycle events cannot change the current stream used for ad recovery.
The corrected package awaits acceptance and integration; no live writes were made.

Lifecycle audit:

- Startup creates the process-local store. Account restoration/switching
  selects a fresh view over the broadcaster's existing safety record. Token
  renewal, sign-out, reauthorization, navigation and reconnect do not erase it.
- Offline and unknown-stream transitions invalidate presentation and old reads
  without proving a new stream. Current EventSub starts and estimated endings
  update active-ad presentation; neither clears unresolved writes or cooldowns.
- The shared pending lock releases on terminal completion. A failed write
  still needs a valid new current-account read to clear the shared failure.
  A commercial lockout needs a different confirmed live stream with a fresh
  valid schedule reporting no prior ad. A known `retry_after` expires at its
  actual deadline; it is never replaced by schedule estimates.
- Shutdown prevents queued writes and ignores UI completion. Process exit
  loses the records. This is a material remaining limitation: restart can
  reopen a control despite an earlier unknown write or unexpired local
  cooldown. Restart is not reconciliation; check Twitch before retrying.
  Cross-restart protection is a separate design decision, not implemented here.

Per-broadcaster validation passed 289 focused tests and 131 subtests. The
single-process full suite passed 1,736 tests and 471 subtests without failures,
errors, skips, or native exits. The lifecycle matrix includes late success,
rejection and uncertainty for either write, independent writes on another
broadcaster, 45-second cooldown retention, stream identity and stale-read
checks, plus the existing Run Ads and Snooze callback-order regressions. An
offscreen probe also verified token rotation, reauthorization, and auth error
recovery. Compilation and `git diff --check` passed.

The next merge review on `43b1c25` reproduced two malformed-response
fail-open paths. An HTTP 200 commercial reply with an unrepresentable
`retry_after` overflowed after the POST, leaving no cooldown or write
restriction. After a Snooze timeout, an unrepresentable `preroll_free_time`
in a reconciliation read could clear the guard before schedule parsing
failed. Both paths allowed a second mocked write.

AdsService now validates and converts the consumed response fields before
committing schedule or cooldown state. An acknowledged commercial with an
unusable cooldown is not shown as a rejection and retains the conservative
write restriction. A malformed reconciliation read cannot clear uncertainty
or restore a stale countdown. New mocked regressions cover both payloads,
non-retry, late reads, and recovery from a fresh valid Snooze schedule.
Authenticated live behavior remains unverified; the in-memory write-safety
guard does not survive a full Hub restart.

Response-validation gate: 54 focused tests and 73 subtests passed. The
uninterrupted full suite passed 1,738 tests and 474 subtests with no failures,
errors, skips, or native exits. Compilation and `git diff --check` passed.

Manual packaged offline acceptance passed for
`e64624416f21a7a0b3f2d4d00c353d2384218650` (Windows product and file version
`0.3.0-alpha`). `develop` was fast-forwarded to that commit. No authenticated
schedule, real Snooze or commercial, or live ad event timing was verified.

The first integration run exited with Windows access violation `0xC0000005`
after 528 logged passes of 1,738 collected tests, while
`test_deleting_custom_queue_reassigns_routines_to_default` was active. The
preceding test, `test_delete_routine_preserves_scroll_and_selects_nearby_routine`,
passed. No traceback or Qt lifetime warning was captured. The affected test
passed alone and in its original five-test neighbourhood; no baseline
comparison was needed because neither check reproduced the crash. The cause
and any relationship to historical native Qt instability remain unresolved.
Final validation passed 55 focused tests and 73 subtests; the uninterrupted
full retry passed 1,738 tests and 474 subtests with exit code 0 and no failures,
errors, skips, or native exits. Compilation and `git diff --check` passed.

**Counters UI lifecycle correction — implemented, offline accepted, and merged.**
The November 25 local fault log and support-bundle copy show a GUI-thread
access violation in Counters refresh during channel snapshot application.
The Python stack identifies the line that reads the selection and clears
the list, but cannot identify the exact native instruction. Offscreen
baseline probes did not reproduce the access violation. They confirmed
that unchanged refreshes reset the list, destroyed the selected item's
native object, and dispatched detail updates during reconstruction.
A separate worker-originated notification also reached the page after
shutdown had begun.

Counters now reconciles list items by stable ID, blocks selection signals
during the update, and refreshes details once. MainWindow ignores pending
Counter refreshes after shutdown starts. Regression coverage checks item
identity, filtering and empty transitions, viewer and stream totals, repeated
channel snapshots, GUI-thread delivery, and late shutdown notifications.
The corrected page passed 500 isolated refresh cycles across 25 widget
lifetimes. The list reset is a supported failure-path candidate, not a
confirmed explanation of the packaged access violation.

Packaged Windows offline acceptance used disposable data. Selection, filtering,
Overview/Viewers/Settings, navigation away and back, seeded lifetime totals
after restart, and two clean shutdowns all passed. No crash artifacts or
lingering Hub/QtWebEngine processes were observed, and the streaming profile
was untouched. This offline run did not exercise authenticated Twitch snapshots
or the original Daily Yogurt scenario. Later live audits verified two Daily
Yogurt credits, but do not establish the redemption's role in the original
access violation or prove that crash has been eliminated.
Some Counters controls clipped at smaller window sizes; the separate
layout correction is recorded below.

The October 28 and 31 support-bundle traces show historical Viewer Memory
refresh crashes on the snapshot path. That page already received a stable-ID
and queued-refresh correction; current focused tests passed without further
changes. A shared native cause with either Viewer Memory or intermittent
OBS/MainWindow test-runner failures is unverified. No native dump was needed
or inspected, and the existing diagnostics were preserved.
Final focused validation passed 62 tests and 10 subtests. The partitioned full
gate passed 1,699 tests and 410 subtests without assertion failures or skips.
One initial MainWindow partition exited with a native access violation during
Twitch Account page construction; all seven tests passed in smaller processes.
The original order passed on untouched `develop` in a comparison run. The known
OBS order-sensitive tests ran in their own process.

**Counters Small-Window Layout — manually accepted and integrated.**
The user confirmed manual acceptance of the isolated `0.3.0-alpha` build
from `6bd11c8de4a8b4defc4de92a6e6d304bd25d9d55`. That commit was
fast-forwarded into `develop`; no merge commit was needed. No additional
manual display configurations were reported.

The clipping seen in the earlier packaged acceptance was reproduced in an
offscreen MainWindow with synthetic Counters and Segoe UI. At the existing
`520 × 360` landscape and `420 × 520` portrait logical window minimums,
the Counters area was only `288 × 186` and `374 × 316`, respectively.
The original wide action rows and lack of an overflow viewport compressed
the detail tabs to `0` and `18` pixels high, clipping totals, adjustment and
reset buttons, viewer search/table/actions, and Settings actions. The edit
dialog also forced a `500`-pixel minimum height in that fixture.

The workspace now scrolls without changing the Hub window minimums or its
orientation rules. Related channel actions stay compact, the long reset
actions have separate rows, and the list/detail splitter still resizes. The
Viewer table keeps its semantic columns and native scrollbars, and the
create/edit dialog scrolls its fields while keeping Save and Cancel visible.
Counter storage, calculations, selection reconciliation, and integrations
are unchanged.

Offscreen geometry and interaction checks used 100%, 125%, and 150% simulated
scaling, client sizes derived from 1920×1080, 1600×900, 1366×768, and 1280×720,
and the reduced landscape/portrait sizes above. At the tightest landscape
size the workspace needs both scrollbars and the full-width searches/list
do not fit on screen at once; typing and Counter selection were exercised.
Use about `900 × 600` logical client pixels or larger for more comfortable
use. Before/after captures are under the ignored
`.test-tmp/counters-small-window-layout-review/` directory. The merge review
rechecked all six sizes at each simulated scale without using a live profile
or live Counter values. Native mixed-DPI monitor moves remain unverified
under the separate multi-monitor stabilization issue.

Three new geometry regressions check reachable, non-overlapping actions,
selection stability while resizing and switching tabs, native Viewer column
scrolling and filtering, and reachability of Settings fields and dialog
actions. Final merge validation passed 112 focused tests and 23 subtests;
standalone MainWindow passed 257 tests and 20 subtests. The full suite passed
1,707 tests and 414 subtests in one process, with no failures, errors,
skips, or native exits. There were no Qt lifecycle warnings in the captured
logs. Compilation and `git diff --check` passed.

**Deferred Counters feature — Manually Add Viewer to Counter.**
Allow adding any valid Twitch username to an existing Counter, even if the
viewer has never visited the channel. Resolve the username to a permanent
Twitch user ID, default new entries to zero, and use that ID to prevent
duplicates without overwriting an existing total. Searching Hub's known
viewers may be offered as a convenience. This remains backlog and is not
part of the approved Twitch roadmap.

**Qt test lifecycle, Phase 1 — accepted and integrated into `develop`.**
The integrated Phase 1 commit is `09f4013bf7ca591de6d07e8b40bc2e12526d162a`
(fast-forward, no merge commit). Acceptance was based on source review and
automated regression evidence. The isolated `0.3.0-alpha` Windows executable
was built from that commit but not launched. No packaged hands-on or live
Twitch authentication testing was performed; the streaming profile was
untouched. Account worker bookkeeping is the only production change.

The OBS callback tests followed by `test_twitch_account_page.py` aborted
twice on the baseline (Windows exit `0xC0000409`). Running just a
`QCoreApplication` followed by a QWidget produced the same exit and the
explicit Qt diagnostic that a QWidget requires QApplication. The OBS tests
now retain a QApplication and explicitly destroy their stopped service.

Holding a MainWindow reference across the old fixture teardown showed that
`close()` plus `processEvents()` left its native tree valid, including the
Account widget and an active 10-second chatter-history save timer. The
fixture now delivers the window's deferred deletion before removing
disposable storage or restoring patches. Three corrected fixture cycles
destroyed the native tree, restored the global event listeners, and removed
the disposable storage. This is a test-fixture correction, not evidence that
the timer caused the historical access violations.

A gated real Account worker delivered its unbound cleanup lambda on the GUI
thread after the page's native object was destroyed. Runtime cleanup now
lives in the page's existing Qt completion slots, which Qt disconnects at
destruction. Account rendering and generation checks are unchanged. Tests
cover gated completion before, during, and after destruction, stale identity
results, and a pending local avatar delivery. An OBS nested wait test checks
disconnect, reconnect-timer shutdown, late-response rejection, and native
socket and timer destruction; no OBS runtime changes were needed.

The archived Account construction faults show an access violation at network
manager initialization (`0xC0000005`), distinct from the missing-QApplication
abort. This phase's uninterrupted baseline run stopped at MainWindow's
`test_command_context_menu_mirrors_toolbar_for_each_source` without a
retained fault stack. The Run History validation interruption was reported
from earlier runner output. Its JUnit reports show that
`test_nested_qt_event_loop_keeps_ui_events_processing` and
`test_checked_playback_waits_for_its_own_completion_and_keeps_ui_responsive`
did not observe their scheduled UI marker before wait/playback finished;
neither result was a native Qt assertion. A shared cause has not been
established; native Qt stabilization remains open.

The baseline abort is reproducible by passing `test_obs_module.py` before
`test_twitch_account_page.py` to the offscreen test wrapper in a fresh
process. The first Account test was
`test_bot_profile_failure_marks_only_bot_api_as_error`. After the corrections,
the 136-test focused gate passed 68 subtests. Standalone Account and OBS gates
passed 15/4 and 80/50 (tests/subtests). The same 18-case lifecycle sample
passed in reverse order and in Fisher–Yates shuffles (seeds 17, 73, and
20261126), each with four subtests and no skips or native exits.
The standalone MainWindow suite passed 257 tests and 20 subtests. The feature
branch's full gate passed uninterrupted in one process: 1,704 tests and 414
subtests, with zero failures, skips, or native exits. No crash recovery or
test partitioning was needed for that gate. Compilation and diff checks
passed. The two earlier UI-marker failures did not recur in this gate; that
does not establish their cause or close the stabilization investigation.

Final integration revalidation passed the focused lifecycle gate (168 tests,
74 subtests), Account (15/4), OBS (80/50), Counters (49/10), and standalone
MainWindow (257/20). The full gate again passed 1,704 tests and 414 subtests
in one uninterrupted process, with zero failures, errors, skips, or native
exits. The captured logs contained no Qt lifecycle warnings. Python
compilation and `git diff --check` passed. The causes of the historical
`0xC0000005` access violation and wait/audio UI-marker failures remain unknown.

**2026-11-29 — Native Windows test crash investigation: INCONCLUSIVE.**
The November 28 integration run at `e646244` logged 528 of 1,738 tests
passing before `0xC0000005`. The routine-deletion/scroll test had completed;
`test_deleting_custom_queue_reassigns_routines_to_default` was active, but
the log contains no Python stack, Qt lifetime warning, or evidence that queue
deletion caused the crash. The subsequent uninterrupted integration retry
passed 1,738 tests and 474 subtests. The earlier Account access violation,
OBS application-type abort, MainWindow and Account-worker lifetime fixes, and
Counters list-item fix do not establish a shared cause for this exit.

At `f200213`, on Windows 11 build 26300 x64, Python 3.13.14, and
PySide6/Qt 6.11.1, the headless test wrapper ran five focused attempts in
order: queue deletion alone (1 test), the MainWindow class (270 tests,
48 subtests), its original five-test sequence (5 tests), Automation queues
(39 tests, 4 subtests), and MainWindow/OBS/Account/application lifecycle
(25 tests, 4 subtests). All five exited 0. A single uninterrupted full run
also passed the queue-deletion test and had no native exit: 1,737 passed,
474 subtests passed, one failed, no errors or skips, pytest exit 1. The
separate local EventSub `test_unknown_path_returns_404` got a socket abort
(`WinError 10053`) instead of the expected HTTP error; it passed once in
isolation. This does not turn the full run into a pass. The original log is
unchanged; new test commands, ordering, environment, and exit codes are
retained under `.test-tmp/qt-native-investigation-20261129/`.

The scoped Windows Application/WER lookup found no matching Python event or
dump. A two-test probe confirmed a diagnostic gap: the existing diagnostics
hook test runs before MainWindow in the original suite and disables the
process-wide Python fault handler during cleanup. The following queue test
began with the handler disabled despite `PYTHONFAULTHANDLER=1` at startup.
That can explain the missing traceback, not the access violation. The reviewed
fixture closes MainWindow, delivers its deferred deletion before removing
test data, and processes remaining events; the destruction assertions passed.
Delayed Qt events or worker completions across fixtures and an earlier native
fault are hypotheses, not findings. No production code or tests were changed.
For the next bounded full run, use a process-scoped Windows debugger on the
pytest Python process to capture the native stack and a minidump at a second-
chance access violation, without changing system-wide crash settings.

**2026-11-29 — Test infrastructure follow-up.** The diagnostics fixture now
captures the runner's `faulthandler` state and replaces only the service's
fault-handler dependency during in-process tests. The real runner handler,
including its configured output, is never replaced or disabled. Cleanup
releases service hooks and files before disposable storage is removed; the
single-instance marker test also leaves the real handler alone. A subprocess
regression covers enabled and disabled initial states, with both normal return
and an injected Python exception. It caught the original leak, and the original
two-test probe now reports the handler enabled before and after both tests.
The native `0xC0000005` remains unresolved; the scoped debugger and minidump
plan above still applies if it recurs.

The local EventSub listener binds an ephemeral loopback port before starting
its server thread and stops and joins the server after the request. The
unknown-path branch sends a 404 and returns without reading the POST body;
this is a possible connection-close timing factor, not an established cause
of the prior `WinError 10053`. Three individual and three listener-class
attempts, plus the validation case and module, passed without reproducing
the socket abort. No EventSub behavior or expectation was changed. The
intermittent failure stays open; logs are under
`.test-tmp/qt-test-infrastructure-20261129/`.

Final focused validation passed 380 test executions and 60 subtests across
overlapping gates. Compilation and `git diff --check` passed. The uninterrupted
full gate finished with 1,738 passes, 478 passing subtests, one failure, no
errors or skips, and no native exit (pytest exit 1). The EventSub test passed.
Instead, `test_unknown_protocol_version_has_clear_mismatch_error` in the AI
protocol integration suite received `WinError 10053` while reading the HTTP
status. The shared error code does not establish a shared root cause. The
full-gate failure blocks integration; no commit, push, or merge was performed.

**2026-11-29 — Loopback HTTP response-ordering blocker confirmed.** The
unchanged EventSub 404 and AI protocol-mismatch 409 tests both passed alone,
together, and in their respective classes and modules (five standard pytest
runs; 33 test executions). The listeners bound separate ephemeral loopback
ports, accepted requests, and tore down after the client had read the status.
No listener-readiness, shared-port, or handler-exception failure was observed.

Both production handlers send their early HTTP errors without reading the
POST body. A temporary loopback trace kept the original tests, request bytes,
handlers, and socket operations intact. Ordinary timing and a header-first
schedule with the body sent before the response each passed twice (one run
of both tests per schedule). When the original client body write was held
until the accepted socket had actually closed, each server wrote its expected
status, the two-byte client write returned, and the following status read
raised `ConnectionAbortedError` (`WinError 10053`). Listener teardown had not
yet begun. The probe used thread events, not sleeps or injected socket errors.
This confirms a shared early-close failure mechanism under the reproduced
ordering, but the original full-suite logs do not show their socket ordering.
Commands and clean traces are under `.test-tmp/loopback-http-reliability-20261129/`.

The fault-handler correction was preserved. Diagnostics/single-instance
(28 tests, 4 subtests), queues (39/4), and Qt lifecycle (25/4) passed, as did
compilation and `git diff --check`. The original two-test state-preservation
result still applies to the unchanged test files. Production listener code
and HTTP assertions are unchanged; a production response-lifecycle change
needs review. Integration and a new full-suite run were stopped at this
blocker. The native `0xC0000005` remains a separate, unresolved issue.

**2026-11-29 — Bounded loopback HTTP early-close correction.** EventSub's
unknown-path 404 and Streamhouse AI's unsupported-version 409 still send the
same headers and bodies immediately. A small shared standard-library handler
then flushes the response and discards only a well-framed, declared body of at
most 1 MiB, with a one-second total deadline, before `socketserver` shuts down
and closes the connection. Empty, invalid, ambiguous, and oversized framing
does not enter the drain. The early reply is not replaced if the peer ends the
body or times out. Both listeners also have a five-second socket idle timeout;
successful requests do not enter the early drain. The connection is not reused
after an early rejection. No routing, authentication, or protocol version changed.

The permanent Windows regression holds the original two-byte POST body until
either the old server closes the accepted socket or the corrected server starts
the drain, after writing the response headers in either case. Both tests failed
with `WinError 10053` at the status read before the fix and passed with the
fix. Further coverage checks response content, malformed/oversized/zero body
lengths, incomplete bodies and disconnects, a total drain deadline, a successful
subsequent connection, and idle-client shutdown. Historical full-suite socket
ordering is still unproven. The existing `faulthandler` fixture changes are
preserved; the unrelated native `0xC0000005` remains unresolved. Evidence is
under `.test-tmp/http-early-close-fix/`.

Validation passed 71 focused tests and four subtests, plus the original
two-test fault-handler sequence. The full regression completed uninterrupted:
1,756 tests and 478 subtests passed, exit code 0, with no failures, errors,
skips, or native exits. Python compilation and `git diff --check` passed.
Manual offline acceptance passed for the isolated Windows build from
`4801c31338ebeb5b79ccacbaa0b7d8b4404b139d` (product and file version
`0.3.0-alpha`). Final integration validation passed 71 focused tests and four
subtests; the full suite passed 1,756 tests and 478 subtests in one uninterrupted
run, with exit code 0 and no failures, errors, skips, or native exits. Python
compilation and `git diff --check` passed. `develop` was fast-forwarded to the
accepted commit and pushed. The deterministic `WinError 10053` cases are
corrected; the historical socket ordering is still unproven, and the historical
native `0xC0000005` remains unresolved.

Core Automation Pass 2A is complete: Scheduled
Time / Cron, Hotkey, Process Started, Process Stopped, and File Watcher all
passed packaged manual acceptance. Scheduled Time / Cron now uses the
operating system's local timezone rules rather than Qt's incorrect fallback
for an unmapped Windows timezone.

**Core Automation Pass 2B — complete and merged.** HTTP Request, Keyboard
Press, and Stop Audio passed packaged Windows acceptance. Stop Audio was
verified with a silent Hub clip; isolation from another actively playing
application was covered by automated ownership tests, not a live audio test.
Hub does not schedule HTTP retries, but Qt may resend eligible requests after
some connection failures. The Wiki warns against assuming exactly-once delivery.

The planned 0.4 Core Automation implementation is complete: Core If Trigger
and nested If/Else Tasks, Comment, Custom Event and Send Custom Event, Set
Trigger State, Log Message, the Pass 2A triggers above, and the three Pass 2B
tasks. Final regression validation passed 1,645 tests and 410 subtests.

**Twitch Automation Pass 1 — accepted and merged into `develop`.**
All 16 new triggers are implemented. The
[Twitch trigger reference](hub/twitch.md#stream-and-lifecycle-events-04)
documents EventSub versions, broadcaster scopes, filters, and Variables.
Functional manual acceptance is complete: the existing Redemption Added
trigger still worked, and Redemption Updated received real Twitch events.
Final validation passed 313 focused tests and 46 subtests, and the complete
split gate passed 1,669 tests and 410 subtests with no skips. One native Qt
runner crash during Account page setup was recovered by rerunning the
affected partition in smaller processes.

**Core Queue Stability & Controls — complete and merged into `develop`.**
During acceptance, a burst of 109 Redemption Updated events invoked a
routine containing Core Play Audio with an `.ogg` file. Hub became temporarily
unresponsive, then recovered; all 109 routine executions were observed.
Headless bursts of 25, 100, and 200 requests reproduced inline execution ahead
of queued Qt callbacks. Review also found full Run History table rebuilds for
each result. Neither proves the cause of the original live freeze; the live
burst was not repeated, and the contribution of `.ogg` playback is unknown.
Live EventSub now enqueues work instead of running it inline. The existing Qt
timer starts one ready routine per tick and rotates across queues, giving Qt
time between executions. Run History batches updates and adds rows incrementally.
Unassigned or unavailable queue references fall back to the protected Default
Queue. New or unconfigured queues default to one active routine, 25 pending
items, and Reject New; explicit saved limits are preserved. Pause/Resume,
Clear Pending, and cooperative Stop All manage work without crossing queue
boundaries. Drop Oldest Pending and Keep Latest Pending are optional. Queue
counters account for discarded work and Run History retains recent outcomes.
Pending work is not replayed after restart.
The scheduler does not preempt blocking tasks or limit playback after a
non-waiting Play Audio task completes.
Final validation passed 15 focused tests and 1,684 full-suite tests with 410
subtests, no failures or skips, and no native Qt runner crashes. The suite
included 25-, 100-, and 200-event Log Message and mocked Play Audio bursts.
The user confirmed packaged manual acceptance of queue controls, overflow,
accounting, restart behavior, and responsiveness under controlled bursts.

**Run History Variable Inspector — implemented and merged into `develop`.**
Run Details → Variables shows execution-scoped Initial and Final snapshots
of materialized values, with known origins, filtering, comparison, and safe
copy. Final includes outputs from Tasks, nested If tasks, and nested Routines.
No Variable provider is evaluated by the inspector. Each view is limited to
96 Variables, 2,048 characters per value, and 16,384 characters total. Run
History still retains the latest 200 entries, for the current session only.
Private chat content, HTTP response bodies, and detected credentials or copies
are excluded from retained values; arbitrary unlabeled or transformed secrets
are not reliably detectable.

Final validation: 90 focused tests and 10 subtests; full headless coverage of
1,696 tests and 410 subtests, with no unresolved failures or skips. Controlled
25-, 100-, and 200-execution bursts verified event-loop progress, incremental
updates, and retention. After one native MainWindow runner interruption and
two Qt timer assertion failures (Core Wait and waited audio), all affected
tests passed on isolated reruns.
The previously order-sensitive OBS callback tests passed in a dedicated
process. The actual Open Details workflow passed offscreen with disposable
routines. Merge was authorized; a dedicated packaged hands-on pass was not
reported.

The shared Automation Dependency Resolver, portable Routine sharing,
improved Routine import/export, prebuilt Automation templates, and their
associated Backup and Transfer changes are deferred to 0.5.

The accepted OBS module conversion is integrated into `develop`. It provides:

- Core module contribution registries and unavailable-provider behavior;
- bundled OBS module ID `streamhouse.obs`;
- OBS service/configuration/trigger/Variable/action/tab/Backup lifecycle ownership;
- preservation of public paths, credentials, stable task/trigger IDs, and routines;
- removal of OBS runtime construction and shutdown from `MainWindow`; and
- a packaged discovery fix that registers trusted embedded modules before
  Automation UI consumes their static catalogs.

OBS and Twitch are accepted bundled Hub modules. Twitch conversion is
**IMPLEMENTED / ACCEPTED** at feature code commit `dba19eb5` on 2026-10-27 and
integrated into `develop` by merge commit `a018ae4`.
Static task/trigger/Variable metadata remains available when the
module is disabled. When enabled, `streamhouse.twitch` solely constructs and
owns broadcaster/bot auth, protected-token maintenance policy, `TwitchService`,
Helix/EventSub/chat transport lifecycle, trigger correlation, and shutdown.
The Twitch workspace is module-contributed, Commands is contributed under
Automation while its store/runtime remain Twitch-owned, Counters is presented
under Core Automation, and Twitch data enters Backup through module
contributors. Routine token maintenance does not rebuild transports. Native
EventSub session transfers remain globally connected; unexpected interruptions
enter a concise Reconnecting state and use one owned retry timer. Raw transport
details remain in Logs and are not appended to Chat.

The Twitch workspace now opens with a module-owned **Account** tab. It provides
the primary broadcaster and optional bot connect, reauthorize, identity/avatar,
status, independent disconnect controls, and compact event-driven Connection
Health rows over the existing auth, Helix profile, EventSub, and chat state.
The management tab order is Account, Raid, Channel Points, Channel Information,
Users, and Analytics; Twitch authentication is no longer presented on the
hidden Core Connections shell.

## Completed milestones

- Core Live workspace docking is implemented with module-contributed panels,
  Qt layout persistence/reset, safe missing-provider restoration, and Core
  Quick Actions that run existing routines through Automation. Quick Actions
  now use a compact square-tile grid that follows dock orientation, persists
  four accessibility size presets and stable drag order, supports simple color
  and built-in icon customization, and preserves unavailable routine links for
  repair. Their dock minimum follows one tile at the selected size, action count
  wraps without enlarging that minimum, and dock visibility reflows without Qt
  animation stalls or a reserved empty center band. Hiding Quick Actions gives
  its freed height to the middle row without shifting that row downward.
  Preset and orientation changes auto-fit only the dock's tile-sized thickness;
  ordinary layout and manual resizing are not continuously overridden.
  Quick Actions uses native Qt dock roots: the default is a real full-width
  bottom strip, left/right placements own their corresponding corners, and Qt
  alone owns drag/drop and nested split construction.
  Schema-v1 Quick Actions upgrade to schema v2 without changing stable
  action/routine IDs or order. Twitch's live
  widgets are reparented into docks rather than duplicated; its provider tab
  remains for deeper Twitch management. The default layout tiles docks and
  prioritizes Chat; Pass 4 later enabled optional native tab stacking.
  Compact separators preserve practical resizing. Core navigation now orders
  Dashboard, Live, Automation, and enabled
  module tabs above bottom-pinned Wiki and Settings. Final acceptance passed 46
  focused tests plus 2 subtests and 238 MainWindow tests plus 7 subtests; the
  normal Windows package built and passed isolated offscreen startup/shutdown.

- Public Hub tags `v0.1.0-alpha`, `v0.2.0-alpha`, and `v0.2.1-alpha` exist.
- 0.3 development metadata is `0.3.0-alpha`.
- Core modular foundation committed at `2d8541e`.
- OBS runtime conversion committed through `46a5d1a`.
- Packaged OBS discovery/startup regression fixed at `2517ce9`.
- Packaged smoke startup now exits cleanly with OBS enabled and disabled.
- Final OBS acceptance passed at feature HEAD `f3db6f8`; the conversion is
  approved and integrated into `develop`.
- Contextual `obs.*` event Variables now use the provider-appropriate
  `OBS Context` source label while Twitch context labels remain unchanged.
- Automation routine groups can be reordered by drag-and-drop or their context
  menu, with the custom-group order persisted by stable group identity.
- Outgoing raids now expose a distinct **Raid Out Started** Automation trigger,
  and optional target-browser navigation begins as soon as Twitch accepts the
  Start Raid request instead of waiting for EventSub confirmation.
- Twitch Keyword / Phrase triggers now match the visible text of `/me` action
  messages while preserving action presentation metadata and excluding actions
  from command invocation.
- Twitch Keyword / Phrase triggers now expose per-trigger **Ignore bot
  messages**, enabled by default and backward-compatible for existing saved
  triggers. Explicitly opting one trigger in allows known bot messages without
  enabling bot Chat Commands or changing other trigger behavior.
- Hub chat now supports canonical global/provider Variables through the shared
  Variable Picker. Values resolve only at send time, while unavailable tokens
  remain visible and contextual Automation values stay excluded.
- `{stream.uptime}` reports elapsed Twitch livestream time from the existing
  Live overview state, independently of `{hub.uptime}`, without new polling.
- Picker-backed Automation editors and Live chat now suggest Variables when
  typing `{`, using the same field-specific catalog without resolving values.
- The built-in Wiki now has 28 Automation recipes in Beginner, Intermediate,
  and Advanced order. Existing examples were audited against current tasks,
  triggers, and Variables; all existing recipe IDs were preserved.
- Twitch Commands can list external commands in `!commands` without creating
  Hub triggers, routines, or chat responses for those commands.
- Live Chat Helper shares the Variable popup for Twitch slash actions, enabled
  registered commands, and known-user mentions. Broadcaster mentions are
  highlighted on new rows by default, with a saved Chat setting to disable it.
  User hands-on acceptance passed.
- Core Automation pass 1 adds the Custom Event trigger, Send Custom Event,
  Set Trigger State, and Log Message. Custom Events use normal routine
  queues and isolated contextual Variables; imported trigger-state tasks
  require explicit relinking. Isolated Windows acceptance passed, including
  explicit Enable, Disable, Toggle, and the restored disabled state shown in
  Automation after a complete restart.
- OBS-triggered routines are queued after the originating WebSocket event
  callback returns, so their OBS tasks can complete requests without reentering
  the socket callback or requiring an artificial Wait task. Real OBS acceptance
  on 2026-11-06 repeatedly verified a `CurrentProgramSceneChanged` routine with
  show/hide/toggle-source requests and no `GetSceneItemId` timeout.
- Routine deletion now preserves the routine-list position and selects the next
  nearby routine instead of rebuilding back at the top.
- Core If is now an
  expandable task-tree container with reusable AND/OR condition rows, real
  nested branch task lists, ELSE IF chaining, and cross-branch drag-and-drop.
  Released single-condition tasks normalize in place without changing IDs or
  the routine schema. The same builder now powers the Core **If** trigger, which
  watches global Variable dependencies without polling and starts routines only
  on configured Becomes True, Becomes False, or Changes transitions. Initial and
  re-enabled states establish a no-fire baseline. Continue-Routine branch
  controls remain intentionally deferred.
- Counter Variables now expose scope-aware `.unit` values for channel lifetime,
  current stream, viewer lifetime, and viewer current-stream totals while
  preserving the existing numeric Variables.
- The Twitch Users page no longer forces a full unchanged table rebuild whenever
  it is shown, existing Twitch and OBS trigger event types are fixed while
  editing, and Dev Tools test viewers use stable distinct identities so First
  Message can be simulated without weakening production eligibility rules.
- Channel-snapshot viewer-list refreshes now run on the Qt GUI thread, suppress
  transient selection callbacks while native list items are rebuilt, coalesce
  reentrant requests, and ignore shutdown/deleted-widget callbacks. This closes
  the unsafe nested-event-loop path exposed by Automation task context menus.
- Twitch reconnect/renewal now distinguishes native EventSub transfer from an
  unexpected interruption, deduplicates recovery work, preserves pending event
  correlation, and cancels late reconnect/auth work during shutdown or sign-out.
- Outgoing chat using a configured Twitch bot now recovers a rejected bot token
  independently: an HTTP 401 performs one serialized refresh and one retry with
  the same bot identity. Refresh failure or a second 401 stops without a loop,
  leaves broadcaster auth untouched, and marks bot authentication as requiring
  attention. Deterministic service/auth coverage includes concurrent sends;
  real credentials were not invalidated to force a live 401.
- Hub 0.3 Twitch module-conversion acceptance passed for the code at
  `dba19eb5`, including enabled, disabled, and same-data-root re-enabled
  packaged startup. This was not final 0.4 authenticated Twitch acceptance.

## Accepted module conversions

### OBS module conversion — **IMPLEMENTED / ACCEPTED**

Completed ownership changes are described in
[ARCHITECTURE.md](ARCHITECTURE.md#obs-module-conversion). Final acceptance verified:

- packaged Hub startup and catalog-before-UI ordering;
- enabled, disabled, reconnect, and re-enable lifecycle behavior;
- existing Automation task compatibility and trigger regression coverage;
- canonical OBS Variables and unavailable-provider behavior;
- safe Backup/Restore contribution and retained Default Audio Input behavior;
- clean reverse-order shutdown; and
- one module-owned OBS runtime with no duplicate legacy runtime.

Non-blocking follow-ups remain:

- Core Automation editor/simulator/transfer/Wiki adapters retain static OBS
  contract imports. They do not duplicate runtime ownership or create
  module-to-module coupling, but can become provider-neutral where justified.
- There is no user-facing Modules management page yet.

No OBS persistence schema migration was introduced. Existing
`obs/connection.json`, `obs/password.dat`, and `obs/triggers.json` remain authoritative.

### Twitch module conversion — **IMPLEMENTED / ACCEPTED**

Completed ownership changes are described in
[ARCHITECTURE.md](ARCHITECTURE.md#twitch-module-conversion). Final acceptance on
2026-10-27 verified:

- one module-owned broadcaster/bot auth, Helix, EventSub/chat, command, trigger,
  Variable, timer/worker, reconnect, Backup, UI-contribution, and shutdown path;
- static catalogs and persisted Automation definitions remain interpretable
  while Twitch is disabled, without starting auth or network runtime;
- packaged startup succeeds enabled, disabled, and after re-enable against the
  same isolated data root;
- Commands remains Twitch-owned but is contributed under Automation; Counters
  remains Core-owned under Automation;
- canonical task, trigger, command, Variable, credential, path, and routine
  contracts are unchanged; and
- native and unexpected reconnect paths are deduplicated, quiet in Chat, and
  retain detailed redacted diagnostics in Logs.

Non-blocking presentation debt remains: `MainWindow` supplies the existing
Twitch workspace/Commands widget factories and exposes module timer aliases to
UI/tests. It does not construct or start a parallel Twitch service, store,
transport, timer, worker, or shutdown path. Core Automation simulator,
transfer, Wiki, and editor adapters may remain aware of stable public Twitch
contracts until provider-neutral abstractions have a concrete consumer.

Validation limitations: disruptive live raid, moderation, ads, Channel Point,
and real token-expiry actions were not forced against a real channel. Their
focused integration/regression coverage passed. Windows UI automation was
unavailable during final acceptance, so packaged UI structure/navigation was
validated through the frozen startup and Qt UI suites rather than a visual
click-through.

## OBS startup regression finding

The reported error was:

```text
ValueError: The OBS trigger provider catalog is unavailable.
MainWindow.__init__ -> _build_automation_page -> AutomationPage.__init__
```

**Current status: FIXED and packaged-reproduced at commit
`2517ce9ee40f27aeeb04a419a9fb707af68dea9a`.** The packaged failure occurred
before catalog registration: PyInstaller embedded Python packages but did not
materialize `products/hub/modules/bundled/obs`, so directory-based discovery
returned no OBS module. Catalog registration therefore had nothing to register.
Frozen startup now follows the verified order: trusted frozen discovery, OBS
catalog registration, `AutomationPage` construction, then enabled contribution
registration/configuration/startup. Development discovery remains directory-based
and does not load arbitrary code.

Reproduction/validation requirements:

1. Build with `tools/build/build_hub.ps1`.
2. Launch with an isolated `STREAMHOUSE_DATA_DIR` and smoke-test mode.
3. Verify exit code 0 with default/enabled OBS.
4. Persist `streamhouse.obs: false`, restart, and verify exit code 0.
5. In tests, verify enabled startup contributes the OBS tab and starts runtime;
   disabled startup still contributes task/trigger catalogs but does not start runtime.

## Known issues and validation gaps

- **Resolved: Connections scrollbar regression test.**
  `MainWindowTests.test_connections_body_scrolls_instead_of_compressing_health_rows`
  previously tested the legacy Connections shell, where the visible Music
  Player group fit the viewport and the old Twitch health widgets were hidden.
  The regression now tests the live broadcaster and bot cards in Twitch →
  Account across repeated resizes, and tests the Connections shell separately
  with a deliberately constrained viewport. Production scrolling already
  behaved correctly; no production code or connection behavior changed.
  Headless validation passed: the isolated regression (1 test,
  5 subtests), the focused gate (58 tests, 16 subtests), and the full suite
  (1,568 tests, 387 subtests, zero failures). Manual acceptance was explicitly
  waived, not performed, because the correction is limited to tests and docs.
- **Resolved Backup dependency issue:** automatic and manual Routine Backup now
  preserve a routine with an explicitly inventoried unresolved trigger instead
  of abandoning all eligible user data. Restore validates the unresolved
  inventory exactly, and disabled Twitch/OBS trigger stores remain discoverable
  through static module Backup contributions. The observed stale reference
  `56dfb338dda549629707d76639def744` belongs to routine `Ban User`; its original
  trigger survives only in a quarantined Twitch store while the current routine
  also retains a valid replacement trigger.
- **Resolved Counter test cleanup issue:**
  `MainWindowTests.test_counters_page_refreshes_for_stream_and_counter_changes`
  no longer registers a per-Counter unittest cleanup that ran after the fixture
  had already removed its entire temporary data root. Production deletion
  remains intentionally strict for unknown Counter IDs.
- **Resolved Users Counter worker test timeouts:** the Users UI worker waits now
  pump queued GUI completions while yielding Python execution to the serialized
  Counter worker. They no longer use nested Qt waits that fire the page's
  periodic refresh timer and add load-dependent Counter reads during a write.
- **Fixed daily-memory shutdown leak:** closing Hub now stops the daily-memory
  expiry timer. A closed window could otherwise emit late AI expiry logs into
  subsequent tests. A focused shutdown regression verifies that the timer
  stops without changing memory expiry while Hub is open.
- **Architecture debt:** `MainWindow` remains large, and Core Automation UI
  contains provider-specific editor/presentation adapters.

## Latest validation record

| Check | Result |
| --- | --- |
| OBS/module/Automation/Backup/package-boundary slice | 165 passed, 64 subtests passed |
| MainWindow | 200 passed, 6 subtests passed in the restricted run |
| Restricted-loopback rerun | 7 passed with loopback access |
| Unique relevant acceptance total | 372 passed, 70 subtests passed |
| Packaged Hub/AI smoke | Passed |
| Packaged startup, OBS disabled | Exit code 0 |
| Packaged startup, OBS re-enabled | Exit code 0 |
| Twitch Phase 3 module/Backup/package-boundary slice | 47 passed, 4 subtests passed |
| Twitch Phase 3 UI/Automation slice | 341 passed, 32 subtests passed; one unrelated Counter cleanup failure |
| Twitch Phase 3 full gate | 1,378 passed, 373 subtests passed, one unrelated test deselected; logger-isolation failure passed alone |
| Packaged Twitch enabled / disabled smoke | Exit code 0 / 0 using isolated data roots |
| Twitch reconnect/auth/EventSub/module slice | 264 passed, 98 subtests passed |
| Twitch reconnect MainWindow slice | 41 passed, 5 subtests passed; corrected focused rerun passed |
| Twitch reconnect full gate | 1,390 passed, 374 subtests passed; one documented unrelated Counter cleanup failure |
| Packaged reconnect build, Twitch enabled / disabled | Exit code 0 / 0 using isolated data roots; normal `dist` remained externally locked, so the same spec was built under ignored `.test-tmp` |
| Hub 0.3 Twitch module-conversion acceptance suite | 524 passed, 195 subtests passed |
| Hub 0.3 Twitch module-conversion MainWindow slice | 95 passed, 7 subtests passed; one documented unrelated Counter worker/cleanup failure |
| Hub 0.3 Twitch module-conversion packaged enabled / disabled / re-enabled | Exit code 0 / 0 / 0 using isolated data roots |
| Post-merge Twitch/module/Automation/Backup/Variables/OBS gate | 404 passed, 138 subtests passed |
| Post-merge MainWindow/startup slice | 55 passed, 5 subtests passed |
| Post-merge packaged smoke | Exit code 0 with Twitch re-enabled |
| OBS event/request reentrancy acceptance | Automated OBS/Automation gate passed; repeated real `CurrentProgramSceneChanged` show/hide/toggle-source routines completed without request timeout |
| Hub smoke-maintenance focused/broader gate | Users suite passed in five consecutive runs (100 tests, 125 subtests total); Users/Counter gate passed 67 tests and 35 subtests; relevant MainWindow slice passed 7 tests unrestricted after the known restricted QtWebEngine breakpoint |
| Hub smoke-maintenance package | Normal Hub build and automated packaged startup/shutdown smoke passed; the follow-up visual click-through remained blocked by an already-running installed single instance and was not forced |
| Final Live focused acceptance | 46 passed, 2 subtests passed |
| Final Live MainWindow acceptance | 238 passed, 7 subtests passed |
| Final Live package | Normal build passed; isolated offscreen startup/shutdown exited 0 with no fatal log, dump, Hub, or QtWebEngine remainder |
| 0.3 release-prep gate | 43 passed, 2 subtests passed across release/package-boundary and Dashboard coverage |
| 0.3 release-prep package | Normal Hub build produced `0.3.0-alpha`; packaged offscreen startup/shutdown smoke passed with no Hub or QtWebEngine remainder |
| Python compilation | Passed for `products/hub` and `shared` |
| `git diff --check` | Passed |

## Next recommended steps

1. Resolve the Twitch trigger data-integrity release blocker and investigate
   the reproduced Windows hang record before resuming the Twitch feature
   freeze or release promotion. Preserve the accepted feature scope and
   [runbook evidence](hub/twitch-final-acceptance.md). Do not start OBS development.
2. Complete the public-Alpha release checklist against the exact release
   commit, including previous-version upgrade and installer verification.
3. Tag and publish `v0.3.0-alpha` as a GitHub pre-release only after those
   checks pass.
4. Keep Modules-page work, user-controlled navigation ordering, and additional
   provider Live panels outside the frozen 0.3 scope.

## Maintenance rules

- Update this file after meaningful implementation, validation, release, branch,
  or blocker changes—not after trivial internal edits.
- Record exact dates, branches, commits, and commands/results when available.
- Never convert a plan into “implemented” without code evidence.
- Never claim a test passed if it was not executed or explicitly supported by a result.
- Move durable architecture facts into [ARCHITECTURE.md](ARCHITECTURE.md); keep
  this file focused on the current handoff.
