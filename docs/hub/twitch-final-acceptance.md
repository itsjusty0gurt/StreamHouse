# Hub 0.4 Twitch final acceptance runbook

**Status: Twitch 0.4 feature freeze suspended on 2026-12-07.** The live hang
and Twitch trigger data-integrity blocker are tracked in
[Development Status](../DEVELOPMENT_STATUS.md#active-development-focus).
Prior acceptance evidence remains valid for what it exercised. Do not promote
a release or start OBS development while the blocker is open.
Passes 1–4 are integrated. Previous signed-out Windows acceptance covers
Automation editing and warnings, Engagement and Activity Feed, Stream
Information and Live dock layout, and the credential, Chat Send, and bot
transport correction builds. Automated coverage includes injected credential
failures and rotation, the asynchronous composer, socket ownership and
retired callbacks, Ads write guards, and API and EventSub state transitions.
Automated and signed-out results are not live receipts. See
[Development Status](../DEVELOPMENT_STATUS.md) and the [Twitch guide](twitch.md).

## Accumulated live evidence (through 2026-12-06)

- **Credential lifecycle — passed for both roles.** On the Windows Credential
  Lifecycle Diagnostics build (`6f5f81f42796cf523ccb57b09f61658b5e112eaa`),
  the broadcaster renewed, validated, and saved at 14:45:33 and the bot at
  15:15:33 (December 6, Edmonton time). At 17:25:18, startup on the same
  streaming data profile logged restoration, validation, and a successful
  save for both roles without renewal or reauthorization. Both Auth/API rows,
  Chat, and broadcaster EventSub showed Connected. A launcher briefly opened
  the installed copy between the two diagnostics sessions; it was closed and
  is not counted as a diagnostics observation. No credentials were inspected
  or compared byte-for-byte. An earlier December 6 recovery attempt reached
  reauthorization-required; the older log does not establish the cause or
  whether a later sign-in or recovery resolved it.
- **Chat, EventSub and Counters — log-verified across the three session
  audits.** Inbound Twitch Chat and clean shutdown were observed. The audits
  verified recovery from an unexpected EventSub interruption and delivery of
  a subsequent event, plus two Daily Yogurt redemption-to-Counter credits.
  This is not evidence of replay of missed events, every feed or routine
  configuration, or continuity during every bot identity change. Do not repeat
  the recovery or Daily Yogurt checks solely for acceptance.
- **Functional acceptance — maintainer-confirmed.** Manual Chat Send; bot
  sign-out and reauthorization; Stream Information updates and conflict
  handling; Polls and Predictions; Snooze and Run Ads; and clip creation were
  reported successful. These are live functional results, not independent
  log receipts. The report does not enumerate both manual-sender variants,
  broadcaster EventSub continuity through the bot change, every field or
  UI/Automation variant, every Poll or Prediction terminal state, precise ad
  cooldown or EventSub timing, or clip publication/availability.

## Freeze evidence and disposition

- **Broadcaster EventSub continuity during a bot change — automated pass;
  exact live correlation deferred.** The December 5 activity recovery ran
  from 00:48:56 to 00:49:00 Edmonton time and was not contemporaneous with a
  bot auth change. A December 6 session logged bot auth changes and Chat
  connections, but those markers do not prove the broadcaster socket and
  subscriptions stayed continuously active through a particular bot change.
  The service regressions keep the broadcaster activity session and listener
  intact during bot sign-out and handoffs, reject retired callbacks, and
  verify one Automation event on the retained session; same-bot reauthorization
  and reconnect stay on the Chat transport. Reuse the next naturally occurring
  bot change for optional follow-up; do not force a production interruption.
- **Representative Automation write identity — automated pass; live
  routine attribution deferred.** At 10:00:53 Edmonton time on December 6,
  the log confirms an outgoing bot chat write succeeded after authentication
  recovery. That shared service message does not identify the initiating
  routine/task, and inbound Chat or a Counter update is not a Twitch write
  receipt. The task and service regressions cover dispatch, configured sender
  selection, use of the bot credential and sender for the broadcaster's
  channel, and retry isolation after a 401. A trace proving a particular
  live routine produced one write under that sender can be added later if
  naturally available or separately approved.
- **Integration — verified.** `develop` contains Passes 1–4, Ad Manager
  reliability, loopback HTTP early-close, Qt gate stabilization, credential
  retention, async Chat Send, bot transport continuity, credential lifecycle
  diagnostics, and unresolved trigger visibility. The earlier standalone
  Live Session Diagnostics audit build (`00f7c7b`) is not merged: it was used
  for evidence collection, not accepted for integration. The accepted
  credential outcomes are in `develop` via `6f5f81f`; the older branch's
  build-identity/source-commit startup logging is outside this freeze.
- **Validation:** 157 focused tests and 73 subtests passed on the pre-freeze
  `develop` baseline `9bc7aaf`. The accepted production implementation's
  uninterrupted gate was 2,018 tests and 551 subtests at `6f5f81f`; subsequent
  changes through the freeze are documentation only. No live action was
  performed for this review.

No confirmed Twitch defect blocked the December 6 freeze decision; the
December 7 incident supersedes that decision. The older evidence gaps below
remain deferred, not passed, and are distinct from the critical data-integrity
blocker. This is not a release sign-off. Historical native `0xC0000005`, audio
responsiveness, and mixed-DPI resizing remain separate stabilization items.

For any additional checks, use the isolated Windows package whose Dashboard shows
**Version 0.4.0-alpha — Twitch Final Acceptance**. Record its source SHA and
create a fresh profile from a dedicated PowerShell session before launching
the isolated executable from that session:

```powershell
$env:STREAMHOUSE_DATA_DIR = Join-Path $env:TEMP ("Streamhouse-TwitchFinal-" + [guid]::NewGuid())
```

Keep the normal installation and profile untouched. Use a designated test
broadcaster and, where needed, a different consenting test bot/viewer. Do not
copy credentials or import production routines. Confirm which account and
channel are selected before every write, and leave write-capable routines
disabled during read-only checks. **Test Selected and Test Routine call real
services when signed in; neither is a sandbox.** Sign-in and account
lifecycle tests change authorization state even when they do not modify
channel content; authorize them separately on test accounts only.

## Optional follow-up after the freeze — do not repeat completed acceptance

- **Broadcaster continuity during a bot change:** Reuse existing evidence if
  the completed bot test also observed broadcaster EventSub stay connected and
  deliver an event. Otherwise, capture it on the next planned test-account bot
  change, with a harmless
  event or local no-write routine. Do not disrupt a production session to
  demonstrate it. Transport isolation and retired callbacks have automated
  coverage; a normal reconnect is not the same test.
- **Routine-based Twitch delivery:** Reuse a receipt from the maintainer if
  available. Otherwise, any follow-up should use one separately approved
  benign bot Chat routine on a test channel.
  Verify one delivery under the expected identity. Manual Chat Send and the
  observed Daily Yogurt Counter credits do not establish this write path.
- **Read-only gaps:** If needed, sample uncovered read surfaces during normal
  use: Hype Train inactive/unavailable states, channel/community lookups, or
  Raid candidates and eligibility. Only confirm active features when naturally
  available. Do not create an event or start a raid to fill a read-only gap.

## Explicit 0.4 deferrals

- **Fault injection and rare transport transitions:** Keep forced expiry,
  invalid grants, temporary API trouble, pending callbacks, cross-account
  isolation edge cases, and Twitch-directed socket handoff classified as
  automated where covered. Do not revoke access, force an outage, or replay
  a redemption burst on a production channel. Record any naturally observed
  outcomes separately.
- **Unreported variants of passed flows:** Do not repeat manual Chat Send,
  bot sign-out/reauthorization, Stream Information changes/conflicts, Polls or
  Predictions, commercial/Snooze actions, clip creation, or Daily Yogurt.
  Defer a field-by-field or UI-versus-Automation matrix, pending-send stress
  scenarios, all terminal states, active Hype Train eligibility, and exact
  warning/end timing. A successful ad action does not verify every cooldown
  or ad-break event; a successful clip creation test does not establish
  publication, public availability, or the clip Automation variant.
  Ad warnings and Ads Ended are Hub estimates. Restarting Hub loses local ad
  uncertainty and cooldown history; it does not prove a write failed. Check
  Twitch before a later action. See the
  [accepted 0.4 limitation](twitch.md#health-and-persistence).
- **Other writes with audience impact:** Defer unobserved raid start/completion,
  moderation, Clear Chat, role changes, Shield Mode, announcements, shoutouts,
  and reward creation/deletion unless selected for a separate controlled test.
  Do not mark these passed. A Twitch-accepted raid start from the Raid page or
  Automation fires **Raid Out Started**; only EventSub confirms completion.

If a deferred operation is selected, get separate approval before performing
it and use agreed test accounts and targets. Record starting values and
restoration for reversible settings. Never retry an ambiguous ad write merely
to obtain a receipt.

For each group record the build SHA, test account roles, eligibility,
expected and observed result, and **pass / fail / not observed / not
eligible / deferred**. Keep receipts and diagnostic notes free of tokens,
device codes, and private payloads. Do not convert mocked coverage or an
unavailable live capability into a pass. The maintainer decides which
remaining higher-impact checks must run before the freeze. Keep the
historical native Qt crash and other non-Twitch stabilization items
separately tracked.
