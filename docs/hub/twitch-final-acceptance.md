# Hub 0.4 Twitch final acceptance runbook

**Status: ready to schedule; authenticated acceptance is outstanding.**
Passes 1–4 are integrated. Previous signed-out Windows acceptance covers
Automation editing and warnings, Engagement and Activity Feed, Stream
Information and Live dock layout, and the credential, Chat Send, and bot
transport correction builds. Automated coverage includes injected credential
failures and rotation, the asynchronous composer, socket ownership and
retired callbacks, Ads write guards, and API and EventSub state transitions.
This is not evidence of current authenticated delivery. See
[Development Status](../DEVELOPMENT_STATUS.md) and the [Twitch guide](twitch.md).

Use the isolated Windows package whose Dashboard shows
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

## 1. Authenticated reads and controlled connection checks

- **Account and credentials:** Verify broadcaster-only and broadcaster-plus-bot
  Account status, separate identities and health, and missing-scope messaging.
  Reopen using the same disposable profile and confirm saved sign-in. In a
  separately approved test session, observe token renewal and recovery from
  a temporary interruption without sign-in loss or cross-account changes.
  Confirm explicit sign-out affects only its own account. Keep forced expiry,
  temporary API errors, confirmed invalid-grant handling, and stale
  maintenance callbacks marked as automated-only unless actually observed
  under controlled conditions. Never revoke production credentials to force
  a test.
- **Bot transport and EventSub:** With broadcaster activity connected, add,
  replace, sign out, and reauthorize the optional test bot. Confirm only
  bot-dependent chat changes, broadcaster activity continues, and one
  observed event produces at most one Activity Feed entry and one matching
  routine using a local, no-write action. On a controlled test connection
  loss, verify recovery and delivery of a **new** event after reconnect.
  Missed notifications are not replayed. Record a Twitch-directed handoff
  as automated-only unless observed live. Check clean shutdown without
  carrying old-session events into the next launch.
- **Live and community:** Observe incoming chat, sender identities, chatters
  and user lookup, stream status, uptime and available metrics. Observe a
  representative stream/community/reward event where available and confirm
  its broadcaster, context, feed filter and deduplication. Do not generate
  a burst just to populate the feed.
- **Read surfaces:** In Engagement, read current/latest Poll and Prediction
  results and Hype Train status, distinguishing inactive from unavailable.
  Check Stream Information published fields, category search and artwork,
  and refresh with an unsaved draft. Read Ad Manager schedule and eligibility
  and, if naturally available, observe an Ad Break Begin notification. Warnings
  and Ads Ended are Hub timing estimates. Read Raid candidates and eligibility;
  do not start a raid in this group.

## 2. Reversible settings and low-impact writes

Run only with approval on the test channel. Record starting values and
verify restoration for reversible settings. Chat messages and Polls may
be low-impact tests but are still visible actions, not fully reversible.

- **Chat Send:** Send one benign manual message as broadcaster and, if
  configured, one separate Automation chat message as the bot. Verify actual
  delivery and identity, ordering, and no duplicate send. During a safe
  pending send, type an unsent draft and check that its text survives
  completion. Check representative slash-command routing without using
  destructive commands. Keep injected latency, rapid submit, disconnect
  and late-callback edge cases classified as automated unless observed.
- **Stream Information and shared tasks:** Apply deliberate changes to title,
  category, tags, language and, if explicitly approved, content classification.
  Read each back from Twitch and restore agreed values. Check one
  representative Automation field update, untouched fields, and EventSub
  refresh while retaining a draft. Refresh after tag changes; channel-update
  notifications do not include tags.
- **Routine and Rewards:** Try one reversible chat setting or an
  application-owned test reward toggle with restoration. Use one controlled
  test redemption to verify the correct Counter credit and exactly one routine
  dispatch. Track the original Daily Yogurt scenario separately if this does
  not exercise it. Do not replay a burst to test audio responsiveness.
- **Polls:** Create and close or archive a disposable Poll; check result
  read-back and lifecycle feed behavior. Use one representative Automation
  operation alongside the UI to verify the shared service.

## 3. Higher-impact operations — separate approval or explicit deferral

- **Ads:** A real Snooze changes the ad schedule and can consume a snooze.
  Run Ads may interrupt viewers. Approve each separately on an eligible test
  broadcast. Check Twitch's confirmed result, cooldown, and any observed
  ad-break notification. Do not provoke a live timeout or retry after one.
  Restarting Hub loses local uncertainty and cooldown history; it does not
  prove failure. Check Twitch before any later action. See the
  [accepted 0.4 limitation](twitch.md#health-and-persistence).
- **Predictions:** With consenting participants, plan the outcome and
  cancellation scenarios in advance. Verify lock, explicit winning-outcome
  selection and resolution, or cancellation on a separate Prediction.
  These actions can affect Channel Points; do not run them as a generic smoke test.
- **Raids, clips, and public or destructive writes:** Get separate approval
  for a real raid, clip creation/publication, announcements or shoutouts,
  Clear Chat, moderation and role changes, Shield Mode, and reward
  creation/deletion. Use agreed test targets and cleanup where possible.
  A Twitch-accepted start from the Raid page or Automation fires
  **Raid Out Started**; only EventSub confirms raid completion. An accepted clip request is
  not proof a clip is available. Do not use normal production chat or an
  unsuspecting viewer for destructive checks.

For each group record the build SHA, test account roles, eligibility,
expected and observed result, and **pass / fail / not observed / not
eligible / deferred**. Keep receipts and diagnostic notes free of tokens,
device codes, and private payloads. Do not convert mocked coverage or an
unavailable live capability into a pass. The maintainer decides which
remaining higher-impact checks must run before the freeze. Keep the
historical native Qt crash and other non-Twitch stabilization items
separately tracked.
