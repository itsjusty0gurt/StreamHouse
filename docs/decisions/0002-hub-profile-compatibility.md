# ADR 0002: Hub profile compatibility and data integrity

Status: Accepted (2026-12-07)

## Context

An already released executable opened newer data under the same default root,
rejected supported-by-Develop trigger types despite matching schema numbers,
and quarantined both store generations. Healthy recovery data can also be
lost through unsafe reset, subsequent save, or automatic archive retention.

## Decision

Adopt the [Core profile contract](../architecture/hub-profile-compatibility-proposal.md).
One canonical profile has at most one writable Hub instance. Use a distinct
current default namespace and profile-private Qt settings; a manifest records
storage epoch and required reader capabilities independently of app version.
Current Hub must preflight before profile writes and explain blocked startups.
Unsupported, corrupt, inaccessible and cross-store-inconsistent data are
distinct and never implicitly reset, quarantined, or replaced by defaults.
Automatically migrate supported public Alpha data through validated isolated
staging with recoverable originals and a complete publication boundary.
Protect known-good backups and linked stores; no automatic deletion or partial
publication is an acceptable migration or load-recovery outcome.

## Consequences

An already shipped executable cannot honor the new manifest; isolation protects
ordinary launches, not intentional same-user redirection of legacy binaries.
An existing legacy profile must remain blocked until the staged migrator is
available. Passes are independently testable, but Pass 1 is not release-ready.
The hang investigation is separate. Twitch freeze, release promotion, and OBS
development remain suspended.
