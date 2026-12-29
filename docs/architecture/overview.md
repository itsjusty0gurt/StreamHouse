# Streamhouse implementation architecture reference

> Canonical implementation map for maintainers and coding agents.
>
> Last verified: 2026-11-04 during final Live workspace acceptance. This records
> an implementation audit, not a released-version claim.
> Update this file when a change moves ownership, adds a persisted format,
> changes an inter-process contract, or introduces a new service/trigger/task.

## How to use this document

Read only the sections relevant to the task:

- Start with **System at a glance** and **Ownership boundaries** for orientation.
- Use **Change-routing guide** to identify the files and tests likely involved.
- Read a subsystem section before changing Twitch, automation, AI, OBS, or the
  soundboard.
- Check **Persistence and secrets** before adding or moving stored data.
- Check **Threading and UI safety** before performing network or model work.
- Check **Build and verification** before handing off an executable.

This file describes the code that exists. The focused documents under `docs/`
provide product behavior and policy detail:

- `docs/architecture/development-policy.md` (authoritative public Alpha user-data,
  migration, and compatibility rules)
- `docs/architecture/product-family.md` (canonical product-facing names)
- `docs/hub/twitch.md`
- `docs/ai/local-ai.md`
- `docs/shared/viewer-memories.md`
- `docs/architecture/offline-design-checkpoint-2026-07-20.md`
- `docs/architecture/release-checklist.md`
- `docs/architecture/hub-0.3-foundation.md` (implemented Core module foundation;
  contribution/lifecycle contracts and the future OBS extraction boundary)

Product-facing branding is defined in the
[Streamhouse product-family reference](product-family.md). This implementation
map uses the current code, executable, protocol, window-title, and storage
identifiers.

Streamhouse Hub Alpha 0.1 is the first public compatibility baseline. A schema
or store shipped from that release onward is a supported upgrade input. A
transitional runtime path is not automatically permanent; apply
`development-policy.md` to migrate user data into the current architecture and
then remove obsolete implementation paths.

## System at a glance

The repository currently contains two independent Windows-first Python/PySide6
desktop applications and one optional hosted service.

| Product and current process | Entry point | Owns | Must not own |
| --- | --- | --- | --- |
| Streamhouse Hub | `products/hub/hub_main.py` -> `products/hub/streamhouse_hub/app.py` | Twitch, OBS, structured chat UI, moderation, commands, automation, counters, queues, variables, soundboard, consent enforcement | Ollama inference or heavyweight AI implementation |
| Streamhouse AI | `products/ai/ai_main.py` -> `products/ai/streamhouse_ai/app.py` | Ollama provider, reply reasoning, memory extraction, AI settings, training data, AI test reports | Twitch sockets, OBS control, automation execution |
| Soundboard relay | `python -m extensions.twitch.app.relay_server` | Twitch Extension JWT verification, public soundboard config, short-lived viewer requests | Local files, audio playback, routine execution |

Streamhouse Hub works by itself. Streamhouse AI is optional and can be
installed, started, stopped, and upgraded separately. The hosted relay is only
required for the public Twitch Extension; local soundboard preview does not
require it. Streamhouse Studio, Streamhouse Deck, and Streamhouse Avatar are
future products and have no implemented application, entry point, or package in
this repository.

Hub remains standalone and local wherever practical. Normal Hub features do not
require Streamhouse-hosted cloud infrastructure; the public Twitch Soundboard
relay is the intentional remote-service exception.

The optional local Music Player integration is a protocol client, not a bundled
player. The independent player owns playback, metadata, its authentication
token, and command execution. Hub connects only to `127.0.0.1`, negotiates
protocol v1, and projects authoritative full state snapshots into provider-backed
`music.*` Variables plus completion-aware Music tasks. The player owns
`%LOCALAPPDATA%\YouTubeMusicDesktop\YouTubeMusicDesktop\connection.json` and
`api_token`; Hub rereads them for each connection attempt, never scans ports,
and stores only the machine-local auto-connect preference in QSettings. Neither
music state nor the player-owned token enters Backup, diagnostics, or Hub
settings. Hub has no YouTube DOM, login, or backend API knowledge and requires
no cloud service for this integration.

`MusicPlayerService` also owns normalized Automation transition detection. A
successful protocol handshake emits the usable connected transition, the first
full state snapshot establishes a non-firing baseline, and later snapshots may
emit track, playback, or volume transitions. The Music trigger layer consumes
those normalized events and never parses WebSocket JSON. Each event carries a
canonical `music.*` context snapshot so queued routines observe the state that
caused the trigger rather than a later live player state.

Hub Alpha contains no inference engine, does not launch Streamhouse AI or a
model provider, and never generates a local Sally fallback reply. Chat addressed
to Sally is silent when the external AI lifecycle is not READY; a failed AI
request is logged without producing a replacement Twitch reply. The neutral
HTTP client, presence/lifecycle verification, protocol DTOs, and reply delivery
checks remain. Only a separately running AI process generates response text;
its absence is normal for Hub. Shared response policy supplies addressing and
duplicate checks, not personality text or a fallback responder.

```mermaid
flowchart LR
    Twitch["Twitch Helix + EventSub"] --> Hub["Streamhouse Hub"]
    OBS["OBS WebSocket 5.x"] <--> Hub
    Hub --> Automation["AutomationService"]
    Automation --> Tasks["Task providers"]
    Hub <--> LocalPreview["Local soundboard preview"]
    TouchPortal["Touch Portal plugin"] -->|"versioned loopback routine API"| Hub
    MusicPlayer["Standalone Music Player"] -->|"versioned localhost WebSocket"| Hub
    Extension["Twitch Extension"] --> Relay["Hosted relay"]
    Hub -->|"outbound HTTPS polling"| Relay
    StreamhouseAI["Streamhouse AI"] -->|"Windows presence message"| Hub
    Hub -->|"versioned localhost HTTP"| StreamhouseAI
    StreamhouseAI --> Ollama["Ollama / Qwen"]
```

## Architectural vocabulary

- **Service**: an integration or capability provider, such as Twitch, OBS,
  Core, Streamhouse AI, or Soundboard.
- **Trigger definition**: persisted matching/configuration owned by a service.
- **Trigger event**: one normalized runtime occurrence represented by
  `automation.models.TriggerEvent`.
- **Routine**: an ordered, enabled/disabled workflow that can link one or more
  trigger IDs.
- **Task definition**: persisted configuration for one step in a routine.
- **Task provider**: executable handler implementation registered for a task
  type in `TaskRegistry`.
- **Queue**: serialized execution policy assigned to every routine. The
  system-owned Default Queue is used when no custom queue is selected.
- **Event bus event**: in-process notification sent through `core.events.Events`;
  it is not the same thing as a persisted automation trigger.

Use these terms consistently in code and UI. A friendly editor may combine
trigger and routine setup, but their stored records remain separate.

## Repository map

| Path | Responsibility |
| --- | --- |
| `products/hub/streamhouse_hub/` | Streamhouse Hub startup and shutdown |
| `products/hub/automation/` | Hub trigger/routine/task/queue execution, variables, logic, import/export |
| `products/hub/config/` | Hub Twitch client/scopes and Extension constants |
| `products/hub/core/` | Hub event bus, settings, DPAPI secrets, backup, diagnostics, and resources |
| `products/hub/modules/` | Core module contracts, trusted discovery, lifecycle, actions, and contribution registries. Packaged discovery uses the explicit first-party allowlist because PyInstaller embeds Python packages without source directories. |
| `products/hub/modules/bundled/obs/` | Bundled OBS module entry point, Variables provider, connection/status page, and lifecycle ownership |
| `products/hub/modules/bundled/twitch/` | Twitch descriptor, static task/trigger/Variable catalogs, broadcaster/bot auth and Account UI, token maintenance, Twitch service/transports, trigger correlation, and runtime shutdown |
| `products/hub/obs_service/` | OBS module WebSocket transport, public-data configuration/store, triggers, and task handlers |
| `products/hub/soundboard/` | Local soundboard models/store/server and hosted relay client |
| `products/hub/twitch/` | OAuth, Helix, EventSub, normalized Twitch models, commands, triggers, analytics/history |
| `products/hub/ui/` | Hub Qt shell, pages, workers, bridges, controllers, and generated Designer code |
| `products/hub/tests/` | Hub-specific unit and Qt integration coverage |
| `products/ai/streamhouse_ai/` | Streamhouse AI UI, localhost server, settings, and Windows presence notifier |
| `products/ai/engine/` | Heavy AI-only Ollama, reasoning, extraction, training, and report implementations |
| `products/ai/tests/` | AI-specific behavior and service coverage |
| `shared/streamhouse_shared/` | Dependency-light protocol, presence, policy, and value contracts |
| `shared/streamhouse_runtime/` | Small cross-product paths, logging, JSON, QSettings, and version utilities |
| `shared/streamhouse_ui/` | Reusable PySide6 window chrome and cross-product UI components |
| `shared/tests/` | Shared runtime and contract tests |
| `extensions/twitch/app/` | Extension HTML/CSS/JS, hosted relay server, listing assets |
| `extensions/twitch/tools/` | Twitch Extension asset and listing builders |
| `tests/integration/` | Hub-AI protocol, presence, data-root, and boundary integration tests |
| `tests/release/` | Build metadata, release tooling, and package-boundary tests |
| `tools/` | Windows builds, release packaging, smoke tests, and development utilities |

The repository uses fully qualified namespace imports from its root, for
example `products.hub.twitch`, `products.ai.engine`, and
`shared.streamhouse_shared`. The suggested extra `src/` nesting was deliberately
omitted: these explicit namespaces already provide unambiguous ownership and
work for module entry points, pytest, and PyInstaller without runtime
`sys.path` manipulation or import fallbacks.

Dependency direction is enforced by ownership and package audits:

- Hub may import `shared.*`, but never `products.ai.engine` or the AI server.
- AI may import `shared.*`, but never `products.hub`.
- Shared code imports neither product.
- Shared Qt presentation components live in `shared/streamhouse_ui/`. Hub uses
  the native Windows frame (including native snap/maximize); AI uses the shared
  frameless title bar. Navigation, pages and window-state persistence remain
  product-owned.
- The lightweight Hub AI client and remote-store adapters live in
  `products/hub/streamhouse_hub/`; the protocol DTOs live in
  `shared/streamhouse_shared/`.

## Startup, composition, and shutdown

### Streamhouse Hub

`products/hub/hub_main.py` resolves the writable data root and acquires its
exclusive `HubInstanceLock` before creating diagnostics, logging, stores, or any
other writable Hub service. It then creates the Hub-owned `DiagnosticsService`,
which pre-creates fault capture before establishing the process session marker,
configures the matching per-session log, installs Python exception hooks, and calls
`products.hub.streamhouse_hub.app.run()`. A duplicate launch creates only the
minimal Qt notice needed to report that Hub is already running, then exits without
normal writable composition.

`products/hub/streamhouse_hub/app.py`:

1. Creates `QApplication`, application metadata, and Qt message capture.
2. Creates the trusted bundled `ModuleRegistry` and constructs
   `products.hub.ui.main_window.MainWindow`, the Core composition root.
3. `MainWindow` registers static catalogs for all compatible modules before
   Automation UI construction, then registers/configures enabled bundled modules
   and renders their tab and Live-dock contributions.
4. After Qt bridges and UI consumers exist, Core starts enabled modules. The
   Twitch module restores broadcaster/bot identities and starts its maintenance
   and transport lifecycle; disabled Twitch registers no live runtime.
5. Runs the Qt event loop.
6. Stops started modules in reverse order, clears the global event bus, marks a
   zero-exit session clean, and shuts down diagnostics/logging after the window
   closes.

`MainWindow.__init__` creates or receives injectable instances of:

- Twitch command, EventSub-trigger, Core-trigger, and Music-trigger stores
- the shared `RoutineStore`
- `CustomVariableStore`
- automation queue store/manager
- Core module/action/tab/dock/trigger-provider/Backup-contributor registries
- soundboard store/local server/relay client
- chatter, activity, and stream-session stores
- training/test-report remote proxies
- `TaskRegistry` and `AutomationService`
- the loopback-only local integration controller/server
- diagnostics, release/backup, health, window-state, and settings helpers

The constructor loads recoverable stores independently. A corrupt optional
store should log a warning and fall back to an empty/default state rather than
preventing the application from opening.

Core `application.started` fires after the Qt loop begins. Core
`application.closing` fires before service teardown. Shutdown must stop timers,
unsubscribe event handlers, close Twitch and reverse-stop modules, stop soundboard threads/servers,
save state, and only then let `products/hub/streamhouse_hub/app.py` clear the event bus.

The optional local integration listener starts after primary-instance ownership
and MainWindow composition. `products.hub.integrations.local_api` exposes only
enabled routine presentation metadata and run-by-stable-ID requests on
`127.0.0.1`. Requests cross a queued Qt boundary before `AutomationService`
submits them through normal queue ownership. External clients never read stores
or execute task providers directly. The listener stops before automation and
service teardown; a rejected duplicate Hub process never creates one. See
`docs/hub/local-integrations.md` for the experimental protocol boundary.

### Hub tester support and crash diagnostics

`products/hub/core/diagnostics.py` owns one random session ID for the active Hub
process, an active-session marker, exception/crash reporting, safe runtime-state
providers, Diagnostic Summary rendering, and Support Bundle creation. A stale
marker whose process is no longer running means only that the prior session did
not shut down normally; the UI does not claim that every such incident was a
software crash. A marker belonging to a live process is not reported as an
abnormal shutdown. Exclusive instance ownership is established before this marker
is read or written, so a rejected duplicate cannot overwrite the primary marker,
mark the primary session clean, or create a false abnormal-shutdown incident.
On Windows, the marker is checked using a query-only process handle, a
zero-timeout process wait, and the existing marker start time to detect a
newer process reusing the PID. Inaccessible or unidentifiable processes are
reported as `Unknown`, not falsely classified as active or abnormal. The
probe does not send signals and is not used to acquire the instance lock.

`Logger` writes `latest.log` plus a uniquely named per-session Hub log and keeps
the latest ten Hub session logs. Diagnostics pre-creates and durably flushes a
session-correlated fault record immediately after exclusive-instance ownership,
before the active marker, normal logging, or writable composition. Its file
descriptor remains open for Python `faulthandler` through the process lifetime;
low-volume checkpoints record diagnostics initialization, MainWindow creation,
startup completion, and shutdown start without user content. Clean shutdown
removes this active record. A later launch retains and annotates the exact stale
session record with the honest abnormal-termination classification.

Python main-thread, worker-thread, and unraisable exceptions create concise
sanitized crash reports and mark the fault record as having captured an
in-process exception. Qt warnings and errors enter the normal log. On Python
3.13, `faulthandler` covers its supported fatal signals and installs a Windows
exception handler, so supported access violations or native aborts may append
Python stacks to the held fault descriptor. Qt/C-extension failures outside that
coverage may still leave only the pre-flushed record and last checkpoint.
`os._exit`, Windows `TerminateProcess`/Task Manager termination, and power loss
cannot run an in-process exception hook or cleanup; the next launch therefore
reports that the session ended abnormally and that no in-process exception was
captured rather than claiming a software crash. The latest five crash reports
and completed abnormal fault records are retained. This is not a Windows
minidump facility and cannot capture every native failure.

Support Bundles contain diagnostic-severity excerpts from the current/previous
session logs, the exact previous abnormal session's fault record when present,
latest relevant crash information, a human-readable summary, and
structured safe application/system/state diagnostics. General informational log
lines are excluded so the archive cannot become an activity or chat transcript.
All copied text passes through defensive credential and local-home-path
redaction. Providers expose connection states, display geometry,
counts, and schema versions—not routine messages, Channel Information content,
raw EventSub payloads, Twitch chat text, tokens, passwords, or configuration
archives. Bundles are created locally, never uploaded automatically, and the
Report a Bug action opens the existing Streamhouse GitHub issue tracker.

Support/diagnostics and backup/restore are separate feature domains. Support
Bundles are not backups and never include backup archives; backups do not gain
logs or crash reports. The backup controller owns only data protection and
restore, while `DiagnosticsService` owns shareable troubleshooting artifacts.

### Streamhouse AI

`products/ai/ai_main.py` configures logging and calls
`products.ai.streamhouse_ai.app.run()`.

`StreamhouseAIWindow`:

1. Loads `StreamhouseAISettings`.
2. Creates `StreamhouseAIService`.
3. binds a `ThreadingHTTPServer` to `127.0.0.1:8765` by default;
4. starts the server on a daemon thread;
5. sends Streamhouse Hub a Windows registered-message presence notification;
6. builds the Streamhouse AI UI and periodically refreshes AI-owned data.

Streamhouse AI initiates discovery. Streamhouse Hub does not poll continuously
when AI is absent. `WindowsHubPresenceNotifier` finds the window titled
`Streamhouse Hub` and posts protocol version and port. Hub handles the registered
Windows message in `MainWindow.nativeEvent`, then performs HTTP health/ping work
on a worker. A zero port is the disconnect notification.

Hub owns one `AIConnectionLifecycle` shared by its AI workers and remote-store
facades. It starts `DISCONNECTED`; a valid presence message moves it to
`VERIFYING`, and only a successful health and protocol check moves it to
`READY`. Only `READY` permits Streamhouse AI requests. Disconnect notifications and
localhost transport failures increment the lifecycle generation, clear queued
AI work, and make in-flight results stale. Hub waits for another presence
announcement instead of retrying a saved endpoint.

Do not replace this with a Hub-side retry timer: the explicit goal is zero AI
connection activity while Streamhouse AI is not running.

Twitch token maintenance is separate from authentication state transitions.
Routine validation or refresh updates the stored token and emits a token event,
but does not emit another signed-in transition or restart chat/EventSub.
EventSub native reconnect transfers retain the global Connected state and do
not recreate subscriptions. An unexpected close enters Reconnecting, schedules
one socket-owned retry, and recreates subscriptions after the replacement
welcome. The retry is cancelled by intentional disconnect/module shutdown;
transient socket details are logged but are not published as chat errors.

## Ownership boundaries

### Streamhouse Hub owns

- Twitch OAuth sessions and API/WebSocket connections
- broadcaster versus bot-account identity selection
- all outgoing Twitch actions and moderation
- OBS connection and actions
- chat rendering, chatters, activity, ads, analytics, channel points
- commands, routines, triggers, tasks, queues, and variable state
- viewer consent, deletion, daily-context policy, and approved viewer records
- stable-ID user management, observed Twitch status, groups, bot classification,
  and first/last seen presentation through the Users workspace
- soundboard configuration and local routine execution
- deciding whether a draft may actually be sent

Hub Core is the integration layer between optional modules. The foundation in
`products/hub/modules/` owns stable descriptors, allowlisted bundled discovery,
desired enablement, deterministic lifecycle/status, contribution registries,
and the provider-neutral `ActionRegistry`. It is wired into Hub startup. OBS is
the first converted provider: its module owns the one OBS socket/service,
connection settings, trigger store, tasks, Variables, tab, and lifecycle, while
Core retains Automation/routines/queues and Backup orchestration. Disabled OBS
still registers its static catalogs so routines and references remain intact
and visibly unavailable. Modules publish capabilities and state through Core
registries; they must not import one another or create duplicate connections.

### Streamhouse AI owns

- Ollama endpoint/model selection used by inference
- reply decision and memory-extraction implementation
- personality and profanity settings used in prompts
- training-example persistence and review UI
- AI test-report persistence and UI
- bounded in-process decision and extraction history for its dashboard

### Shared code may contain

- serialized request/response models
- deterministic response policy
- viewer-context assembly rules
- protocol version constants
- presence message constants

`shared/streamhouse_shared/` must remain lightweight. It must not import Qt UI,
Twitch transport, OBS, or `products/ai/engine/`.

`shared/streamhouse_runtime/` contains infrastructure that both executable
entry points require before product composition: data-root selection, logging,
atomic JSON helpers, QSettings creation, and the release version. It must not
import either product package.

### Important current compromise

Streamhouse Hub retains the lightweight AI client, presence lifecycle, remote
store adapters, and internal hooks for RAM queues, recent chat, consent, and
send policy. Hub Alpha 0.1 does not expose an AI navigation workspace or AI
settings surface. Heavy model code and user-facing AI product configuration
live only in Streamhouse AI. The Hub PyInstaller command explicitly excludes
`products.ai.engine` and `products.ai.streamhouse_ai`.

When moving an AI feature, separate:

1. data collection and authorization in Hub;
2. versioned DTOs in `shared/streamhouse_shared/protocol.py`;
3. inference in Streamhouse AI;
4. enforcement/action in Hub.

## In-process event bus

`core.events.Events` is a process-global synchronous publish/subscribe bus:

- event names are trimmed and lowercased;
- duplicate subscriptions are ignored;
- listener access is protected by `RLock`;
- each listener exception is logged and isolated;
- `emit()` calls subscribers on the emitting thread.

`Events.emit()` invokes every subscriber synchronously on the **emitting
thread**. The bus does not switch to Qt's UI thread. Handlers should therefore
remain fast, and isolating/logging one subscriber's exception does not make
cross-thread widget access safe.

A raw bus subscriber may mutate a Qt widget only when its event is guaranteed
to originate on the Qt UI thread. Any event that may originate from Twitch,
OBS, soundboard, HTTP, AI, filesystem, subprocess, or another worker must cross
an owning subsystem bridge or queued Qt Signal/Slot boundary first:

```text
background/domain event
        -> subsystem Qt bridge or queued signal
        -> Qt UI-thread slot
        -> widget mutation
```

`ui.twitch_bridge.TwitchEventBridge` is the Twitch-specific implementation of
that boundary. It is not a universal bridge for OBS, soundboard, AI, or future
services; each subsystem must use its own Qt-safe result path.

Qt worker lifetime is explicit: a page retains each active `QRunnable` and its
signal source until completion, signal sources that may outlive a page are not
QObject children of that page, and late results are ignored once shutdown
starts. Retained worker references are released only after completion or after
the owning pool confirms it has fully drained. Deferred callbacks use a live
QObject as their `QTimer.singleShot` context so Qt cancels them when that owner
is destroyed. These rules prevent Python wrappers from calling Qt objects after
their C++ lifetime has ended.

Important event families:

| Family | Producer | Main consumers |
| --- | --- | --- |
| `twitch_auth_changed`, `twitch_bot_auth_changed` | `TwitchAuthService` | Twitch bridge / connection UI |
| `twitch_status_changed` | `TwitchService` | status bar, health, connection UI |
| `twitch_transport_health_changed` | `TwitchService` | queued Twitch Account health presentation |
| `twitch_message_received` | `TwitchService` | chat, command and Keyword/Phrase dispatchers, AI queue, memories, first-message triggers |
| `twitch_event_received` | `TwitchService` | raw EventSub diagnostics |
| `twitch_event`, `twitch_event.<type>` | `TwitchService` | activity feed, sessions, Twitch automation |
| `obs_status_changed` | `ObsWebSocketService` | connection UI |
| `obs_event`, `obs_event.<type>` | `ObsWebSocketService` | OBS automation and UI state |
| `trigger_fired`, `trigger_fired.<service>.<type>` | `AutomationService` | diagnostics/history/extensions |
| routine/task lifecycle events | `AutomationService` | Automation run history |
| queue lifecycle events | automation service/tasks | queue UI/history |

## Automation architecture

### Canonical models

`products/hub/automation/models.py` defines:

- `TriggerEvent`
- `TaskDefinition`
- `RoutineGroup`
- `RoutineDefinition`
- `TaskExecutionResult`
- `RoutineExecutionResult`
- `AutomationExecutionResult`

`TriggerEvent.context` is a string-to-string internal mapping. Service adapters
normalize external payloads before automation sees them. User-facing templates
accept only canonical dotted placeholders registered through the modern
Variables architecture, such as `{user.display_name}`, `{command.data}`, or
`{automation.random_line}`.

A routine stores a primary `trigger_id` plus `additional_trigger_ids`. Trigger
stores own trigger-specific metadata; `RoutineStore` owns task order, routine
groups, enable state, queue assignment, and trigger-ID links. `TaskDefinition`
also owns structured child lists for `core.if`: `then_tasks` and `else_tasks`.
These are tasks in the same routine execution, not references to other
routines.

### Shared routine store

`TwitchCommandTriggerStore` creates the canonical `RoutineStore`. Twitch event
(including Hub-derived Ads and chat triggers), Core, OBS, and Music trigger stores
receive that same object/path. Do not instantiate
an unrelated routine store for a new trigger provider inside `MainWindow`;
doing so would split the automation graph.

Service-managed routines use:

- `RoutineDefinition.managed_by` to identify the owning editor;
- `TaskDefinition.managed_key` to protect the service-managed task.

Service editors must update their managed task in place and preserve user-added
tasks and ordering.

### Trigger-to-task pipeline

```mermaid
sequenceDiagram
    participant External as Twitch / OBS / Core / Soundboard
    participant Store as Trigger store
    participant Auto as AutomationService
    participant Routine as RoutineStore
    participant Registry as TaskRegistry

    External->>Store: normalized source event
    Store->>Store: match enabled definitions and filters
    Store->>Auto: TriggerEvent(trigger_id, service, type, context)
    Auto->>Auto: merge persistent/session variables
    Auto-->>External: emit trigger_fired events
    Auto->>Routine: matching(trigger_id)
    loop each matched routine
        Auto->>Registry: execute enabled tasks in order
        Registry-->>Auto: TaskExecutionResult
    end
```

`AutomationService`:

- merges global/session values into a fresh context per routine;
- refreshes registry-backed values before each task so a later task observes
  domain changes made by an earlier task;
- emits normalized lifecycle events;
- runs enabled tasks in order, recursively using the same task executor for a
  selected structured branch;
- stops on failed tasks or the explicit `end_routine` control action;
- distinguishes cooperative user cancellation from task failure and success;
- blocks recursive routine loops;
- limits nested routines to ten levels;
- supports manual routine/task tests through the same execution path.

A routine with no enabled/executed tasks is not considered successful.

`TaskRegistry` owns typed `TaskMetadata` for every visible built-in task as well
as its executable handler. Metadata supplies the user-facing label, concise and
detailed help, input guidance, Variable-capable fields, requirements, notes,
examples, and category. The top-level **Wiki** renders and searches that
metadata under Tasks as a compact built-in reference. Input formats, choices, and
bounds come from the existing task-editor schema. Output-capable tasks derive
their exact placeholders from the typed output-definition architecture rather
than a second output catalog. Internal or test-only handlers may omit visible
metadata, while registry coverage tests prevent user-facing built-ins from
shipping without descriptions and help text. Registration rejects visible task
metadata unless both `short_description` and `help_text` are non-empty; hidden
internal/test task metadata is the only exception. Adding a user-facing task
therefore includes its Wiki documentation as part of defining the task,
not as an optional follow-up.

Visible task metadata also owns the concise `card_summary_formatter` used by the
routine authoring view. The formatter receives persisted task configuration and
an optional display-name resolver for stable references such as routine and
Counter IDs. Registration rejects visible metadata that does not provide this
presentation contract unless it explicitly declares that no configuration
summary is required. The page must not grow a second task-ID formatting catalog.

The Tasks frame follows the Activity Feed's compact card language without
reusing its event widget: stable category colors appear as narrow left accent
strips, while category text remains visible for accessibility. Normal actions
are dense one-line cards with an elided configuration summary. Structured
control flow is rendered as an expandable tree container: **If** owns real
nested task lists for IF, zero or more ELSE IF branches, and an optional ELSE,
and each child retains its normal task card and stable task ID. Drag-and-drop
moves the same persisted task nodes between the routine root and branch lists;
it does not create hidden routines or visual-only copies. The selected branch
executes inline, shares the current trigger context,
`automation.*` outputs, queue identity, and cancellation token, then returns to
the next task after If. Child failure or cancellation propagates through the
normal task failure semantics. The real **End Routine** action remains a normal
compact task rather than a visual `End If` sentinel.

The grouped routine tree uses the same card language as compact list rows. A
routine row shows only its elided name and queue on one line; its surrounding
tree supplies group organization, while trigger and task details remain in the
routine editor. Selection, disabled, and attention states are visual/card
states rather than extra descriptive rows.

Tasks, routines, attached triggers, and queues share one compact Automation
card language: dense spacing, elided text with full tooltips, category accents,
and consistent selection, disabled, and warning states. Their content remains
purpose-specific. Tasks show an action and concise configuration; routines show
their name and queue; triggers show a human trigger title and firing condition;
queues show identity plus only Default, paused, active, or pending state when it
is meaningful. Cards never expose persisted IDs or serialized configuration.

`core.end_routine` returns the explicit `end_routine` control action. This is a
successful early completion, not a task failure or cooperative cancellation.
The action propagates out of structured containers such as If until the current
routine executor consumes it. A called child routine is a boundary: End Routine
skips that child's remaining tasks, then Run Routine (or another task that calls
a routine) returns successfully and the parent continues. It never ends the
entire root execution, clears waiting queue items, pauses a queue, or undoes
completed actions.

`core.if` compares literal values or canonical Variables through the reusable
flat condition-list contract (`condition_join` plus `conditions`). Conditions
can be combined with AND or OR; intentionally deep expression groups and
temporal/Wait Until semantics are outside this contract. Released 0.3 single
conditions are normalized at the task-config boundary without changing routine
or task IDs and without a routine schema bump. Text comparisons may ignore
case; numeric comparisons parse exact finite decimals rather than binary
floating-point values. Empty and non-empty checks are unary. Only the selected
branch executes, an empty branch is valid, and If does not provide jump, label,
or `goto` behavior. ELSE IF is stored as a marked nested `core.if` in the prior
branch's `else_tasks`, so existing recursive execution, transfer, Backup, and
restore behavior remains authoritative. The tree editor owns child
add/edit/delete/reorder controls and supports nested If tasks directly.

Counter tasks use this same pipeline. A command, EventSub subscription, OBS
event, Core event, or manual routine execution can invoke any routine that
contains a registered Counter task. Counters do not own a parallel trigger
engine or call Twitch directly.

### Queues

Every routine references an `AutomationQueueDefinition`. The system-owned
**Default Queue** has the stable ID `streamhouse.default.queue`, is created and
persisted automatically, cannot be renamed or deleted, and uses the same queue
manager as every custom queue. New, imported, command-managed, Keyword/Phrase,
Ads, and other trigger routines select it automatically unless the user chooses
a custom queue. The routine editor therefore presents Default Queue as the
beginner default rather than offering a direct-execution/no-queue mode.

Queue policy supports:

- pause/resume;
- stopping the current routine while preserving later pending items;
- **Clear Pending** or **Stop All**, which also requests cancellation of the active routine;
- maximum pending length (25 for new queues; saved explicit limits are retained);
- overflow `reject_new` (default), `drop_oldest`, or `keep_latest`, without replacing active work;
- duplicate `allow`, `ignore`, or `replace`;
- delay between completed items.

Pending/current queue items and outcome counters are runtime-only. Queue
definitions, including pause and overflow policy, persist. Older definitions
without an overflow policy default to `reject_new`.
Deleting a custom queue reassigns its routines to Default Queue; loading an
empty or dangling pre-alpha assignment normalizes it to the same stable ID.
Submission and claiming are one thread-safe operation so Qt-triggered routines
and network-backed Chat Command workers preserve one-at-a-time queue behavior.
Nested routines remain part of their parent execution and do not enqueue a
second item. Each claimed root item owns one runtime-only cooperative
cancellation token shared by its nested routines and active cancellable task.
Cancellation never crosses queue boundaries. **Stop Current Routine** cancels
that execution chain and leaves later items queued; **Stop All** also removes
all waiting items. Completed side effects are not rolled back. Queue status
counts discarded work, and Run History keeps recent payload-free outcomes for
rejected, cancelled, or superseded work. Cancelled routines are recorded as
**Cancelled**, not completed or internally failed. An
intentional End Routine result is recorded separately as **Completed Early**;
the queue proceeds normally and retains its waiting entries.
Live Twitch WebSocket EventSub dispatch admits matching routines without
executing them inline. The existing Qt timer starts at most one ready root
per tick, rotating across queues to avoid starving a ready custom queue. Tasks
retain their existing execution-thread contracts. Run History batches burst
updates and adds rows incrementally instead of rebuilding tables per result.

Core **Timer** is an ordinary Automation trigger. One Qt-owned scheduler tracks
all enabled timer definitions without sleeps or a thread per timer. Exact mode
starts a fresh configured interval after each firing. Random mode samples a new
delay within the configured range after every firing. Independent minimum and
maximum units support milliseconds, seconds, minutes, and hours. Positive
decimal values normalize exactly to whole milliseconds; the 100 ms safety floor
prevents runaway queue production. Each firing publishes through
`AutomationService`, so the routine's configured queue—including Default Queue
fallback—owns ordering, duplicates, accumulation, cancellation, and history.
Editing, disabling, re-enabling, or deleting a trigger replaces or cancels its
runtime schedule; shutdown cancels every timer. Only configuration persists:
Hub startup begins fresh intervals, does not catch up downtime, and never emits
a burst of missed runs. The first-class **Automation > Timers** tab is a
management/status projection over this same store and scheduler. It reads
immutable runtime deadline status for live countdowns and never owns scheduling
or another persistence format.

Core **If** is an event-driven Automation trigger over the same flat AND/OR
condition model used by the Core If task. `CoreIfTriggerRuntime` derives the
canonical global Variable dependencies, records an initial runtime-only Boolean
baseline without firing, and emits only false-to-true, true-to-false, or either
transition according to the configured mode. `VariableRegistry.notify_changed()`
is the provider-neutral change boundary: custom Variables, counters, Hub/Twitch
state, Music state, and module-owned OBS state publish their affected canonical
names. A queued Qt boundary coalesces worker-thread notifications before affected
triggers are reevaluated; Core never imports Twitch or OBS implementations and
there is no polling loop. Disabled, edited, or newly enabled triggers establish a
fresh baseline, and runtime Boolean state is never persisted.

Run History is a bounded, runtime-only view of executions that actually
started; merely accepting an item into a queue does not create a completed-run
entry. `RoutineExecutionResult` retains root timing, queue/trigger metadata,
ordered task results, selected structured branches and their child task results,
intentional early-completion control actions, and nested routine results for the
details window. Initial and final Variable views belong to that same root
execution (or individual Task test) and are keyed by the existing queue item
or Task-test event identity. Nested routines and If tasks write to the existing
root context and do not create a second snapshot. The mutable execution
mapping tracks origins as trigger values, registry values already
materialized by normal execution, and Task writes. Capture does not query
providers, resolve additional Variables, or refresh providers after the last
Task. Pending-only outcomes have no snapshot.

Snapshot values are filtered before entering Run History. No private chat or
redemption text, credential-like values, known HTTP response bodies, or
detectable copies are retained. Arbitrary unlabeled or transformed secrets
cannot be reliably recognized. Each view is bounded to 96 Variable rows,
2,048 characters per value and 16,384 characters total across names, sources,
and values. Retention remains the latest 200 entries, in memory only. The
details dialog reads those immutable views on demand; it never substitutes
current live values or rebuilds history tables per Variable.

### Variables

`CustomVariableStore` owns:

- **global** variables: persisted across launches;
- **session** variables: cleared when Streamhouse Hub closes;
- **routine** variables: context-only, shared with nested routines during one
  execution.

`products/hub/automation/variable_registry.py` is the authoritative metadata,
resolution, placeholder, alias, and write-routing layer for modern Hub
variables. Canonical names use `namespace.name` or deeper dotted scopes such as
`counter.<stable_id>.user.stream`. `VariableDefinition` records the canonical
name, display name, description, type, source, category, availability, required
context keys, a provider-owned human-readable context label, optional default
and preview values, alias status, and whether the owning provider supports
writes. Valid types are `text`, `integer`, `number`,
`boolean`, and ISO-8601 `datetime`. Providers are registered by `MainWindow`;
malformed names, duplicate names, provider collisions, alias collisions, and
alias loops are rejected. Reserved built-in namespaces currently include
`stream`, `user`, `chat`, `command`, `keyword`, `event`, `counter`, `obs`,
`hub`, `custom`, `automation`, `ads`, `channel_points`, `subscription`, `raid`,
`soundboard`, `target`,
`channel`, `socials`, and `serverinfo`.
Current providers expose:

- cached Twitch stream values: `stream.title`, `stream.category`,
  `stream.viewer_count`, and `stream.game_id`;
- `stream.uptime`: elapsed time from the current Twitch stream's reported
  start, calculated when resolved as `HH:MM:SS` (hours can exceed 24).
  It returns `00:00:00` when offline or when no valid start time is known.
- contextual `user.*` and `chat.*` values from the current trigger;
- contextual Chat Command values `command.name`, `command.data`,
  `command.target`, and `command.uses`, where data is the trimmed raw text
  following the recognized command;
- contextual Keyword/Phrase values `keyword.message`, `keyword.match`,
  `keyword.before`, and `keyword.after`;
- cached and calculated Twitch ad state as `ads.*`, plus contextual
  `ads.requester.*` values when an Ads Started event supplies them;
- contextual Channel Point Redemption data as `channel_points.*`, including
  stable reward/redemption IDs, title, cost, prompt, optional viewer input,
  status, and redemption time;
- contextual subscription/resub/gift data as `subscription.*`, including
  normalized tier, gift/Prime/anonymous state, month counts, message text, and
  gift totals when Twitch supplies them;
- contextual incoming/outgoing raid data as `raid.*`, including direction,
  source, target, and viewer count;
- automatically available Hub-owned Channel Information as `channel.schedule`,
  `channel.rules`, `socials.<service>`, and `serverinfo.details`;
- configured counter scopes as `counter.<counter_id>.total`, `.stream`,
  `.user.total`, and `.user.stream`;
- the observed OBS program scene as `obs.current_scene`;
- Hub uptime and Twitch/OBS connection booleans as `hub.*`;
- persisted/session custom values as `custom.<name>`.

Availability/lifetime is metadata, not a sample-value inference:

- **Global** definitions may resolve whenever their provider has valid state.
  A provider can still report one unavailable while disconnected or before a
  cached value has been observed.
- **Contextual** definitions require trigger/event data. `user.*`, `chat.*`,
  `command.*`, `keyword.*`, `ads.requester.*`, `channel_points.*`,
  `subscription.*`, `raid.*`, and
  `counter.<id>.user.total` and `.user.stream` never
  invent a viewer, message, requester, or fallback value.
- **Temporary** definitions describe task/action outputs that exist only in the
  current routine execution after their producing task has run. They are not
  registered as permanent global variables. Nested routines intentionally
  share their parent's routine context; sibling executions do not.

Registry text rendering accepts only canonical dotted `{variable.name}`
placeholders. Unavailable values retain the original placeholder by default and
registry resolution emits a debug diagnostic; callers may explicitly supply a
fallback. Definition preview/sample values are documentation metadata only:
authoring tables, pickers, and message previews never present them as current
runtime values.

Provider writes are opt-in. `custom.*` writes use `CustomVariableStore`, and a
writable `counter.<id>.total` value uses `CounterService.set_value()` for the
existing channel lifetime total. The other counter scopes are read-only;
especially, a registry write does not carry a safe viewer identity. Twitch,
chat, OBS, and Hub runtime state remain read-only; the variable layer is not a
backdoor around their service actions.

Counter variable names always use the immutable counter ID, never the editable
display label. The four canonical mappings are `counter.<id>.total` for channel
lifetime, `.stream` for the current Twitch stream, `.user.total` for the
triggering user's lifetime value, and `.user.stream` for that user's current-
stream value. User scopes resolve only from the triggering viewer's stable
Twitch user ID. Without that context they remain discoverable but explicitly
unavailable and never substitute the channel value, invent zero, or create a
viewer entry. All four definitions remain discoverable; a scope disabled in
Counter Setup reports **Counter scope is not enabled**. Stream scopes use the
existing Twitch stream identity and are unavailable while no stream is active.
There is no ambiguous `counter.<id>` definition or compatibility alias. Integer
and Decimal definitions retain their configured numeric behavior.

The Automation **Variables** tab is a definition reference as well as a live
value view. It always lists registry definitions, including contextual
`command.*`, `keyword.*`, `ads.requester.*`, `channel_points.*`,
`subscription.*`, `raid.*`,
viewer/chat/user, and OBS event definitions when no matching routine is
running. **Current Value** and
**Status** distinguish a known definition from a value that is presently
available; the page never substitutes preview data for a live value. Compact
Context and Lifetime columns use provider metadata such as **Chat Command
routine**, **Keyword / Phrase routine**, **Ads Started**, **Viewer context**,
and **Routine**. Search covers canonical name, display name, description,
source, category, and context label. Source filtering, copy actions, and
custom-variable creation/edit/delete remain available. Generic canonical
aliases may be hidden from normal browsing, but no pre-alpha compatibility
aliases are registered.
Custom records persist
in `automation/variables.json` using atomic replacement and now include `text`,
`integer`, `number`, `boolean`, or ISO-8601 `datetime` metadata plus an optional
description. The reusable picker in `products/hub/ui/variable_picker.py` uses
the same registry metadata, groups and filters by source/category, and provides
the selector and cursor-position insertion behavior used by Variables and every
registry-declared templated task field. Contextual definitions remain
discoverable when unavailable and state their required context. Module-owned UI
uses this Core picker rather than defining provider-specific picker catalogs.
Picker-backed editors also attach the shared Variable autocomplete. It filters
the same canonical definitions and editor-specific outputs, shows context
metadata without fetching values, and inserts only the selected placeholder.
The Live chat input shares the same popup. Its Twitch contribution supplies
slash syntax from the existing action catalog, enabled command and alias names
from the command store, and mention logins from local chatter history. These
are insertion-only suggestions; dispatch, authorization, and confirmation
remain on the existing send path. Mention highlighting is computed once for
incoming rows against the authenticated broadcaster identity, then rendered
without rescanning the timeline.

`VariableRegistry` remains authoritative for both definitions and resolved
values, while Variables UI consumers use separate update paths. Runtime value,
availability, or detail changes update existing rows in place by stable
Variable identity; they do not clear or reorder the table. Definition/catalog
changes may rebuild rows, but the page restores its active search/source
filter, sort state, selected Variable, and scroll position where those entries
still exist. High-frequency provider updates such as music position therefore
cannot drive full UI reconstruction.

The flat variable catalog and flat placeholder path have been removed. Domain
values use their provider namespace, stored values use `custom.<name>`, and
routine-scoped task outputs use `automation.<name>`. Typed output definitions in
`products/hub/automation/variable_outputs.py` describe each output's name,
type, source task, lifetime, description, and preview without globally
registering temporary values. Same-name temporary outputs retain deterministic
task-order overwrite behavior. Counter tasks do not manufacture outputs: later
tasks read the refreshed canonical `counter.<id>.*` provider value.

The Variables page also derives read-only configured-output references from
the current `RoutineStore` using the same
`generated_output_definitions()` metadata as task editors. A reference shows
the canonical `automation.<name>`, producing task, routine, and the task number
after which it can exist. These references refresh after routine/task changes
and disappear when the producer is removed. They are not registered as global
variables, do not alter runtime resolution, and never imply a current value.
The task editor's Variable Picker remains the enforcement point for task-order
visibility: only outputs from earlier tasks are offered. Inside an If branch,
earlier children are visible to later children. After the If, configured outputs
from either branch are discoverable because either may be selected at runtime;
only outputs actually produced by the selected branch receive a runtime value.

The waited **Run Python Script** task exposes a per-process `hub` adapter with
only `set_output()`, `get_variable()`, and `log()`. The adapter receives an
allowlisted snapshot resolved through `VariableRegistry`, returns validated
`automation.*` values into the same mutable root-execution context, and routes
script log requests through the centralized redacting logger. It is not a
service registry or automation engine: scripts receive no stores, credentials,
Qt objects, or action services. Each invocation has a unique protocol token and
closes its context when the child process finishes; background scripts do not
retain this execution-scoped bridge. Dynamic script output names are runtime
values and are not falsely predeclared in the global Variables catalog.

`ChannelInformationVariableProvider` reads the same thread-safe configuration
store used by **Twitch > Channel Information**. All eight `socials.*`
definitions, `channel.schedule`, `channel.rules`, and `serverinfo.details`
always exist; unconfigured fields resolve to empty text. There are no exposure
flags. Social text/Include controls are UI-only drafts until that row's
**Update** action. `TwitchCommandTriggerStore.commit_social` stages changes
using the normal managed-template factories, then `ChannelInformationStore.save`
persists the configuration and prepared command/routine files before publication.
Ordinary write failures restore previously written files and backups without
publishing the draft. Cross-file power-loss recovery is not provided.
The page refreshes command/routine/Variable views only after success.
**Include in !socials** controls composition, not Variable availability or the
per-social command. Existing `!discord`/`!youtube` defaults are activated by
non-empty committed links; `!socials` requires at least one included non-empty
link. Clearing required setup disables the managed default while preserving
identity; custom commands are untouched. Schedule/Rules/Server Information use
their existing separate Save workflow, also with committed-only resolution.
Automation reads this Hub-owned state through Variables rather than Get tasks.

Output-producing task editors store a validated leaf ID such as `random_line`
and show its canonical placeholder, `{automation.random_line}`, beside the
field. A flat `{random_line}` placeholder is invalid. The task editor and
Variable Picker expose only outputs produced by earlier tasks in the selected
routine; an output does not exist before its producer succeeds. Successful
outputs remain in that execution's mutable routine context for all later tasks
and nested routines, then disappear with the execution. They do not enter the
registry's global provider catalog, persist to disk, or leak into sibling or
later executions.

Variable precedence when preparing a trigger is:

1. raw source-event fields enter the provider as internal context;
2. registry providers publish canonical contextual, global, and custom values;
3. typed `automation.*` outputs are added as tasks execute.

Custom creation is constrained to `custom.*`; its namespace cannot collide with
provider-owned definitions. Custom-variable schema versions before version 3
were never publicly released and are intentionally rejected for reset rather
than migrated. Version 3 and later public schemas are supported upgrade inputs.
Twitch authentication storage is independent and was not changed by this
cleanup.

`VariableRegistry`, its providers, and typed output definitions are now the only
Variables metadata, validation, preview, resolution, and domain-write path.

### Task providers

Core HTTP Request uses Qt's asynchronous networking while the existing task
bridge waits for its result. It does not reuse application credentials, use
cookies or proxies, or follow redirects. Hub submits one operation to Qt and
does not schedule application-level retries. Qt can resend eligible requests
(such as PUT) after some connection failures, so delivery is not guaranteed
to occur exactly once. Saved settings support a fixed
unauthenticated origin, non-secret path, media-type headers, and an optional
runtime request-body Variable. Response bodies are bounded, stay in the
root execution context, and are excluded from automatic Run History.
Routine Transfer imports HTTP Request and Keyboard Press disabled for review.
Keyboard Press sends one Windows foreground shortcut without changing focus.
Stop Audio uses the same playback owner as Core Play Audio; it does not
control OBS, the standalone Music Player, or device volume.

Handlers are registered in `MainWindow` with one stable lowercase task type.

| Provider | Files | Current capability groups |
| --- | --- | --- |
| Core | `products/hub/automation/core_tasks.py`, `products/hub/automation/value_tasks.py` | applications, interruptible Wait/random delays, service waits, paths/URLs, notifications, audio, Python scripts, duration formatting, conditional text selection |
| Variables | `products/hub/automation/variable_tasks.py` | create/delete/adjust/toggle variables, nested routines |
| Logic | `products/hub/automation/logic_tasks.py` | End Routine, input, random number/choice, structured If, switch, while |
| Files | `products/hub/automation/file_tasks.py` | read text/random/specific lines, write, existence, line count |
| Control | `products/hub/automation/control_tasks.py` | enable/disable routines/tasks, pause/clear queues |
| Twitch | `products/hub/twitch/tasks.py` | chat/pinned chat, shoutouts, ads, moderation, redemption results, user/stream/follow lookups, enabled-command lists, and social-message building |
| Counters | `products/hub/counters/tasks.py` | four multi-scope mutation tasks: Increase, Decrease, Set, and Reset; amounts/values accept numeric literals or modern Variables |
| OBS | `products/hub/obs_service/tasks.py` | scenes, sources, inputs, filters, media, outputs, hotkeys, raw request |

Counter definitions and values remain Hub implementation. A definition has an
immutable ID, editable display labels, Integer or Decimal numeric type,
configured reset/start value, minimum, and display precision. Decimal values
use exact decimal arithmetic and persist as decimal strings; display rounding
never changes the stored value. Optional singular/plural display units (for
example `cup`/`cups`, `L`, or `points`) are presentation-only; canonical
Variable values stay numeric. Renaming a counter does not change its storage
file or canonical Variables. Counter schema version 2 is part of the public
Alpha baseline; older, never-public development counter files reset rather than
migrate.

`CounterService` owns every mutation from the setup page, task providers, and
registry-routed shared writes. It uses the real stream ID cached by the Twitch
channel snapshot refresh and never creates a process-lifetime or offline
stand-in stream. Viewer operations use the triggering viewer's stable Twitch
user ID and fail with `missing_viewer` when it is absent. Each named counter has
an independent read-modify-write lock and atomic JSON replacement, so selected
scopes commit as one task transaction without serializing unrelated counters.
Fresh stores remain absent/empty until explicit counter creation. Operations
return structured statuses (`success`, `partial_success`, `skipped_known_bot`,
`missing_counter`, `disabled_counter`, `missing_viewer`, `stream_unavailable`,
`invalid_configuration`, `invalid_value`, `minimum_reached`, or
`persistence_failed`).

Automation exposes a single **Counter** category with **Increase**,
**Decrease**, **Set**, and **Reset**. A new task selects every scope enabled by
its Counter definition by default; users may narrow it to any non-empty subset,
and one execution applies the same operation to every selected scope. Saved
single-scope tasks normalize to a one-item `scopes` list and therefore retain
their exact behavior. Increase/Decrease default to `1`.
Their Amount fields and Set's Value field accept an exact numeric literal or a
single resolvable modern placeholder such as `{command.data}`,
`{custom.some_number}`, or `{counter.other.total}`. Invalid, unavailable, or
non-numeric input fails the task without writing Counter state. Reset restores
the definition's configured reset value. Counter tasks do not own triggers or
outputs: triggers supply context, tasks mutate through `CounterService`, and
later tasks read the registry provider.

A Chat Command strips the recognized command and exposes the remaining raw
text, with separator whitespace trimmed, as `command.data`. For example,
`!counterset 4.5` can drive Counter -> Set with `{command.data}`, and
`!coffee 0.5` can drive Counter -> Increase. No Counter-specific command logic
or numbered argument Variables exist.

The Counters management page is presented inside Core Automation. Definitions,
named value files,
transactional updates, and automation providers remain in
`products/hub/counters/`. Successful `CounterService` mutations notify a
MainWindow-owned Qt bridge so worker-thread Automation changes repaint the page
on the UI thread. Twitch stream online/offline and channel-snapshot transitions
use that same bridge after the authoritative current stream ID is updated; the
page does not cache a separate stream/session identity or poll for changes.

The Users workspace reads viewer identity, observed bot status,
observed Twitch roles, and first/last seen from the chatter-history store. Stable Twitch
user ID is authoritative; a changed login or display name does not create a new
record. Twitch role values remain Unknown until chat badges or a complete
channel snapshot confirms them. The workspace reuses the chat moderation menu
and edits only `viewer_total` and `viewer_stream_total` through `CounterService`;
it does not own a parallel user, moderation, or counter store. User-defined
many-to-many memberships use one authoritative `UserGroupStore` v1 domain keyed
by stable Twitch user and group IDs. Protected system groups and custom groups
share this store and query service. Bots drives bot filtering; Regulars is
derived from observed participation. Viewers is a display fallback; an explicit
legacy Viewers designation becomes membership of a protected, editable
Regulars suppression group in the same v1 payload. It blocks local automatic
classification without changing Twitch roles or bot status. Automation
stores only the group ID; rename therefore preserves references and deletion
leaves them visibly unresolved.
Selected-viewer
writes capture immutable counter, user, scope, exact-value, and confirmed-stream
identity before worker dispatch. Completion returns through a queued Qt signal;
only a still-matching selection is repainted, and completed workers are released.

A future Set-task option to ask for a value when a manual/button/hotkey routine
runs is intentionally deferred. Alpha does not introduce a generic runtime
prompt framework for this use case.

### Twitch chat timeline

`products/hub/twitch/models.py` preserves Twitch's message, fragment, badge,
reply, reward, source-channel, and broadcaster metadata. The presentation-
independent session timeline in `products/hub/twitch/chat_entries.py` wraps
those immutable messages as normal, Twitch-event, moderation, or Hub-system
entries. It retains at most 1,000 entries by default and supports per-user
recent-message lookup and message deletion state.

`products/hub/ui/structured_twitch_chat_view.py` renders the bounded model in a
single Chromium surface rather than allocating one Qt widget per message.
Normal messages remain compact and borderless. Special entries alone receive
an accent/background. DOM rows are pruned with model history; new content
scrolls only when the viewer was already near the bottom. Scrolling upward
pauses following and counts pending entries behind a compact Jump to latest
control; manually returning to the bottom resumes following. Moderation
removals preserve that reading state, while a full clear resets it. The view
emits the selected structured entry, while reply/copy/user details and
moderation are coordinated by `MainWindow`.

The manual composer submits one message at a time through its Qt-owned
sender in `products/hub/ui/twitch_chat_input.py`, without blocking the
editor. The worker reuses TwitchService's Helix send path, with the
broadcaster and connection/auth session captured at submission. It returns
the result through a queued Qt slot rather than broadcasting stale errors.
An earlier composer slash action takes precedence, and the slot only clears
the unchanged submitted draft. Shutdown invalidates the receiver and
cancels work that has not started; an already-issued request is not retried
or recalled.

EventSub already identifies cheermote fragments by prefix, Bits amount, and
tier. `TwitchService` asynchronously caches the broadcaster/global definitions
from Helix Get Cheermotes, and the renderer maps only those structured
fragments to Twitch's dark animated (or static fallback) tier artwork. Ordinary
text is never token-replaced; missing definitions retain Twitch's original
fragment text. Artwork remains transient and is cached by the Chromium surface.

`products/hub/twitch/slash_commands.py` owns the read-only metadata and parser
for API-backed chat slash actions. The chat input uses that registry for local
completion, while Wiki uses it for reference content. Selection prepares text
but never executes it. Explicit submission runs on a worker and routes through
`TwitchService` to the same moderation and Mod/VIP role paths used by the
Chatters/Users context menu, plus chat settings, clear, raids, announcements, and
shoutouts. The Shoutout User task and `/shoutout` share the same
`TwitchService.send_shoutout()` user-resolution and Helix action boundary.
The Get User Info task resolves a target through `TwitchService`, combines the
official user and channel-information responses, and publishes temporary
`automation.user.*` outputs without mutating the triggering `user.*` context.
The Get User Clip task keeps Twitch's selected clip metadata and publishes
separate routine-scoped outputs: `automation.clip_url` is Twitch's normal share
URL, while `automation.clip_embed_url` is its normalized OBS/browser-source
iframe URL. Clip selection does not create a hidden WebEngine player or attempt
to resolve Twitch's temporary CDN media URLs.
Unknown slash text is not sent blindly to Twitch.

Ordinary Hub chat composition reuses the shared Variable Picker and resolves
the authored template through `VariableRegistry` immediately before dispatch.
Only global/provider definitions are authorable there because chat has no
Automation trigger context. Missing or unavailable placeholders remain intact;
the editor and session-only sent history retain the authored template.

Python-script tasks expose trigger context only through `STREAMHOUSE_*`
environment variables.

Adding a task requires more than a handler. See **Adding an automation task**.

### Trigger providers

Core Custom Events use a queued Qt handoff before publishing matching
`TriggerEvent` instances through the normal Automation service and routine
queues. Receivers get only the event's name, optional text, and sender name
as `core.custom_event.*` contextual Variables. The dispatch carries a
runtime-only routine ancestry: it skips ancestors and stops extending a
chain at the existing routine nesting limit. Independent sends are not
throttled. Pending broadcasts are discarded at shutdown.

Core system triggers persist their type-specific optional `system_config` in
the existing Core trigger store. A single Qt runtime owns their timer, native
Windows hotkey registrations, and filesystem watcher. Process snapshots
(one per second while needed) and path metadata reads run off the GUI thread;
observed events return through queued slots and the regular Automation queue.
Schedules use system-local time, do not catch up missed runs, skip DST gaps,
and use the first fold of a repeated wall time. File watches sample metadata,
reattach after replacements, and do not inspect contents. Backup keeps IDs
and enabled state. Routine Transfer creates new IDs and imports these triggers
disabled so shortcuts, schedules, and machine-local paths can be reviewed.

Set Trigger State resolves a stable routine/trigger pair against the Core
and Music stores or the available Twitch/OBS provider stores. Provider
stores own the persisted write and Core Timer/If lifecycle notification.
Backup follows the bound target routine and preserves IDs. Individual
Routine Transfer retains the reference for inspection but requires explicit
relinking before the imported task can change any trigger.

| Provider | Store | Persisted file | Examples |
| --- | --- | --- | --- |
| Twitch commands | `TwitchCommandTriggerStore` | `twitch/commands.json` | configured `!command` triggers, aliases, permissions, cooldowns, statistics, and default-template provenance |
| Twitch activity | `TwitchEventTriggerStore` | `twitch/event_triggers.json` | follow, sub/resub/gift, cheer, incoming/outgoing raid, reward, online/offline |
| Twitch Channel Point Redemption | same as above | same | one broadcaster EventSub subscription, local matching by stable reward ID or Any Custom Reward |
| Twitch first message | same as above | same | once per viewer per stream with offline grace reset |
| Twitch Keyword / Phrase | same as above | same | Contains/Exact/Starts With/Ends With chat matching with case, whole-word, and per-trigger bot-message controls |
| Twitch Ads | same as above | same | 5/3/2/1-minute warnings, EventSub-backed Ads Started, Hub-calculated Ads Ended |
| Core | `CoreTriggerStore` | `automation/core_triggers.json` | application started/closing |
| Core Timer | `CoreTriggerStore` + `AutomationTimerScheduler` | `automation/core_triggers.json` | exact intervals or a newly sampled random interval range |
| Core If | `CoreTriggerStore` + `CoreIfTriggerRuntime` | `automation/core_triggers.json` | edge-triggered global Variable conditions using the shared AND/OR condition contract |
| OBS | `ObsTriggerStore` | `obs/triggers.json` | connection, scene, source, audio, media, output changes |
| Music | `MusicTriggerStore` | `automation/music_triggers.json` | normalized track, playback, volume, and usable-connection transitions owned by `MusicPlayerService` |
| Soundboard | button record in `SoundboardStore` | `twitch/soundboard.json` | local preview or Extension button |

The first-message trigger is synthesized from accepted chat messages, not a
native EventSub subscription. It ignores broadcaster/bot messages, tracks the
stable Twitch viewer ID per trigger, resets on a new stream ID, and preserves
current-stream state through Hub restarts and brief offline periods according
to `reset_minutes`. An incoming raid starts the shared, configurable First
Message suppression window (enabled with a three-minute default); viewers who
chat during it are marked seen without publishing First Message triggers, while
commands and Keyword/Phrase remain active. A newer incoming raid restarts the
window, same-stream restart preserves its remaining time, and a new stream
clears it. Twitch supplies no raid-viewer roster, so suppression is deliberately
global. `twitch/first_message_state.json` is bounded trigger bookkeeping for the
current stream, not historical viewer analytics, and suppressed messages do not
create Run History executions.

`TwitchEventTriggerStore` schema v4 owns both trigger definitions and the shared
First Message raid-suppression settings. An obsolete trigger format that was
never publicly released is discarded during startup, its stable IDs are removed
from routine links, and a clean v4 live/recovery pair is written before automatic
Backup runs. Publicly shipped versions require migration instead. Routine Backup
projections retain the shared First Message settings alongside selected Twitch
triggers.

Keyword/Phrase is a separate chat concept from Chat Command. Its trigger
context is fresh for one routine execution, keeps normal `user.*`/`chat.*`
data, and never manufactures `command.*`. Each trigger ignores known bot
messages by default; disabling **Ignore bot messages** allows bots only for that
specific Keyword/Phrase trigger. Bot classification never enables Chat Command
dispatch. Ads warnings are deduplicated per
scheduled timestamp and reset when Twitch moves the schedule. Ads Ended is an
estimated Hub event derived from the EventSub start time plus duration because
Twitch does not publish a public ad-break-end EventSub event.

Subscribe Automation represents a direct paid or Prime subscription and
therefore excludes `channel.subscribe` events whose official `is_gift` field is
true. Gift Subscription owns the one aggregate gifting execution and exposes
its count; gifted-recipient subscribe events may still update Activity and
subscriber/user state without publishing Subscribe routine triggers.

Built-in Chat Command definitions remain code-owned. The self-contained
`!uptime`, `!followage`, `!accountage`, `!title`, `!game`, and `!commands`
definitions materialize enabled managed routines when the command store loads,
so a clean Hub can use them without a configuration step. Setup-dependent
defaults remain unconfigured templates; committing social or Channel
Information setup can create/enable those defaults without visiting Commands,
and clearing setup disables them. Materialized defaults and custom commands use
normal managed Automation routines in the shared **Commands** group by default. Group
placement is user-owned organization, independent of trigger type: attaching a
command to an existing routine preserves its group, and command edits,
reconciliation, reload, and managed default/social synchronization never move a
routine back to **Commands**. Managed command ownership covers trigger/routine
identity and setup synchronization, not group ownership. The group is created
on demand and removed under the existing empty-group cleanup rules.
`twitch/commands.json` therefore stores materialized defaults and custom commands, while
`automation/routines.json` remains authoritative for their routines and group
placement.

Twitch owns the separate informational `twitch/external-commands.json` store
(schema v1). These entries never enter trigger resolution, managed routines,
or command statistics. The Commands page manages them and Build command list
combines their enabled names with eligible Hub commands. Saved overlaps do
not change which command executes; Hub-owned names take priority in listings.

## Twitch subsystem

Twitch's active EventSub Automation subset is distinct from the reference
catalog. Stream information, redemption updates, polls, predictions, Hype
Train, Shield Mode and shoutouts register as optional scoped subscriptions
on the existing broadcaster WebSocket. Additional Helix requests run in a
cancellable worker keyed to the fresh session; native transfers keep
existing subscriptions. The existing ingress deduplicates message IDs, and
the Twitch Automation store and contextual Variable provider project each
notification without changing persistence schemas. See [Twitch Automation
events](../hub/twitch.md#automation-event-triggers).

Poll and Prediction tasks use `products/hub/twitch/engagement.py`, composed
by `TwitchService`, to validate inputs and lifecycle transitions and consume
authoritative broadcaster Helix responses. `engagement_tasks.py` adapts
that service to Core Automation: network operations run off the Qt GUI
thread, and outputs stay in the existing execution context. The module's
Engagement page uses the same service and broadcaster/family in-flight
write guard. It loads transient state through Qt workers and uses the
existing Qt bridge for EventSub updates. Hype Train initial and
reconciliation reads share the Pass 2B status operation. The Activity Feed
projection is independent of the Automation trigger dispatch and uses
bounded in-memory lifecycle deduplication. No engagement persistence or
parallel EventSub producer exists.

Pass 2B adapts the existing Twitch service and Helix paths through
`general_actions.py` and `general_tasks.py`. Stream changes share the
channel update path; reward state changes share management updates after an
ownership read. Raid page and Automation calls share broadcaster-scoped
pending Raid state in `TwitchService`. The page receives local initiation
and cancellation state through queued Qt signals; only Twitch EventSub
confirms completion. Hype Train status and clip results are published only
in the current Automation execution context.

### Authentication

`products/hub/twitch/auth.py` implements Twitch public-client Device Code OAuth.
Broadcaster and bot identities use distinct `TwitchAuthService` and encrypted
token files.

The polling loop follows RFC 8628:

- `authorization_pending`: continue at the current interval;
- `slow_down`: add five seconds to all later polls;
- `access_denied`: fail immediately with a visible denial;
- `expired_token`: fail immediately;
- any other HTTP 400 reason: stop and surface it.

`products/hub/twitch/token_store.py` encrypts tokens with Windows DPAPI. Explicit
sign-out is the only credential deletion path in the auth service. Restore,
periodic maintenance, and API 401 recovery distinguish temporary or indeterminate
failures from confirmed rejection. The existing timer retries suspended
validation without publishing an unvalidated token. If a known identity's
refresh grant rotates but subsequent validation is interrupted, the replacement
can be checkpointed in the protected file and is still validated on restore.
Generation and identity checks serialize credential publication with sign-out
and account replacement. API 401 recovery refreshes with
a cooldown against refresh loops. Outgoing chat sent through a configured bot
identity has a token-specific recovery boundary: the first HTTP 401 performs one
serialized bot-token refresh and retries that message once with the same bot
identity. Concurrent rejections of the same token share the refreshed
credential. Temporary failures suspend a rejected bot token until maintenance
can validate it or renew it; a confirmed rejection or second 401 requires
reauthorization. Neither path deletes the bot's saved credentials or changes
the broadcaster's credentials.

### Live transport

`products/hub/twitch/live.py` contains:

- `TwitchHelixClient` for REST resources and actions;
- `TwitchEventSubSocket` for EventSub WebSocket sessions.

`products/hub/twitch/service.py` coordinates auth, broadcaster channel identity, two
EventSub sockets, subscription creation, parsing, and public operations used by
UI/tasks. Chat and activity have distinct ownership even when both use the
broadcaster token.

- The chat socket uses the selected bot or broadcaster identity. A bot
  identity replacement retires only this socket. A healthy same-identity
  reauthorization keeps its subscriptions and supplies the latest token on a
  future fresh welcome.
- The broadcaster-authorized activity socket owns channel activity,
  moderation and Automation subscriptions, and its own recovery. Bot
  reconciliation neither closes it nor resets its deduplication, registration
  state or the local HTTP listener.
- Socket-specific generations reject callbacks from retired connections.
  Fresh welcomes register each role once; Twitch-directed session transfers
  retain server-side subscriptions rather than creating them again.

`TwitchService.transport_health` is the read-only authority for the current
chat and broadcaster EventSub transport states plus the accounts participating
in chat. A separate bot authorizes the chat socket, while the broadcaster
remains a chat participant for broadcaster sends and channel moderation. The
service publishes changes through the Twitch Qt bridge for the Account page;
the page does not poll or maintain a second transport lifecycle.

`products/hub/twitch/catalog.py` is the subscription catalog. `products/hub/twitch/parser.py` converts
payloads into typed models from `products/hub/twitch/models.py`.

Accepted chat becomes `TwitchMessage`; non-chat notifications become
`TwitchEvent`. Raw diagnostic records remain separate from the human activity
feed.

The broadcaster-authorized EventSub socket also owns the dedicated Twitch
moderation subscriptions. `TwitchEventTriggerStore` normalizes those events,
including splitting one `channel.ban` notification into exactly one permanent
ban or timeout Automation type. The trigger layer consumes the normalized
event and canonical context; it does not create a second moderation socket,
store moderation history, or parse notifications in UI widgets.

The in-memory live Chat timeline retains Twitch message and user IDs so chat
moderation notifications can remove one message, one user's visible messages,
or the whole visible timeline authoritatively. This does not delete persistent
Activity or chatter/user records. Moderation notifications reach widgets only
through the Twitch Qt bridge's queued signal boundary.

Stream online/offline notifications update the operational live state and Ads
controls immediately; snapshot requests predating that transition are ignored.
Periodic channel snapshots continue to detect already-live channels and supply
viewer counts and ad schedules. `AdsService` normalizes both observed Helix Unix
seconds and documented/EventSub RFC3339 timestamps to UTC. Its cached preroll
time is shown as compact text on Chat, not as a progress bar.

### Message handling in MainWindow

An accepted non-bot chat message can feed several independent consumers:

1. Twitch chat rendering;
2. chatter/session counters;
3. custom command dispatch;
4. Keyword/Phrase and first-message automation;
5. RAM recent-chat context;
6. AI reply decision queue;
7. opt-in memory buffer/training capture.

Keep these consumers independent. A failure in AI or memory must never prevent
chat display or command automation. Known bot messages remain excluded from
commands, First Message, AI, and memory. They reach Keyword/Phrase evaluation
only so an individual trigger with **Ignore bot messages** disabled can opt in;
the backward-compatible default remains to ignore them.

### Simulation

`products/hub/twitch/eventsub.py` implements signed webhook processing and a local listener
for developer simulation. `products/hub/twitch/simulator.py` produces test payloads.
Simulation should traverse the same parser, bus, activity, and automation path
as live events whenever possible.

## OBS subsystem

The trusted bundled module `streamhouse.obs` lives at
`products/hub/modules/bundled/obs/`. `ModuleRegistry` owns its lifecycle. The
module contributes its primary OBS tab, actions, Automation task handlers,
trigger provider/store, canonical Variables, and safe Backup configuration.
`MainWindow` no longer constructs or shuts down the OBS service directly.

`ObsWebSocketService` implements OBS WebSocket 5.x over Qt WebSockets for that
module.

- connection config: `products/hub/obs_service/config.py`;
- password: separate DPAPI secret;
- normalized models: `products/hub/obs_service/models.py`;
- trigger matching: `products/hub/obs_service/triggers.py`;
- automation tasks: `products/hub/obs_service/tasks.py`.

Public paths and schemas remain unchanged: non-secret connection data stays in
`obs/connection.json`, the DPAPI password stays in `obs/password.dat`, and OBS
triggers stay in `obs/triggers.json`. No data migration or compatibility runtime
was introduced. The default audio input remains supported and now appears in
the OBS tab under Automation Defaults rather than connection settings.

Reusable stream/record/scene/mute operations are registered as namespaced Core
actions. Matching existing OBS tasks invoke those actions; specialized OBS
tasks continue to use the module-owned completion-aware service boundary.
When the module is disabled, OBS tasks are retained and recorded as skipped,
OBS triggers remain stored but cannot fire, and OBS Variables report their
provider unavailable. Re-enabling and restarting restores the same stored
tasks/triggers without rebinding or recreation.

Connection intent and current socket state are separate:

- startup auto-connect defaults off;
- once connection is requested, auto-reconnect can wait for OBS to open;
- an unexpected OBS close changes status and schedules reconnect;
- an intentional disconnect does not reconnect.

OBS event handlers cache useful live state such as input mute. Task variable
resolution may query live OBS state when a template requests `{obs.muted}` or
other canonical OBS values; do not assume every value is present in the
original trigger.

Qt WebSocket callbacks already arrive in Qt context. Automation OBS tasks use
the service's completion-aware request boundary: worker callers marshal sends
to the socket's Qt thread, while Qt-thread callers use a bounded nested event
loop so Hub remains responsive. A task continues only after OBS acknowledges
the request; rejection, timeout, disconnect, and shutdown become normal task
failures. Source visibility confirms both scene-item lookup and the final state
change. The acknowledgement is the ordering boundary; tasks do not wait for a
separate OBS state-change event.

OBS publishes normalized events synchronously for ordinary bus consumers, but
the module queues Automation trigger evaluation onto the OBS service's Qt
context. This lets the originating WebSocket message callback return before a
matched routine can issue another OBS request. The boundary applies to every
OBS Automation event and preserves event order without adding task delays or
changing the global synchronous event bus.

Dedicated input-setting tasks use `SetInputSettings` with overlay semantics so
they change only their owned setting. This includes text, image-file, media-file,
Color Source color, and Browser Source URL updates; templated values resolve
canonical Variables before the request is sent.

Dedicated screenshot, scene-item transform, and recording-chapter tasks remain
thin clients of the OBS request boundary. Transform requests resolve the current
scene-item ID and send only explicitly configured fields, leaving OBS to preserve
the rest. A successful screenshot publishes `automation.screenshot_path` only
for the current root routine execution.

## Streamhouse AI subsystem

### Local HTTP contract

`shared/streamhouse_shared/protocol.py` owns serialization and
`PROTOCOL_VERSION`.
`StreamhouseAIClient` is synchronous by design and must be used only in worker
threads. Every request includes `X-Streamhouse-Protocol`.

`PROTOCOL_VERSION` is `3`. Clients and the server use only
`X-Streamhouse-Protocol`; missing or unsupported versions receive a clear HTTP
409 mismatch response. The `/v1/...` routes remain product-neutral.

Current routes:

| Route | Purpose |
| --- | --- |
| `POST /v1/ping` | lightweight Hub-contact and protocol check |
| `POST /v1/status` | Ollama availability, installed models, selected model |
| `POST /v1/decisions` | batched reply/ignore/conversation decisions |
| `POST /v1/memories` | constrained memory proposals |
| `POST /v1/settings` | get/set Streamhouse-AI-owned settings |
| `POST /v1/training` | capture, label, delete, load, or clear samples |
| `POST /v1/test-report` | record/query/clear AI test outcomes |

The server binds to loopback and has no authentication. Never bind it to
`0.0.0.0` or expose it through port forwarding without adding authentication,
authorization, origin controls, request limits, and threat review.

If a request/response shape changes incompatibly:

1. change DTO conversion in `shared/streamhouse_shared/protocol.py`;
2. update both client and server;
3. increment `PROTOCOL_VERSION`;
4. update protocol and worker tests;
5. retain a clear mismatch error.

### Reasoning flow

```mermaid
sequenceDiagram
    participant Chat as Twitch chat
    participant Hub as Streamhouse Hub
    participant Worker as Qt worker
    participant AI as Streamhouse AI HTTP server
    participant Ollama as Ollama

    Chat->>Hub: TwitchMessage
    Hub->>Hub: deterministic eligibility/consent/context
    Hub->>Worker: ResponseMessage batch + recent chat
    Worker->>AI: POST /v1/decisions
    AI->>Ollama: model request
    Ollama-->>AI: constrained decision JSON
    AI-->>Worker: ResponseDecision[]
    Worker-->>Hub: Qt signal
    Hub->>Hub: freshness, confidence, cooldown, safety policy
    Hub->>Chat: optional send through TwitchService
```

`ResponseDecisionWorker`, `MemoryExtractionWorker`, and AI refresh workers use
`QThreadPool`/`QRunnable` and signals. Hub owns final policy:
model output does not bypass consent, freshness, rate, or send gates.

Hub recent-chat and extraction buffers are bounded RAM structures. Streamhouse AI
decision/memory history is also bounded in memory for dashboard display.

### Viewer memory boundary

Viewer consent and deletion are Hub responsibilities. Streamhouse AI only
proposes structured memories. A proposal is not an approved memory.

The memory flow is:

1. Hub accepts eligible messages only for opted-in viewers when memory is
   enabled.
2. Hub sends a bounded evidence batch and approved-memory summaries.
3. Streamhouse AI returns constrained proposals tied to evidence IDs.
4. Hub validates and stores proposals as pending.
5. Streamer review approves, edits, archives, or deletes.

Confirmed viewer deletion must remove live records, activity references,
pending content, and matching records in existing backup archives.

## Soundboard and Twitch Extension

### Local preview

`SoundboardLocalServer` binds to `127.0.0.1` on an available port and serves the
same viewer assets used by the Extension. A random per-process token protects
configuration and trigger endpoints. Accepted buttons emit a Qt signal and run
their assigned routine locally.

### Hosted Extension

The viewer Extension cannot connect directly to a broadcaster's local PC.
The flow is:

```mermaid
sequenceDiagram
    participant Viewer as Twitch Extension
    participant Relay as Hosted relay
    participant Hub as Streamhouse Hub
    participant Routine as Automation routine

    Hub->>Relay: PUT public page/button config
    Viewer->>Relay: Twitch-signed button request
    Relay->>Relay: verify JWT, button, role, rate limit
    Hub->>Relay: outbound poll
    Relay-->>Hub: short-lived event
    Hub->>Routine: run assigned routine
    Hub->>Relay: acknowledge event
```

Security boundaries:

- Extension viewer assets contain only the relay URL, never secrets.
- Relay verifies Twitch JWTs with `TWITCH_EXTENSION_SECRET`.
- Hub authenticates using channel ID plus a DPAPI-protected relay key.
- Public relay config contains page/button IDs and labels, not local file paths
  or routine internals.
- Pending events expire after five minutes and are removed on acknowledgement.
- Hub only makes outbound HTTPS requests; no router port forwarding is needed.

Root `render.yaml` describes the parallel `streamhouse-soundboard-relay` target.
It is not evidence that production has been renamed. The relay requires
`STREAMHOUSE_RELAY_KEYS` and an explicit `STREAMHOUSE_RELAY_DB` SQLite file
path; this prevents a replacement service from silently creating an empty
database. Hub and generated viewer assets use `STREAMHOUSE_RELAY_BASE`, whose
default target is `https://streamhouse-soundboard-relay.onrender.com`.
Centralized `relay-compat-v1` resolution temporarily permits old environment,
route, header, and hostname forms with value-free warnings and modern-first
precedence. See `docs/deployment/relay-brand-migration.md` for backup, Render,
Twitch Extension, rollback, and removal procedures, and
`docs/deployment/relay-brand-inventory.md` for the Sally-reference
classification.

The existing Render service also retains dashboard-stored build/start commands
that import `twitch_extension.relay_server`. The root `twitch_extension/`
package is a deliberately thin compatibility entry point forwarding to
`extensions/twitch/app/relay_server.py`. Keep it dependency-free and remove it
only after the production service commands have been migrated to the paths in
root `render.yaml`.

Hub emits `/api/streamhouse/config`, `/api/streamhouse/poll`, and
`/api/streamhouse/ack` with `X-Streamhouse-Channel` and `X-Streamhouse-Key`.
Viewer assets use `/api/streamhouse/config` and
`/api/streamhouse/trigger` with Twitch Extension JWT authentication.
The hosted relay temporarily accepts the former `/api/sally/*` routes and
`X-Sally-*` headers for already deployed Hub builds. Hub always tries the
Streamhouse route and headers first. If that route returns HTTP 404, Hub treats
the host as a pre-rebrand deployment and temporarily uses `/api/sally/*` while
continuing to emit the Streamhouse headers alongside the legacy aliases. This
compatibility path is isolated in `products/hub/soundboard/relay.py` and can be
removed after hosted relay deployments have been upgraded.

## UI architecture

### Streamhouse Hub shell

Primary left navigation is Core-owned and ordered as:

- Dashboard
- Live
- Automation
- Twitch (module-contributed when enabled)
- subsequent enabled module tabs in contribution order

The expanding spacer separates those primary entries from the bottom-pinned
utility entries **Wiki** and **Settings**. A user-facing Modules page is not yet
implemented. The hidden Connections shell remains reachable from Dashboard for
the optional local Music Player integration; Twitch setup lives in its
module-owned **Twitch > Account** tab. Logs and developer tooling stay outside
the normal user-facing navigation.

The Hub Dashboard is a standalone lightweight landing page owned by
`products/hub/ui/dashboard_page.py`. It shows the authoritative Hub version and
build kind, compact Twitch/OBS connection summaries sourced from the existing
services, navigation to Connections, and the configured project/issue-tracker
links. It does not duplicate connection controls or depend on Streamhouse AI;
Alpha 0.1 has no in-app update checker.
Its Help & About area and the Logs header expose the same Create Support Bundle,
Copy Diagnostic Summary, and Report a Bug flows. An abnormal-shutdown notice on
Dashboard offers those actions without blocking startup.

The Core-owned **Live** workspace embeds a `QMainWindow` dock host. Core owns
dock registration, visibility, layout persistence/recovery, and reset. Qt
owns native nested splits and tab stacks, both saved by stable dock ID. Enabled
modules contribute only their provider-owned content widgets. Twitch contributes
Chat, Activity, Chatters, Stream Status, and an optional Stream Information
dock without creating a second Twitch runtime. `twitch.stream-information`
uses the existing contribution registry and stays hidden by default. The
Twitch module owns the form, transient drafts, Helix operations, and
EventSub reconciliation; future providers can supply their own panels.
The Live controls row stays in place while a scroll area gives the native dock
host at least its computed minimum dimensions. When the workspace is too small
for the dock tree, scrollbars expose the rest instead of overlapping dock tabs
and contents or imposing a larger minimum on the main window.
Core Quick Actions persist stable routine
references in `automation/quick_actions.json` and invoke them through the normal
`AutomationService` queue/execution path. Schema v2 keeps action order as an
ordered list of stable action IDs, adds one global tile-size preset plus optional
per-action color and built-in icon metadata, and upgrades schema-v1 actions in
place without changing their IDs, labels, routine references, or order. The
square-tile grid projects that logical order horizontally in top/bottom docks
and vertically in left/right docks; dock movement and resizing never rewrite
the saved order. Quick Actions uses Qt's native outer dock areas and matching
corner ownership; Core does not intercept native dock dragging or rebuild the
dock tree during a drop. A disabled or missing module omits its docks without
preventing the remaining layout from opening; Core preserves a saved layout
that references absent docks rather than overwriting it.

Twitch top tabs:

- Account
- Raid
- Engagement
- Channel Points
- Channel Information
- Users
- Analytics

Automation contains Routines, Queues, Variables, Counters, module-contributed
Commands, Run History, and Timers. Commands remains visible with preserved
definitions when Twitch is disabled; it reports the provider as unavailable.

These are the tabs currently implemented. The planned Hub workspace—including
Stream Info and Moderation—is documented in
[`product-family.md`](product-family.md) and must not be read as current UI.

The runtime-only **Raid** tab is owned by `products/hub/ui/raid_page.py`. It
loads the signed-in broadcaster's live followed channels through Twitch's
paginated Get Followed Streams API on a Qt worker, then locally searches and
sorts responsive cards. Thumbnail requests are asynchronous and optional. Raid
buttons reuse the same stable-ID `TwitchService.start_raid()` path as `/raid`
after confirmation. A compact session-only message composer reuses normal
broadcaster chat sending. After Twitch accepts a start request, the page uses
the authoritative `created_at` response to present the pending 90-second
countdown, emits the local **Raid Out Started** Automation event, optionally
opens the selected target in the default browser immediately, disables other
targets, and offers Helix cancellation. Matching
outgoing `channel.raid` events clear the active state immediately. Twitch
executes the raid automatically when the countdown expires; Hub exposes no
forced-completion action. The candidate list, message, and active raid state are
never persisted. Countdown expiry clears the visible countdown but retains a
short-lived, runtime-only stable target-ID correlation until Twitch's outgoing
confirmation arrives or that correlation expires. The later EventSub also
drives the distinct **Outgoing Raid Completed** trigger. An optional,
default-off machine-local preference opens the selected target login on
twitch.tv in the user's default browser as soon as Twitch accepts the Start
Raid request, without waiting for EventSub confirmation. Hub owns no companion
raid window, embedded Twitch player, or
temporary target-chat session. The action adds no hosted Streamhouse dependency,
and its QSettings preference is outside the durable Hub data schema and Backup.

Hub Alpha 0.1 does not expose the Soundboard page while Twitch Extension
approval is pending. Its store, local server, relay client, Automation
integration, and Twitch Extension code remain implemented, and the isolated
external relay compatibility contract below remains intentional. The page can
be composed again after approval without rebuilding the subsystem.

Hub Alpha 0.1 has no visible AI workspace or settings section. The lightweight
Hub-to-AI protocol infrastructure remains available internally, while
Streamhouse AI owns its own user interface and left navigation:

- Dashboard
- Memories
- Reply Review
- Training
- Test Report
- Personality
- Settings

Automation has Routines, Queues, Variables, Run History, and Timers. The selected
routine editor contains Triggers, Tasks, Settings, and History.

The built-in Wiki is a read-only local reference browser owned by
`products/hub/core/wiki_reference.py` and presented by
`products/hub/ui/wiki_page.py`. Tasks derive from `TaskRegistry` metadata and
the existing task-editor input schemas; Triggers derive from the registered
Core/Twitch/OBS trigger catalogs; Variables list only canonical
`VariableRegistry` definitions, including contextual definitions even when no
routine is running; Counter scopes and built-in Commands derive from their
current domain constants/definitions. Small Getting Started, control-flow,
service, and recipe articles provide explanatory prose that has no equivalent
runtime registry. The Wiki never mutates operational state or owns persistence.
The Variables page remains the live value inspector and Automation remains the
routine authoring workspace.

### Designer versus dynamic UI

- `ui/mainwindow.ui` is the Qt Designer source.
- `products/hub/ui/generated/ui_mainwindow.py` is generated output; do not hand-edit it.
- `products/hub/ui/main_window.py` replaces/builds substantial dynamic areas after
  `setupUi()`.
- large feature widgets live in focused modules such as
  `products/hub/ui/dashboard_page.py`, `products/hub/ui/automation_page.py`,
  `products/hub/ui/wiki_page.py`,
  `products/hub/ui/soundboard_page.py`, and
  `products/hub/ui/channel_points_page.py`.

`MainWindow` is the Hub composition root and shell coordinator. It may
instantiate components, inject dependencies, connect signals/slots, register
pages, and perform small application-shell orchestration. It should not become
the implementation owner of a new feature domain.

Visible top-level Hub workspaces and substantial workspace tabs use the small
reusable `products.hub.ui.page_header.PageHeader` for consistent title,
optional description, and page-level action alignment. Feature-specific
toolbars and selection actions remain owned by their focused page rather than
being forced into the shared heading.

Substantial features should generally follow the existing ownership shape:

```text
domain service/store
        -> controller or worker when needed
        -> focused page/panel/widget
        -> MainWindow composition and wiring only
```

This is a cohesion rule, not a requirement to create a file for every trivial
control. Reusable domain rules, API calls, persistence, timers, and substantial
feature UI should not accumulate in `main_window.py` merely because it is the
composition root.

### Responsive layout

`shared/streamhouse_shared/responsive.py` is shared by Hub and Streamhouse AI.

- automatic breakpoint: width/height ratio `1.75`;
- five-percent hysteresis prevents resize flicker;
- manual landscape and portrait overrides are persisted;
- portrait uses top navigation and rearranges splitters/panels;
- the Twitch Chat workspace keeps Chat beside a vertically stacked
  Chatters/Activity side column in both orientations, with Chat receiving the
  larger initial share;
- adjustable splitter and table-column state should remain user-controlled.

New pages must remain usable in both orientations and should use scroll areas
when controls would otherwise be crushed.

### Hub window geometry on Windows

`products/hub/core/window_state.py` retains Qt `QSettings` geometry/state
storage. Valid saved normal geometry is preserved; oversized, partially hidden
or disconnected-display geometry is clamped to an available display's work
area, choosing the largest overlap or the primary screen when fully offscreen.

`products/hub/core/window_geometry.py` owns normal-window screen-fit correction.
`MainWindow` installs its `WindowGeometryController` after restoring settings.
The controller follows `QWindow.screenChanged` and the current screen's work
area/DPI notifications, and checks again on show or return from maximized.
It uses `availableGeometry`, including taskbar reservations, and fits the whole
frame while applying client geometry atomically. It never expands the window,
rescales fonts, changes layout settings or repeatedly subtracts frame borders.
Same-screen user moves/resizes are not continuously overridden.

All correction runs on the Qt UI thread. A single queued, coalesced check lets
Qt finish updating native frame metrics; there is no monitor polling.
`MainWindow.nativeEvent` observes only `WM_ENTERSIZEMOVE` / `WM_EXITSIZEMOVE`
for geometry purposes, deferring a pending screen correction until the native
drag ends. These notifications are still passed to Qt. There are no custom
hit-test, maximize, work-area or `WM_DPICHANGED` implementations. Coordinates
and frame margins remain Qt logical units, including on mixed-DPI monitors.
Maximized, minimized and fullscreen geometry stays under Qt/Windows control;
restoring to normal schedules a fit on the destination display.

Focused regression tests are in `test_window_geometry.py`, `test_window_state.py`
and `test_main_window.py`. Packaged acceptance still requires an actual
ultrawide-to-1080p drag, repeated returns without growth/shrinkage, mixed scaling,
native maximize/restore, and close/reopen on the destination display. The
existing minimum usable layout size is unchanged; work areas smaller than that
minimum are not a substitute for a separate small-screen content-layout task.

## Threading and UI safety

Use these rules:

1. Qt widgets are UI-thread-only.
2. `Events.emit()` is synchronous on the emitting thread; use a subsystem Qt
   bridge or queued Signal/Slot boundary before a worker event touches widgets.
3. Potentially blocking HTTP/network calls, Helix or blocking OBS operations,
   filesystem batches, subprocess waits, model/inference work, long CPU work,
   and waits/sleeps must not run on the Qt UI thread.
4. Route slow work through the owning service, existing worker, or dedicated
   thread; return results through Qt signals or another explicitly Qt-safe state
   update.
5. `ThreadingHTTPServer` request handlers must not touch Qt widgets directly.
   Soundboard server/relay and AI/Twitch workers already use Qt signal
   boundaries; preserve those patterns.
6. Automation execution currently occurs mainly on the Qt thread because some
   task handlers use Qt APIs. Any handler executed there must not perform
   blocking I/O. Network-capable tasks require an existing asynchronous
   service/worker path.
7. Twitch command routines containing Helix information tasks run through the
   single-worker `CommandExecutionWorker`; completion and UI updates return by
   Qt signal. Other automation remains on the Qt thread because its task set may
   include Qt-affine providers.
8. The Core queue pump resumes `TaskOperation` completions on its Qt owner
   thread. Only a provider's prepared I/O closure crosses to a worker;
   task outputs, lifecycle events, branching, and Qt-affine handlers stay on
   the owner. Two worker operations may be in flight; work waiting for those slots
   still belongs to its original active queue item. The migrated Twitch reads
   are Get Stream Information, Resolve User, Get Follow Relationship, Get User
   Clip, and Get User Information. Provider-side inputs and broadcaster
   credentials are pinned across each task's requests; only current results
   can publish outputs. Pass 2C applies the same continuation to the legacy
   Twitch write handlers, checking the pinned identity before dispatch and
   between compound requests. No ambiguous write is retried, and commercial
   and snooze still use the Ad Manager's shared safety state. Existing immediate-result callers
   keep their contracts via an event-pumping adapter; the queue pump itself
   does not nest an event loop for this operation. The legacy command worker
   is unchanged. Durable profile publication also holds owner-side delivery
   of already-running operations until the publication and cache handoff settle,
   without granting the worker profile write access. See
   [ADR 0003](../decisions/0003-automation-task-continuations.md).
9. Avoid blocking waits. **Core → Wait** accepts literal or Variable-backed
   durations in milliseconds, seconds, or minutes and uses an interruptible
   nested Qt event loop. It pauses only the current routine while the UI and
   other eligible queues continue processing; Hub shutdown cancels active waits.
   User cancellation of a running queue item uses the same cooperative wake-up
   path. OBS response waits also register with the current routine token, remove
   their pending callback when cancelled, and return through normal cancelled
   task/routine lifecycle events.

## Persistence and secrets

Hub's approved [profile compatibility contract](hub-profile-compatibility-proposal.md)
introduces a writable startup gate. On the Pass 1 branch, Hub admits an empty
or preflighted marked profile while holding its canonical-profile lock, uses
`%LOCALAPPDATA%\Streamhouse Hub Profiles\default` for normal launches, and
binds profile-owned storage and `hub-ui.ini` for the process lifetime without
exporting its root to child processes. `%LOCALAPPDATA%\Streamhouse` is a
legacy import source. Pass 1 blocks existing unmarked input and does not
implement automatic migration or the full per-store write contract. The
descriptions below of shared path fallback and existing per-store recovery
remain relevant to callers outside that boundary and to later hardening.

Pass 2's guarded JSON boundary serves Hub settings and module enablement;
Automation routines (including nested tasks), Variables, queues, Quick Actions,
and provider trigger definitions (including Timer definitions and Twitch First
Message state); Counter definitions and per-ID values; Twitch commands,
External Commands, Channel Information, and viewer/session history; and
Soundboard, relay configuration, and OBS configuration. Pure inspection
never mutates either generation. A successful load
or genuinely new path authorizes the owner to write from the inspected
primary/backup byte pair. The writer checks both copies again immediately
before publication; failed loads, stale bytes, and failed commits invalidate
the permit. Existing validated backups stay pinned in this slice. A backup's
trigger structure is checked independently of the current routine graph; it
is never promoted or treated as current. Marked profiles validate these
owners before writable startup, any restorable archive, or explicit restore.
Routine assignments to a missing custom queue block startup instead of
being normalized as if the queue store were authoritative empty data. Missing
values for an established Counter block writes rather than initializing totals.
Paired Channel Information/command changes stage against the owners' permits
and compensate ordinary publication failures. Manual, safety, and automatic
archives validate marked sources and the staged ZIP, then compare the source
generation before publishing. A blocked attempt leaves existing archives in
place. Automatic retention still rotates only verified automatic archives.
The same publication boundary applies to Hub's four DPAPI files and bound
`hub-ui.ini`, without a `.bak` for either private format. Each DPAPI owner
validates the decrypted record before granting a ciphertext-generation permit.
Qt reads/writes staged INI copies, checks known keys and serialized layout
headers, and refuses autosave after Qt rejects a layout. Unknown preference
keys are retained. Window, Live workspace, Raid and Music Player preferences
share the bound settings owner; Streamhouse AI and unbound native settings
are unchanged. During the live UI, one worker serializes INI updates; it
drains the final preference generation after the event loop while the
profile lock is still held.

The profile manifest's `established-stores-v1` capability records normalized
store paths, not data or credential hashes. It adopts only present, validated
files from earlier marked profiles and records new members before publication.
Explicit secret and Counter deletion retire their entries. Interrupted
publication can leave a listed member absent and block startup; it never
silently creates replacement data. No inventory can recover disappearance
that predates its adoption. Crash-atomic cross-store migration, restore and
transfer are Pass 3.

Pass 3A implements `products/hub/core/profile_transactions.py`. On startup,
under the profile lock and before binding writable services, Core replays
only the immutable journal named by the manifest. Its reader capability is
required before the first write, and its completion receipt prevents leftover
journals from replaying. Recovery validates the complete staged JSON graph,
checks unchanged sources and backup generations, and skips already-applied
images. Archive creation refuses a pending transaction. The first slice
exposes a cold-profile coordinator only; the legacy import path, paired
runtime writers, Restore publication, and transfer are not migrated yet.
See the [independent Pass 3 slices](hub-profile-compatibility-proposal.md#pass-3-slices).

Pass 3B adds an internal Windows staging and activation coordinator in
`products/hub/core/profile_migration.py`. This is separate from the in-profile
transaction journal: the target does not yet exist, and a receipt in a
reserved sibling directory authorizes only a verified candidate. Hub rejects
that work directory as a writable profile. A completed receipt prevents
legacy reimport if the target later disappears. Windows startup uses the
builder only for supported legacy default input and an absent destination.
Owned, inactive recovery payloads are cleaned without deleting the completion
receipt or unknown evidence. See the [released input matrix](hub-profile-compatibility-proposal.md#pass-3b-released-input-matrix).

Pass 3C enables restart-to-apply Restore and durable portable routine import.
OBS and relay
configuration/credential pairs share the in-process publication gate with
those reservations. It prevents a reservation from splitting a live write.
The separate opt-in protected-pair reservation reuses the coordinator with a
versioned journal and required reader capability. It accepts only the exact
OBS or relay pair, validates ciphertext without a staged plaintext copy,
and uses only the prior digest for the credential's before-state. A null
replacement explicitly removes that credential on recovery. Their live UI
writers use the protected pair on a Core worker. Portable import and Restore do
not target credential files.
The opt-in JSON reservation also accepts loaded owner permissions for managed
commands, queue reassignment, and initial Counter publication. It does not
retire adjacent verified backups or make existing live writers atomic.
Provider definition and routine-link plans reuse existing owners on detached
stores. Counter retirement archives both validated value generations with the
definition before retiring active files; the archive is local to the profile,
separate from active inventory and portable transfer, and is subject to viewer
erasure. A bound worker replays its own anchored transaction under the
publication gate; failed replay blocks guarded readers until cold recovery.
Backup snapshots retain the publication gate. The Twitch command contributor
validates saved command-to-routine links and template syntax on detached
stores; it does not consult live Variable providers or editor caches under
that gate. Live command authoring retains its full Variable validation.
Editors adopt the same committed models and permits on Qt. Window close is
deferred during publication, and direct Qt loop exit cannot release profile
ownership early. Restore anchors after runtime shutdown and preference drain.
Activity and stream-session stores retain pending observations without waiting
on the publication gate from Qt. The direct-exit path drains the worker and
delivers its completed cache handoff before any final observation flush.
Automatic routine admission retains raw event context in the existing queue
during publication; Variable materialization and Core If dependency reads
resume after the worker settles and the caches are adopted.
Viewer Merge anchors group memberships and management history together. The
profile worker returns fresh permits; the GUI applies the merge to its live
records once so observations received during publication are not discarded.
Older channel snapshots can contribute presence without recreating a removed
local row. This is not a permanent alias between Twitch account IDs.

`shared.streamhouse_runtime.paths.user_data_root()` currently resolves:

1. `STREAMHOUSE_DATA_DIR` when set (tests/smoke isolation);
2. `%LOCALAPPDATA%\Streamhouse`;
3. a temporary `Streamhouse` directory if app data is unwritable.

Sally-era data roots and environment aliases were removed before the public
Alpha baseline and are not supported release inputs. Formats verified as never
publicly shipped may still be reset under `development-policy.md`; data from
Alpha 0.1 or any later public release may not. Twitch token storage remains
under the current Streamhouse root and uses the current-user DPAPI contract
described below.

Qt application metadata and QSettings use organization `Streamhouse` with
application names `Streamhouse Hub` and `Streamhouse AI`. Sally-era QSettings
stores are not copied. Current window-state keys use product/domain names.
For Hub only, an explicit `STREAMHOUSE_DATA_DIR` also selects
`hub-ui.ini` in that profile for Qt preferences (window state, dock layout,
and the Music Player auto-connect preference). These launches do not fall
back to the native settings. With no override, the existing native settings
remain in use; there is no migration or copying, and Streamhouse AI is unchanged.

JSON stores use the shared `atomic_write_json()` / `load_validated_json()`
boundary. A save is fully serialized to a uniquely named same-directory temp
file, flushed and fsynced, parsed again, and only then installed with
`os.replace`; the adjacent `.bak` is itself prepared through a flushed temp
file before replacement. On Windows, replacement is atomic when the underlying
filesystem honors `os.replace`, but antivirus locks, permissions, and disk-full
errors can still make the operation fail. Those failures are surfaced, the
previous live file remains authoritative, and uncommitted temp files are
cleaned rather than promoted.

Current-schema stores parse and validate a complete candidate before publishing
it to in-memory state. If the live file is malformed or structurally invalid,
the loader tries the independently validated `.bak`. The bad file is moved to a
timestamped `corrupt/` sibling directory, never silently rewritten; a valid
backup is restored as the live copy. If neither copy validates, startup may use
an empty in-memory feature state so Hub can open, but the evidence remains
quarantined and the error is logged. An exact unsupported schema that predates
and was never included in the public Alpha baseline uses
`UnsupportedJsonSchemaError` and follows the verified unreleased-development-
data reset policy instead. A publicly shipped older schema must enter an
isolated, safety-backed migration. Unsupported schema and current-schema
corruption are not the same condition. Stale temp files never outrank a valid
live file.
A missing live file with a validated `.bak` is recovered from that backup; an
uncommitted temp file is never treated as the committed candidate.

Twitch tokens, OBS passwords, and the Hub relay key are stored separately from
normal JSON configuration and encrypted with current-user Windows DPAPI
(`CRYPTPROTECT_UI_FORBIDDEN`, without machine scope). They use the same fsynced
same-directory byte-replacement primitive without exposing plaintext. Older
machine-scoped private-development values remain DPAPI-readable and are
rewritten at current-user scope when their owning service next saves them.
Chatter/session dirty flags are cleared only after a successful save. Shutdown
attempts both stores independently; a failure keeps the diagnostics active
marker so the next launch reports that the prior session did not complete a
fully clean shutdown.

At the Alpha 0.1 baseline, stores require their exact current schema. The
documented reset paths for settings, routines, queues, custom Variables, Channel
Information, Counters, commands, triggers, soundboard/relay configuration,
activity, chatter, and stream sessions apply only to obsolete formats verified
as never publicly released. From Alpha 0.1 onward, older public schemas are
supported migration inputs: their loaders retain strict current-schema
validation and same-schema backup recovery, while isolated migration code owns
old-to-current conversion.

Hub Settings startup has a deliberate unreleased-format initialization boundary around
the strict v4 loader. A current live file loads without rewriting. An obsolete
live file first recovers a validated current `.bak` when one exists; otherwise
the obsolete, never-public preferences are discarded and authoritative v4 defaults
are atomically published to both live and recovery files. Missing live data is
created as v4. Current-schema corruption still follows quarantine and validated
same-schema recovery, and an unrecoverable or failed reset aborts startup rather
than leaving current in-memory defaults beside obsolete durable data. Window
geometry, protected credentials, and other independently owned stores are not
part of this reset.

Commands, durable Custom Variables, and Channel Information use the same strict
runtime/startup separation for their current schemas (v6, v3, and v3). Ordinary
loads accept only the current schema. Startup restores a validated current
recovery copy when available; otherwise an obsolete, never-public live/recovery pair
is discarded and a current durable store is atomically published before normal
Hub composition continues. Missing stores are also initialized durably. Current
schema corruption retains the shared quarantine and same-schema recovery rules,
and publication failure aborts startup instead of substituting memory-only
defaults. Resetting obsolete Commands rebuilds only current self-contained
built-ins, resetting Custom Variables discards durable `custom.*` values, and
resetting Channel Information discards its committed social/schedule/rules/server
content. No tolerant legacy loader or Backup exception is provided.

Ordinary store writes are atomic per file, not transactional across the entire
data root. Channel Information plus managed-command updates and selective
Backup/Restore have explicit staged rollback. Trigger/routine and other
multi-store service operations use ordered writes and compensating rollback,
but a process or power failure between separate file replacements can still
leave references for startup reconciliation to repair. This is an unavoidable
remaining file-store boundary, not a claim of database-level transactions.

Hub permits only one writable process to own a resolved Hub data root. On Windows,
`HubInstanceLock` uses an OS-backed named mutex whose identity is a SHA-256
fingerprint of the canonical data-root path; the path and user content are not
stored in the mutex name. Windows releases ownership when the process terminates,
including forced termination, and an abandoned mutex is safely reclaimable by the
next launch. Non-Windows development uses `QLockFile` with process-death stale-lock
recovery and no age-based stealing. Distinct explicitly configured data roots have
distinct ownership identities.

Ownership begins before diagnostics/session markers and writable composition. It
remains held while the window is hidden in the tray and throughout service/store
teardown, diagnostics clean shutdown, and log flushing; it is released only as the
application process exits that path. Atomic persistence protects the integrity of
each file replacement, while exclusive instance ownership prevents concurrent
valid snapshots from causing lost updates. Neither protection substitutes for the
other.

Routine exports use `streamhouse.automation.routine` schema v2 and the
`.streamhouse-routine.json` extension. Task clipboard payloads use
`streamhouse.automation.task` schema v2. Both formats recursively preserve If
branch tasks and regenerate task IDs on import/paste. No pre-rebrand import
identifiers or filename formats are accepted.

### Main files

| Relative path | Owner | Notes |
| --- | --- | --- |
| `config/settings.json` | Hub | schema v4 `AppSettings`, validated/defaulted; includes the portable automatic-backup preference and no obsolete auto-send toggle field |
| `ai/settings.json` | Streamhouse AI | schema v2 model, endpoint, personality/language |
| `automation/routines.json` | Hub | schema v5 groups, routines, ordered tasks including recursive If branches, trigger links, and queue IDs |
| `automation/core_triggers.json` | Hub | schema v3 application lifecycle, fixed/random Timer, and edge-triggered If bindings; v2 migrates atomically with stable IDs, while Timer deadlines and If Boolean baselines remain runtime-only |
| `automation/queues.json` | Hub | schema v1 Default Queue/custom definitions; pending items are volatile |
| `automation/variables.json` | Hub | schema v3 global values; session/routine values are volatile |
| `twitch/commands.json` | Hub | schema v6 configured commands and template provenance; templates stay in code |
| `twitch/channel-information.json` | Hub | schema v3 committed social links/inclusion, schedule, rules, and server information; automatic Variables with no exposure flags; only never-public development schemas reset |
| `counters/index.json` | Hub | schema v2 definitions: stable ID, labels, scopes, numeric type, reset/minimum, and display precision |
| `counters/<counter_id>.json` | Hub | schema v2 atomic values stored as exact decimal strings; shared/current-stream and Twitch-user-ID keyed values |
| `twitch/event_triggers.json` | Hub | schema v4 EventSub, stable-ID Channel Point Redemption, shared First Message raid-suppression settings, first-message, Keyword/Phrase, and Ads triggers |
| `twitch/first_message_state.json` | Hub | schema v2 current-stream First Message viewer IDs, offline-grace timestamp, and active raid-suppression expiry; runtime state is not portable user configuration |
| `twitch/soundboard.json` | Hub | schema v1 pages, buttons, routine IDs |
| `twitch/soundboard-relay.json` | Hub | v1 non-secret relay URL/channel/autoconnect |
| `obs/connection.json` | Hub | v1 non-secret OBS host/port/autoconnect |
| `obs/triggers.json` | Hub | schema v1 OBS trigger definitions |
| `memory/twitch_chatters.json` | Hub | schema v9 management-only stable-Twitch-ID profiles, observed Twitch/bot status, first/last seen, and aggregate participation counts; released v8 `manual_group` values are migration input only and no message or memory content is stored |
| `memory/user_groups.json` | Hub | schema v1 protected-system/custom group definitions, stable group IDs, and stable-Twitch-ID many-to-many memberships; the sole active group source, with Automation referencing group IDs |
| `memory/twitch_activity.json` | Hub | schema v2 bounded activity feed history with stable Twitch user references where applicable |
| `memory/stream_sessions.json` | Hub | schema v1 active/completed session analytics, including current incomplete-session recovery |
| `training/examples.json` | Streamhouse AI | v1 consent-based classifier examples |
| `diagnostics/ai_test_report.json` | Streamhouse AI | v1 AI outcomes/latency metadata |
| `diagnostics/active-session.json` | Hub diagnostics | v1 volatile process/session marker; removed only after clean shutdown and never treated as user configuration |
| OS mutex / `runtime/hub-instance.lock` | Hub startup | runtime-only data-root ownership; Windows uses the mutex and non-Windows development uses the lock-file fallback; excluded from Backup/Support data contracts |
| `logs/` | each process | `latest.log` plus rotating per-session logs; Hub retains ten session logs |
| `crashes/` | Hub diagnostics | latest five sanitized Python crash reports and completed abnormal per-session fault records, plus the active pre-created fault record |
| `support/` | Hub diagnostics | user-created sanitized Support Bundles; not automatically rotated or backed up |
| `backups/manual/` | Hub backup/restore | user-created `.streamhousebackup` archives; never rotated automatically |
| `backups/automatic/` | Hub backup/restore | changed-data daily archives; latest five retained |
| `backups/safety/` | Hub backup/restore | private pre-restore rollback artifacts; separate from Support Bundles |

Window geometry/state uses Qt `QSettings`, not the JSON stores.

### Alpha 0.1 data-contract baseline

Alpha 0.1 is the first external compatibility baseline.
User data takes precedence over implementation convenience: every schema/store
shipped in Alpha 0.1 or a later public release is a supported upgrade input.
Failed migration must preserve the original data and must not publish mixed
state; a recoverable safety backup precedes destructive transformation.
Backward compatibility protects user data by upgrading an old persisted component
into the current architecture; it does not preserve the old runtime architecture.
Each feature service loads one exact current schema. Future old-schema and old-backup
support belongs at an isolated import/migration boundary that validates the source,
creates a safety backup, transforms stable identities and references, validates the
current result, and saves only the current schema. Feature services must not gain
dual reads, dual writes, historical branches, or obsolete Variable aliases.

Durable references use authoritative identities rather than labels or positions:

| Relationship | Durable identity and missing-target behavior |
| --- | --- |
| Routine, group, and nested task structure | Stable routine/group/task IDs; task and group order are explicit arrays. Group placement is organization only. |
| Routine → Trigger | Stable trigger IDs. Core, Twitch, OBS, and command stores validate the reciprocal routine link; broken links are unavailable/corrupt state, never rebound by label. |
| Routine → Queue | Stable queue ID. The permanent `streamhouse.default.queue` is the intentional fallback for a missing custom queue. |
| Task → nested Routine | Stable routine ID. A missing target produces a controlled task failure; it is never resolved by routine name. |
| Command → managed Routine | Stable trigger and routine IDs. Command names and aliases are normalized for matching, while group and queue placement remain user-owned. |
| Soundboard button → Routine | Stable button/page/routine IDs. Missing routines remain unavailable and are never rebound by button label. |
| Counter values → viewer/stream | Stable Twitch user ID and authoritative Twitch stream ID. Display/login metadata is presentation only. |

Counter definitions and values use exact decimal strings and the four current scopes:
`channel_total`, `stream_total`, `viewer_total`, and `viewer_stream_total`.
Variable exposure is canonical dotted naming only: durable `custom.*`, contextual
`command.*`, `keyword.*`, and `user.*`, root-execution `automation.*`, and the four
scoped `counter.<id>.*` definitions. Runtime aliases are not registered, and
session/routine/task-output context is not persisted.

Data portability is explicit. Routines and dependencies, commands, Counter
definitions/values, durable custom Variables, Channel Information, Users management
metadata, the portable settings allowlist, and non-secret OBS connection settings
are eligible for selective Backup. Qt window/monitor state and local filesystem
placement are machine-specific. Twitch/OBS/relay credentials are secrets in
current-user DPAPI stores. Connection health, pending queues, Timer deadlines, live
chat, and routine context are runtime/derived state. OBS scene/source names are
external OBS references, not Streamhouse object identities; a missing name remains a
controlled external dependency rather than being rebound heuristically.

The versioned Backup manifest is the migration seam for portable archives: it records
the format, component schemas, dependency closure, and integrity hashes before the
restore planner produces current-schema staged writes. A future backup importer must
transform an older component before this current-schema planning/validation path.
No current feature store is permitted to load an old Backup schema directly.

The schemas, migration boundaries, and single-writer startup protection are
suitable for the public Alpha baseline. Atomic replacement protects file
integrity and the data-root instance lock prevents two Hub processes from writing
different valid snapshots concurrently. Alpha 0.1 is therefore the first
external data-contract compatibility baseline.

### Secret files

| File | Secret |
| --- | --- |
| `twitch-token.dat` | broadcaster Twitch tokens |
| `twitch-bot-token.dat` | optional bot Twitch tokens |
| `obs/password.dat` | OBS WebSocket password |
| `twitch/soundboard-relay-key.dat` | private relay key |

Secrets use current-user Windows DPAPI through `core.secret_store`/token stores.
Normal configuration contains only non-secret connection metadata. Never place
credentials in JSON, backups, diagnostics, logs, test fixtures containing real
values, Extension assets, or Git. OBS and relay password/key controls use Qt's
password echo mode; Twitch tokens have no value-display UI.

### Selective Backup and Restore

`BackupManager` owns data protection independently of `DiagnosticsService`.
Its versioned `.streamhousebackup` archive contains a manifest with the Hub
version/build, timestamp, backup classification, product-level components,
current authoritative component schemas, dependencies, and SHA-256 integrity
checks. Support Bundles never contain backups, and backups never contain logs,
crash reports, Support Bundles, diagnostic state, or Streamhouse AI data.

Backup creation stops if any established store in the marked profile is
missing, unreadable, or invalid. Manual preview reports the affected source
before asking for confirmation. If the profile changes while the archive is
being prepared, retry after the activity settles; existing files and archives
are left in place. A recovery copy is never silently substituted for a missing
live store.

The eligible components are Routines & Dependencies, Commands, Counter
Definitions, Counter Values, durable `custom.*` Variables, Channel Information,
unified User Groups, optional Users/Chatter management metadata, portable Hub
Settings, and safe OBS connection configuration. Twitch/OBS/relay credentials, window geometry, and
other machine-specific or hidden-product state are ineligible. User backup
records use the same chatter schema v9 management-field
allowlist; message text, memories/evidence, private notes, and timeline content
are never archived. Counter Values remain exact decimal strings and keyed by
stable Twitch user IDs. Restore receives the same confirmed active Twitch stream
ID used by `CounterService` callers. When it matches the backup stream ID, the
backup channel/viewer stream totals are applicable and restore. When it differs,
the existing channel slot and restored viewers' slots that are already keyed to
the active stream are retained while backup lifetime totals still replace
lifetime state. With no confirmed
active stream, restored stream slots are cleared to the Counter reset value and
no Twitch stream ID is fabricated. Counter schema v2 has only one stream slot per
channel/viewer and does not retain historical per-stream rows, so an inapplicable
backup stream value is discarded rather than reclassified as current.

Routines are structural units: nested tasks remain embedded, and backup follows
stable Run Routine, trigger, queue, Counter, and referenced `custom.*` Variable
dependencies. Commands similarly carry the managed routine/trigger dependency
closure when Routines are not otherwise selected. Twitch and OBS trigger data
is discovered through the modules' static Backup contributions even while a
module is disabled. A genuinely missing trigger no longer blocks protection of
all unrelated data: routines component schema v2 preserves the routine and its
stable reference while recording the exact unresolved trigger relationship.
Restore accepts that state only when the declared unresolved inventory exactly
matches the archive contents; undeclared or falsely declared missing links are
rejected. The warning identifies the affected routine and trigger so the user
can repair the authored relationship without Backup inventing or deleting
data. Legacy routines component schema v1 remains an accepted import format
only when its dependency closure is complete. Other missing dependency types
still stop backup creation. Tasks are not an independent backup component.

Alpha restore uses component replacement semantics, while dependency objects
required by restored routines are installed without discarding unrelated queue,
Variable, or Counter definitions. The archive is fully parsed, checksummed,
schema-checked, converted into a current-schema restore plan, and validated in a
staging directory before any live file changes. This import-plan boundary is the
future migration seam: future backup schemas must be transformed there before
current stores receive them, rather than adding legacy loaders to feature
stores. A safety backup is mandatory before commit. Commit uses per-file atomic
replacement plus original-byte rollback across the planned write/delete set;
this is transaction-like but not a filesystem-wide atomic primitive.

Manual backups are never rotated. Automatic Recommended backups are enabled by
default, created at most daily only when eligible content changed, and retain
five archives. Safety backups are separately classified and are not Support
Bundles. Backup archive I/O runs in a Qt worker; MainWindow owns only dialogs,
progress/action state, and post-restore store refresh/restart guidance. Any new
durable store must make an explicit component, privacy, dependency, schema,
restore, and viewer-deletion decision rather than being picked up by filename.

Eligibility is enforced through explicit component projections rather than
directory copying. Every generated and restored component is also walked for
credential keys, authorization headers, URL user-info, and secret query or
fragment parameters; unsafe content stops the operation instead of being
silently packaged or redacted. “Everything Eligible” therefore still excludes
Twitch broadcaster/bot token files, the OBS password, the Hub relay key, hosted
relay/server credentials, provider credentials, logs, and diagnostics.

## Security and privacy invariants

- Local Streamhouse AI and preview servers bind only to `127.0.0.1`.
- Hosted relay traffic must use HTTPS except explicit localhost development.
- OAuth, OBS, relay, and Extension secrets are never logged. The shared logger
  defensively redacts labeled credentials, authorization headers, modern/legacy
  relay key headers, URL user-info, and secret query/fragment parameters before
  records reach normal handlers. Owning auth/transport boundaries also sanitize
  user-visible failure details; Support Bundle sanitization remains an
  independent final defense over copied diagnostics.
- Hosted relay server keys/database settings remain extension-process
  environment configuration. Hub reads only the relay base override and stores
  its per-channel relay key with DPAPI. Relay base URLs cannot embed user-info,
  query parameters, or fragments.
- Twitch chat content is transient: it may be used by the live view, command
  and Keyword/Phrase parsing, moderation, First Message, and the active root
  routine context, including nested routines. It is discarded after that
  runtime ownership ends and is omitted from completed Run History snapshots.
- Hub never durably stores Twitch chat/message history. Chatter schema v9 is an
  exact management-only projection; Activity persists normalized non-chat
  events only; no raw EventSub chat payload store exists. Live chat and raw
  EventSub diagnostics are bounded in-memory views that start empty after a
  restart.
- Ordinary logs never receive chat bodies. Crash reports do not dump live chat,
  EventSub payloads, or routine context. Support diagnostics defensively omit
  message/payload/context fields and include diagnostic-severity log excerpts
  only. Backup presets—including Everything Eligible—exclude logs, crashes,
  Support Bundles, Run History, and any message-bearing chatter fields.
- The optional AI integration is master-disabled. Any Hub-side message or AI
  working buffers are volatile; durable memory, training examples, and test
  reports are owned by the separate Streamhouse AI product and are never Hub
  chatter-store or Support/Backup content.
- Training capture is separately opt-in and disabled by default.
- Model output cannot directly approve memories or bypass Hub send policy.
- Broadcaster and bot identities remain separate.
- Viewer deletion includes backup scrubbing where covered.
- Diagnostic export includes sanitized warnings and non-secret health/settings.
- Hub has no OpenAI, Ollama, or other model-provider credential owner. Its
  optional AI boundary is the neutral versioned localhost transport; provider
  credentials, if ever needed, belong solely to the separate Streamhouse AI
  product and are not Hub settings, diagnostics, or backup components.
- External payloads and imported routines are bounded and validated.
- Python-script tasks are explicitly trusted local code and run out of process.

## Build and verification

### Development

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m products.hub.hub_main
.\.venv\Scripts\python.exe -m products.ai.ai_main
```

Runtime dependency is currently pinned to PySide6. PyInstaller is a separate
build dependency.

Hub's packaged UI uses Qt Widgets and Qt WebEngine. It does not import the
Python Qt Quick or Qt QML APIs, so the Hub build excludes `PySide6.QtQuick` and
`PySide6.QtQml`. This also keeps PyInstaller from collecting unused QML content;
the Chromium-backed Twitch chat remains owned by Qt WebEngine.

For a packaged Hub development build, supply the target explicitly:

```powershell
.\tools\build\build_hub.ps1 -TargetVersion '0.4.0-alpha'
.\tools\build\build_hub.ps1 -TargetVersion '0.4.0-alpha' -Feature 'Twitch Stream Information (Pass 4)'
```

The packager adds a `hub-development-build.json` resource containing the
display label and an optional full source commit. The packager includes the
commit only when the build root is a clean Git checkout (including untracked
source checks). Hub reads the resource before Qt starts, logs the label and
source commit (or `unavailable`), and passes the same label to the existing
Dashboard version label: `Version <target> — Develop` by default, or the
supplied feature/task name. No environment variable, Git checkout, or user
settings are needed at launch. Official builds use the existing no-argument
command and omit the resource; the release ZIP and installer reject a bundle
that contains it. The Dashboard then displays `Version <HUB_VERSION>` without
a suffix. `products/hub/version.py` stays authoritative for release identity,
including diagnostics, Windows version fields, and distribution metadata.

### Tests

Preferred full suite:

```powershell
.\tools\development\run_tests.ps1 -q
```

Tests use dependency injection, temporary stores, `STREAMHOUSE_DATA_DIR`, mocked
network clients, and offscreen Qt. The runner redirects Python and pytest
temporary files into the ignored workspace-local `.test-tmp/` directory so
restricted development sandboxes do not make temporary-store tests fail with
environmental permission errors. Add focused tests beside the subsystem and run
the full suite before packaging.

### Windows bundles

```powershell
.\tools\build\build_all.ps1
.\tools\smoke\smoke_packaged.ps1
```

Outputs:

- `dist\StreamhouseHub\StreamhouseHub.exe`
- `dist\StreamhouseAI\StreamhouseAI.exe`

The Hub build assembles and prunes a complete bundle under the ignored
`build\package-staging\` root before replacing `dist\StreamhouseHub`. It checks
for a packaged Hub or bundled child process using the output before analysis,
retries short Windows sharing violations during publication, and rolls back to
the prior complete bundle if publication fails. Close a Hub launched from
`dist\StreamhouseHub` before rebuilding; the build reports its PID and path
instead of spending a full PyInstaller run and failing during `COLLECT`. A lock
with no process running from the package is reported as a likely Explorer,
antivirus, indexing, or other external Windows handle rather than being hidden.

The build includes Qt's offscreen platform DLL so packaged smoke tests can run
without displaying windows. `STREAMHOUSE_SMOKE_TEST=1` schedules a clean automatic
exit.

Core Automation launches system-installed applications through the external
process boundary in `products/hub/core/external_process.py`. Frozen launches
remove only bundle-anchored PyInstaller/PySide search paths from the child
environment and temporarily restore the standard Windows DLL search directory
during process creation; Hub's own packaged environment is left unchanged. On
Windows, external applications use the interactive desktop shell as their
process parent through `PROC_THREAD_ATTRIBUTE_PARENT_PROCESS`. This keeps them
outside Hub's descendant tree so process-tree consumers such as OBS Application
Audio Capture do not treat unrelated launched applications as part of Hub.

Release archives and checksums:

```powershell
.\tools\release\package_all.ps1
```

The script produces `StreamhouseHub-<version>-windows-x64.zip` and
`StreamhouseAI-<version>-windows-x64.zip`, each with a matching `.sha256` file.
Do not merge them: Hub-only users should not download the model/AI application.
Hub's authoritative public, Windows numeric, and installer artifact versions
live in `products/hub/version.py`; Hub runtime, diagnostics, backups, and Hub
release tooling consume that product-owned metadata. The monorepo package and
Streamhouse AI retain separate version ownership.

Approved Streamhouse artwork lives under `shared/assets/streamhouse-icons/`.
Hub uses the `H` product icon and Streamhouse AI uses the `AI` product icon for
both Qt window metadata and Windows executables. The `S` artwork is the umbrella
brand icon. Transparent vector masters for the complete product family are kept
alongside those runtime assets. `shared/assets/sally-icon.*` remains available
only as Sally character artwork and is not used for application branding.

### Twitch Extension bundle

```powershell
.\extensions\twitch\tools\build_extension.ps1 -RelayUrl https://relay.example.com
```

The output contains public assets only. Never include the Twitch Extension
secret or broadcaster relay key.

## Change-routing guide

### Changing the module foundation

Start with `docs/architecture/hub-0.3-foundation.md`. Core contracts,
allowlisted bundled discovery, enablement persistence, lifecycle, and actions
live under `products/hub/modules/`; focused coverage lives in
`products/hub/tests/test_module_foundation.py`. Provider conversion must retain
public IDs, paths, schemas, and data meanings. Do not wire an optional module
directly to another module, and do not turn bundled discovery into arbitrary
code loading.

### Adding an automation task

Inspect and update:

1. handler in the correct provider module;
2. provider label/type catalog;
3. registration in `MainWindow`;
4. schema and task menu in `products/hub/ui/automation_page.py`;
5. complete visible `TaskMetadata` in the built-in task catalog, including a
   short description and detailed help plus relevant input guidance,
   requirements, notes, examples, and a concise task-card summary formatter;
6. template rendering and live-variable resolution if applicable;
7. `generated_output_definitions()` if it creates outputs;
8. import/export validation in `products/hub/automation/transfer.py` if needed;
9. focused execution, editor, registry-coverage, and integration tests.

Never add a UI menu item without a registered handler, or a handler without an
editor schema unless it is intentionally internal.

Output-producing tasks must publish typed `automation.<name>` definitions.
Keep runtime values root-routine scoped and expose an output only to later tasks
and nested routines after its producer; do not add a flat output catalog.

### Adding an automation trigger

Inspect and update:

1. service trigger catalog/dataclass/store;
2. normalized `TriggerEvent` context;
3. UI menu/editor;
4. event wiring in `MainWindow`;
5. import/export mapping;
6. live and simulated paths;
7. current-schema persistence tests, plus a migration only when intentionally
   required by `development-policy.md`.

Link the existing shared `RoutineStore`.
If the trigger can originate outside the Qt thread, route any UI response
through a queued signal boundary rather than subscribing a widget directly.

### Changing Twitch

Route by concern:

- OAuth/scopes: `products/hub/config/twitch.py`, `products/hub/twitch/auth.py`, `products/hub/twitch/token_store.py`
- EventSub catalog/socket: `products/hub/twitch/catalog.py`, `products/hub/twitch/live.py`
- parsing/models: `products/hub/twitch/parser.py`, `products/hub/twitch/models.py`
- orchestration/actions: `products/hub/twitch/service.py`
- commands: `products/hub/twitch/commands.py`, `products/hub/ui/twitch_command_dialog.py`
- activity automation: `products/hub/twitch/automation_triggers.py`
- UI consumption: `products/hub/ui/twitch_bridge.py`, `products/hub/ui/main_window.py`
- health/scopes: `products/hub/twitch/health.py`

Verify both broadcaster-only and separate-bot configurations.
Keep broadcaster authorization distinct from bot chat authorization. Twitch API
and EventSub behavior belongs to the service; UI reads service state and invokes
service/worker actions rather than owning request construction or socket state.

### Changing AI or memory

Ask which side owns the change:

- deterministic eligibility/consent/send policy: Hub/shared;
- DTO or protocol: shared + client + server, possibly version bump;
- prompt/provider/extraction: Streamhouse AI `products/ai/engine/`;
- UI-only AI controls: Streamhouse AI page; a future Hub surface, if any, must
  be introduced intentionally and may be conditional on AI availability;
- persistent AI data: Streamhouse AI store plus a lightweight Hub remote proxy
  only where an internal integration needs it.

Test Streamhouse AI absent, Streamhouse AI present, protocol mismatch, timeout, stale
result, and explicit memory disable.

### Changing persistence

For each persisted schema:

1. identify the earliest public release that shipped the component/schema;
2. treat every publicly shipped schema as supported user-data input and test its
   old-to-current upgrade path;
3. version saved-data changes and require an isolated migration, safety backup,
   rollback, and explicit compatibility review;
4. reject newer unknown versions where versioned stores require it;
5. write atomically and use a temporary path in tests;
6. decide backup, diagnostics, deletion, privacy, and secret handling; and
7. test the current schema plus every migration required from supported public
   releases under `development-policy.md`.

### Changing UI

- edit `products/hub/ui/mainwindow.ui` then regenerate
  `products/hub/ui/generated/ui_mainwindow.py` for
  Designer-owned controls;
- establish domain/service/store ownership before adding a substantial UI;
- use a focused page, panel, or widget for substantial feature UI and keep
  `MainWindow` to composition, dependency injection, and signal wiring;
- test both portrait and landscape;
- preserve adjustable splitter/table state;
- identify the emitting thread of every bus event and use queued Qt signals to
  cross worker threads;
- never perform potentially blocking work on the UI thread;
- avoid launching a visible application during unattended/headless work.

### Changing the Streamhouse AI API

Update protocol DTOs, server route, client call, worker, both UIs, protocol
tests, and packaged builds. Increment `PROTOCOL_VERSION` for incompatible
changes.

### Changing the soundboard

Inspect:

- `products/hub/soundboard/models.py` and `products/hub/soundboard/store.py`
- `products/hub/ui/soundboard_page.py`
- `products/hub/soundboard/server.py` local preview
- `products/hub/soundboard/relay.py` Hub outbound client
- `extensions/twitch/app/viewer.*`
- `extensions/twitch/app/relay_server.py`
- `extensions/twitch/tools/build_extension.ps1`

Keep public config free of local paths and routine internals.

## Known constraints and architectural debt

- `products/hub/ui/main_window.py` remains a very large composition root and coordinator.
  New reusable domain logic should move into services/stores rather than making
  it larger.
- The event bus is global and synchronous. It is simple but has no typed schema,
  replay, priority, async scheduling, or automatic Qt-thread marshalling.
- Automation tasks run in the UI process, and some intentionally use Qt APIs.
  Blocking-I/O risk must be managed handler by handler; a future background
  executor needs explicit task affinity and UI dispatch.
- Trigger providers use separate persisted stores linked by IDs. Cross-file
  updates are validated but are not transactional across multiple files.
- Streamhouse AI HTTP has no authentication because it is loopback-only.
- The hosted relay uses SQLite and in-memory rate-limit state; horizontal
  scaling would need shared storage and stronger operational controls.
- UI layout is partly Designer-generated and partly dynamic, making structural
  changes span multiple files.
- Hub's current release version is `0.3.0-alpha` and remains owned by
  `products/hub/version.py`; persisted store versions and the Streamhouse AI
  protocol version are independent of the product version.
- Twitch ban state and historical moderation records are not currently cached,
  so Hub cannot reliably suppress the unban action or show moderation history.
  Moderation API requests are service-owned, but the current coordinator call
  is synchronous and should move to a focused worker before adding bulk tools.
- The registry intentionally exposes only already-cached Twitch/Ads and OBS
  state; providers do not perform network requests while resolving Variables.
  Follow/subscription profile state, OBS recording/profile/scene-collection
  values, and mathematical expressions are deferred provider work.

## Non-goals and future extension points

Near-term architecture should preserve:

- model-agnostic Streamhouse AI provider boundary;
- service-owned trigger providers;
- registry-based task providers;
- versioned localhost protocol;
- separate lightweight Hub and optional Streamhouse AI packages;
- local-first privacy and explicit viewer consent.

Future Voice, Vision, Streamhouse Avatar integrations, timers, and plugins
should enter as services that publish normalized triggers and/or register
tasks. Future Streamhouse products should use normalized service events,
registered task providers, or documented versioned APIs. They should not add
direct special-case calls between unrelated UI pages.

Plugins remain a late-stage capability. Stable service, trigger, routine, task,
protocol, security, and migration contracts should exist before exposing them
to third-party code.
