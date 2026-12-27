# ADR 0003: Core Automation task continuations

- Date: 2026-12-08
- Status: Accepted

## Context

A deferred Channel Point reward routine still ran Twitch Get Stream
Information on the GUI thread. Injected 350 ms latency delayed GUI
callbacks by about 353 ms, with or without a context menu.

## Decision

The normal Qt queue pump can suspend the existing Core execution at a
provider-neutral `TaskOperation`. Providers capture request inputs on the
owner and supply worker-only I/O. The dispatcher runs at most two operations
at a time, then uses a queued Qt completion to resume the original execution
context on its owner. Waiting work remains associated with the active
queue item; this is not a second scheduler or durable queue.

Core retains ownership of queue reservations, output Variables, nested
frames, conditions, cancellation, and lifecycle events. The executing
routine and selected task use definition snapshots; a nested routine
resolves and snapshots its definition when entered. Editing a routine does
not change its already-entered frames. Completion tickets are consumed
once. Cancellation retires the continuation, not necessarily a running
network read; the worker still occupies its slot until it returns. The
provider discards results from a replaced broadcaster session.

## Rationale

One resumable executor preserves the existing checks and output behavior
instead of duplicating routine semantics on a second thread.

## Alternatives considered

- Move entire routines to a worker: unsafe for Qt-affine handlers.
- Pause Automation while menus are open: would suppress independent work
  without correcting GUI-thread I/O.

## Consequences

Only Twitch Get Stream Information adopts the contract in Pass 2A.
Immediate-result GUI entry points still use the same executor through an
event-pumping adapter. The separately bounded legacy Twitch command worker
keeps its existing behavior. Other tasks are not migrated by this decision.
There are no saved-data changes.

## Affected components

Core's Automation service, registry, queue pump and dispatcher; Twitch's
Get Stream Information adapter. MainWindow composes the dispatcher and
retires it on close.

## Validation status

The focused tests cover the paused read with and without real Qt context
menus, queue progression, nested outputs/conditions, edits, cancellation,
account replacement, shutdown, and duplicate completion. Delivery status
is tracked in [Development Status](../DEVELOPMENT_STATUS.md).

## Pass 2B implementation note

Resolve User, Get Follow Relationship, Get User Clip, and Get User
Information use the same operation contract. All Helix calls in a compound
lookup use the single broadcaster token captured before dispatch. The owner
checks session currency before publishing results, including error outcomes.
Test Task, Test Run, Quick Actions, and Soundboard retain their existing
immediate-result interfaces and pump Qt while waiting for read completion.
Existing asynchronous Poll, Prediction, and Hype Train reads and all Twitch
writes were left on their existing paths.

The dispatcher is constructed on the GUI thread and remains there. It queries
Qt's main-thread predicate directly rather than creating Python wrappers for
Qt-owned thread objects just to compare their identity.

On a protected profile, the queue pump does not admit work during durable
publication. A suspended read's result (or cancellation) stays with its
ticket until the publication worker and owner-side cache adoption settle.
Only then may the owner advance the continuation into store-backed tasks.
On window close, Core still defers close until publication settles; on direct
event-loop exit it drains publication first and retires continuations before
final profile saves. No worker gets profile write authority from a ticket.

## Pass 2C implementation note

Chat send and pin, commercial and snooze, title and category changes,
shoutout, moderation, and redemption updates use prepared `TaskOperation`
writes. The provider captures the intended Twitch channel, sender, and
authentication session before dispatch. A retired operation cannot start
another request in a compound write; a request already in flight cannot be
undone. Owner-side completion still waits for profile publication and cache
adoption. On normal close, existing waiters are retired before the existing
Application Closing trigger runs; the dispatcher then shuts down.

Automation and the Ad Manager still share AdsService's write and cooldown
guards. Cancelling a routine does not discard the outcome recorded by that
service. Ambiguous transport or response failures are not retried. The one
existing bot-chat recovery retry requires an explicit HTTP 401 and the same
current sender and destination. The existing worker helper for general and
Engagement tasks now uses `QThread.isMainThread()`.

## Pass 2D implementation in progress

Launch Application and Close Application use the same continuations for
direct process I/O. A launch's optional running-process check is a separate
operation from the actual launch, so cancellation or shutdown can retire
the continuation between them. Neither cancellation nor a local timeout
reverses an external action already in flight. Blocking process commands
have a timeout and are not retried. Existing process launch environment and
parent handling stay with Core's external process helper. This slice does
not move Qt process objects or protected profile stores to task workers.

The direct file tasks prepare templates on the owner and do external file
resolution and I/O in the bounded worker pool. Reads publish Variables only
after owner-side resumption; external writes are not replayed on retirement.
A resolved path inside the active profile takes the existing owner path
behind the publication barrier. This preserves existing profile-local task
behavior without granting workers profile store access. Local Open Target
and Play Audio path checks also run off-thread; Qt desktop and multimedia
calls remain on their owner.

Run Python Script no longer uses QProcess or nested process waits. A worker
owns the explicit subprocess from startup through bounded cleanup. Script
inputs are captured on the owner and only owner-side completion applies the
validated bridge output. Cancellation and timeout may stop the awaited child,
not undo its side effects; explicitly detached background scripts keep
their existing independent lifecycle. No second executor or data format was
introduced.
