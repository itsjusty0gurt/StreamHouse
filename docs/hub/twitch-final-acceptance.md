# Hub 0.4 Twitch final acceptance runbook

**Status: representative live acceptance recorded; freeze decision pending.**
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

No confirmed Twitch product defect in this evidence requires another fix
before the freeze. The remaining gate is the maintainer's decision on the
targeted gaps and proposed deferrals below. No freeze is declared here.
Native Qt instability and other non-Twitch stabilization items remain
separately tracked.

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

## 1. Targeted gaps worth closing without repeating acceptance

- **Broadcaster continuity during a bot change:** Ask whether the completed bot
  test also observed broadcaster EventSub stay connected and deliver an event.
  If that was not observed and live continuity is required for the freeze,
  capture it on the next planned test-account bot change, with a harmless
  event or local no-write routine. Do not disrupt a production session to
  demonstrate it. Transport isolation and retired callbacks have automated
  coverage; a normal reconnect is not the same test.
- **Routine-based Twitch delivery:** Reuse a receipt from the maintainer if
  available. Otherwise, if the freeze requires a live Automation write check,
  use one separately approved benign bot Chat routine on a test channel.
  Verify one delivery under the expected identity. Manual Chat Send and the
  observed Daily Yogurt Counter credits do not establish this write path.
- **Read-only gaps:** If needed, sample uncovered read surfaces during normal
  use: Hype Train inactive/unavailable states, channel/community lookups, or
  Raid candidates and eligibility. Only confirm active features when naturally
  available. Do not create an event or start a raid to fill a read-only gap.

## 2. Recommended 0.4 deferrals — pending maintainer approval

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
