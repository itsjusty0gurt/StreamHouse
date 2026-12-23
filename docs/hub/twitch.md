# Twitch integration architecture

Streamhouse Hub uses Twitch's current Helix and EventSub APIs rather than IRC.
Product-facing naming and
dependencies are defined in the
[Streamhouse product-family reference](../architecture/product-family.md).
For Hub 0.4 freeze status, live evidence, and deferred checks, see the
[Twitch final acceptance runbook](twitch-final-acceptance.md).

## Authentication

- `products/hub/twitch/auth.py` implements the public-client Device Code flow.
- The compiled Twitch client ID identifies this public application and is not a
  credential. Hub uses no Twitch client secret.
- Access and refresh tokens are encrypted for the current Windows account with
  DPAPI by `products/hub/twitch/token_store.py`; broadcaster and bot token files
  are separate from portable JSON configuration and Backup/Restore eligibility.
- The broadcaster and optional bot identities use separate encrypted
  token files. The broadcaster token owns channel analytics and moderation;
  the bot token reads and sends chat as the bot account.
- Ads schedule/EventSub and action scopes belong to the broadcaster identity:
  `channel:read:ads`, `channel:manage:ads`, and
  `channel:edit:commercial`. Missing Ads scopes are presented as an actionable
  broadcaster reauthorization requirement, not as a bot-login problem.
- Shoutouts use Twitch's real `POST /helix/chat/shoutouts` action through one
  shared service path for the **Shoutout User** task and `/shoutout`. The
  broadcaster permission set includes `moderator:manage:shoutouts`; Twitch
  remains authoritative for cooldowns and target eligibility.
- The broadcaster grants `channel:bot`. The bot login requests
  `user:read:chat`, `user:write:chat`, and `user:bot`.
- Existing credentials survive application and EventSub disconnects, temporary
  network/API failures, and failed attempts to read protected storage. Only
  explicit sign-out deletes that account's file. Hub keeps a still-valid session
  when renewal or validation is temporarily interrupted. If a session cannot be
  used yet, **Twitch > Account** shows **Temporarily Unavailable** and the existing
  maintenance timer retries automatically. A rejected access token is renewed
  where possible; a confirmed unusable grant shows **Needs Reauthorization**
  and is not used. Successful validation or reauthorization replaces the
  stored credentials; it never acts on the other account. A rotated grant can
  be retained for later validation without being used for Twitch requests yet.
- Session logs identify broadcaster and bot renewal separately from 401 recovery
  and saved-credential restoration. `renewed credentials validated and saved`
  means Twitch supplied a replacement, validation succeeded, and Hub completed
  its protected-store write. A replacement saved while validation is deferred
  is not yet usable; a later pending-credential retry is logged separately.
  Successful periodic validation of an unchanged token stays quiet. These lines
  contain no account names, tokens, request data, or upstream error text.
- Broadcaster and optional bot setup is presented under **Twitch > Account**.
  The page uses these module-owned auth services, shows each identity and
  connection state independently, and loads profile images through the existing
  Helix client without exposing tokens or diagnostic transport details. Compact
  Connection Health rows show broadcaster Auth, API, EventSub, and Chat plus bot
  Auth, API, and Chat. They consume auth state, the existing profile request,
  and a read-only `TwitchService` transport snapshot; they do not poll or own a
  second connection lifecycle.
- When Hub adds scopes, it starts an upgrade flow once and Twitch asks the
  user to approve the additional access.
- After broadcaster reauthorization, Hub reopens the broadcaster EventSub
  connection so subscriptions are created on the newly authorized,
  identity-pinned socket.

## Live transport

- `products/hub/twitch/live.py` resolves Helix resources and owns the EventSub WebSocket.
- The WebSocket handles welcome, keepalive, reconnect, notification,
  revocation, and duplicate message IDs.
- Hub keeps separate EventSub connections for chat and broadcaster activity,
  even without a bot. The chat connection uses the optional bot when it is a
  different signed-in user; otherwise it uses the broadcaster.
- Changing or signing out the bot replaces only the chat reader. Broadcaster
  activity and Automation subscriptions stay active. Reauthorizing the same
  healthy bot retains its chat connection; if chat needs recovery, Hub opens
  a fresh chat session with the new authorization. The Account page shows
  chat recovery separately from broadcaster activity.
- If both slots have the same Twitch identity, Hub reports the conflict and
  uses the broadcaster for chat. Sign in with a different bot to use the bot
  slot. No second reader is registered for that identity.
- Paginated Helix collections are followed until Twitch omits the next cursor.
- Temporary GET failures and rate limits use bounded retry/backoff.

## Event pipeline

Every accepted notification produces a normalized `TwitchEvent` and is
published to both:

- `twitch_event`
- `twitch_event.<subscription_type>`

Chat messages also produce typed `TwitchMessage` objects. The raw developer
diagnostic stream is separate from the human-readable Activity Feed.

The bounded live Chat view mirrors Twitch's v1 chat moderation events. A
`channel.chat.message_delete` notification removes the visible entry matching
Twitch's stable message ID, `channel.chat.clear_user_messages` removes visible
messages matching the target's stable Twitch user ID, and `channel.chat.clear`
clears the live pane. This presentation cleanup does not erase Activity,
chatter/user, or other historical records. EventSub-originated UI changes cross
the queued Twitch Qt bridge before the widget is touched.

The Chat input derives local autocomplete from the API-backed slash-command
registry, including moderation, chat modes, Mod/VIP management, raids,
announcements, and shoutouts. Known-user suggestions come from Hub's local user
records, with recent chatters prioritized. Type `@` anywhere in a message to
complete a known Twitch login, or `!` to browse enabled Default, Custom, and
External Commands and aliases. External suggestions insert text only and
never register or execute a Hub routine. `/me` is an ordinary chat action.
Completion only prepares the command; explicit submission and the normal
confirmation remain required. Sent-message Up/Down history is bounded and
session-only. The live timeline follows while near the bottom, pauses when the
streamer reads older messages, and shows a counted Jump to latest control until
the streamer jumps or manually returns to the bottom.

New messages explicitly mentioning the authenticated broadcaster have a
subtle row highlight. To turn it off, clear **Highlight broadcaster mentions**
in **Settings → Chat** and save. Matching uses the broadcaster's login and
display name without changing the message text or existing formatting.

The chat input reuses the shared Variable Picker for global/provider Variables.
Type `{` to see suggestions, then use the arrow keys and Enter or Tab (or click)
to insert a placeholder. Escape closes the suggestions without changing the draft.
Authored placeholders remain in the editor and resolve through
`VariableRegistry` only when Send is pressed. Contextual or temporary Automation
Variables are excluded because chat has no trigger execution context; missing or
currently unavailable placeholders remain visible in the outbound text.
Manual messages still send as the broadcaster. Send pauses while the current
submission is pending, but you can type the next draft. A successful send
clears only the draft that was submitted; a failed or obsolete completion does
not clear what is in the editor. Hub does not automatically retry a manual
message when delivery is uncertain. Slash commands retain their existing
confirmation and action handling.

**Twitch > Raid** uses Get Followed Streams with the broadcaster's
`user:read:follows` permission. Twitch returns only followed broadcasters that
are currently live, including the stream metadata and thumbnail template used
by the runtime-only cards. Starting a raid reuses the same
`channel:manage:raids` service path as `/raid`; results are not persisted.

Custom commands are Twitch triggers evaluated by
`TwitchCommandTriggerDispatcher`. Ready matches publish a normalized
`TriggerEvent`; rejected matches publish a named outcome without exposing chat
content:

- `trigger_fired`
- `trigger_fired.twitch.command`
- `twitch_command_trigger_executed`
- `twitch_command_trigger_rejected`

The command domain uses `TwitchCommandTrigger`,
`TwitchCommandTriggerStore`, `TwitchCommandTriggerDispatcher`, and
`TwitchCommandTriggerResult`. Each trigger points to a managed routine whose
ordered tasks are ordinary registered automation providers. The built-in
`!uptime`, `!followage`, `!accountage`, `!title`, `!game`, and `!commands`
definitions use the same editable routines as custom commands rather than
dispatcher branches.

Every ready Chat Command trigger exposes `command.name` and `command.data`
through the modern Variables registry. `command.name` is the recognized name
without `!`; `command.data` is the raw text after that name with surrounding
separator whitespace trimmed. It may be empty and preserves internal spaces.
For example, `!title Tonight we're playing Vintage Story` provides
`command.name = title` and
`command.data = Tonight we're playing Vintage Story`.
Both values are contextual for that one routine execution, remain available to
every task in the routine, and are discarded afterward. Non-command triggers
do not receive stale command context. Message-bearing values such as
`command.data` are intentionally omitted from completed Run History snapshots.

Keyword / Phrase is a separate Twitch Chat trigger for matching ordinary chat.
One trigger handles both single words and multi-word phrases with Contains,
Exact Message, Starts With, and Ends With modes plus Ignore Case and Whole Word
controls. **Ignore bot messages** is enabled by default, including for saved
triggers created before the option existed. Turning it off allows known bot
messages to match only that trigger; it does not permit bots to invoke Chat
Commands. A match supplies the normal `user.*` and `chat.*` context plus:

- `keyword.message`: the full triggering message;
- `keyword.match`: the configured canonical text;
- `keyword.before`: trimmed text before the match;
- `keyword.after`: trimmed text after the match.

These values are routine-scoped and never create `command.*` context. For
`I think coffee is better than tea`, matching `coffee` yields `I think` and
`is better than tea` as the before/after values. The full message, match, and
before/after slices are not retained in completed Run History entries.

The Automation **Variables** reference keeps Command, Keyword / Phrase, Ads
Started requester, and other contextual definitions discoverable even outside
a live routine. Their current value remains explicitly unavailable until the
matching trigger context exists; the page shows their provider-owned context
requirement and Routine lifetime rather than inventing global values.

Built-in command definitions are code-owned. On a fresh Hub, the self-contained
`!uptime`, `!followage`, `!accountage`, `!title`, `!game`, and `!commands`
definitions create enabled managed routines automatically, so they work without
opening Commands first. Defaults that depend on Channel Information remain
**Not Configured** templates until their required setup is committed. A
configured default can be reset to its current definition.

Configured defaults and custom Chat Commands share the Automation **Commands**
group. The group is created with the first configured command and removed when
the last command routine is deleted, unless it contains another explicitly
grouped routine. Editing command settings updates the existing trigger and
routine rather than replacing their stable identities.

Reusable Twitch lookup tasks live in `products/hub/twitch/tasks.py`:

- Resolve User produces the target ID, login, display name, account creation
  time, and a controlled lookup status.
- Get Stream Information produces live/offline/error status, start time, title,
  category, stream ID, and viewer count.
- Get Follow Relationship distinguishes following, not following, missing
  permission, broadcaster-self, missing-user, and API-failure outcomes.
- Build Command List returns enabled commands visible to the invoking viewer and
  stays within the configured Twitch message budget.

Information Hub already owns does not need an Automation Get task. Cached
Twitch title/category state resolves through `stream.title` and
`stream.category`. Values configured in **Twitch > Channel Information**
always have read-only Text definitions through `ChannelInformationVariableProvider`:

- `channel.schedule` and `channel.rules`;
- `socials.discord`, `socials.youtube`, `socials.tiktok`, `socials.instagram`,
  `socials.bluesky`, `socials.twitter`, `socials.facebook`, and
  `socials.website`;
- `serverinfo.details` for the current combined server description/address.

Unconfigured values resolve to empty text; they remain discoverable in the
Variables page and Picker. There are no exposure flags or aliases.

Each social row has a draft link, **Include in !socials**, and **Update**.
Update is enabled only when the draft text or inclusion differs from the saved
row. Typing and toggling Include do not change Variables or command responses.
Update validates with the existing link rules (outer trimming, optional HTTPS
prefix, no internal whitespace), commits the whole row, and synchronizes its
managed commands. Empty links are valid unconfigured values, even if Include
remains checked. Other rows' drafts are preserved. Schedule, Rules, and Server
Information retain their separate **Save Other Information** action; their
Variables also resolve committed, not draft, text.

The existing per-social templates are `!discord` and `!youtube`. A committed
non-empty link configures/enables that default automatically, independently of
Include. `!socials` is configured/enabled when at least one committed non-empty
link is included. `build_social_links_message` composes only those saved links,
deduplicates them in service order, and observes the Twitch message budget.
Edits retain trigger/routine identity, tasks, and the single **Commands** group.
Clearing setup disables an existing managed default without deleting its
routine; restoring setup re-enables it. An unconfigured default remains a
template. Custom commands and aliases are never overwritten, and routines that
read a social Variable are never deleted by social setup.

The command store prepares changes using the normal default-template factories.
In the Pass 3C working checkout, a protected profile publishes managed
routine/command files and Channel Information through the Core journal on a
worker. The page keeps unrelated drafts and adopts the saved row only when
publication succeeds. On failure it shows a row error; interrupted anchored
writes recover at startup. The integrated release has not adopted this path
yet, and Windows power-loss qualification is outside Pass 3C. Channel
Information schema v3, without exposure fields, is part of the public Alpha
baseline. Older schemas that never shipped
publicly are rejected/reset; any future publicly shipped older schema requires
an isolated migration. Twitch authentication is unrelated and unchanged.

Default Channel Information commands use these canonical Variables directly;
obsolete routines containing removed Get tasks that never shipped publicly are
rejected/reset rather than supported by a compatibility path.

`core.format_duration` and `core.select_text` provide reusable formatting and
conditional response selection. Every output is routine-scoped and described
by typed temporary-output definitions so later task editors show friendly,
insertable values. Network-backed command routines run on a single Qt worker;
the completion signal performs command statistics and UI updates on the main
thread.

## UI responsibilities

- **Twitch** is the module-contributed channel workspace. Its management tabs
  are Account, Raid, Engagement, Channel Points, Channel Information, Users, and Analytics,
  in that order. Account is the default onboarding surface for the broadcaster
  and optional bot identities. Session data is currently presented within
  Analytics. Live Chat includes the overview, grouped
  chatters, Activity Feed, and eligible ad controls. In narrow and portrait
  layouts, Chat remains the primary pane while Chatters and Activity stay
  stacked in a resizable side column; they do not move below Chat. The broadcaster
  is excluded from the grouped chatter total. Chat and the chatter list share
  right-click local grouping and permission-aware Twitch moderation actions.
  Chat is a bounded structured timeline: normal rows remain compact and
  borderless, while Twitch, moderation, and Hub-system notices may use an
  accent. It follows new messages only while the viewer is already at the
  bottom. Message menus provide reply/copy/user details plus service-backed
  delete, timeout, ban, and unban controls when OAuth scopes permit them. The
  User tab shows roles and recent messages from the current in-memory session.
  One unified user-group domain stores protected system groups and custom groups
  in `memory/user_groups.json` schema v1. Memberships are many-to-many and keyed
  by stable Twitch user ID. Bots drives chat, memory, and counter bot filtering;
  Regulars is maintained from observed participation. Viewers is the display
  fallback. Where a legacy profile had explicit Viewers assignments, Users
  exposes the protected **Never auto-classify as Regular** group: edit its
  memberships to keep or clear that override. It does not override bot
  detection or Twitch roles. Renaming a custom group preserves its stable ID; Automation's
  User Is In Group condition references that ID rather than its display name.
- **Automation > Commands** hosts Twitch command authoring while the Twitch
  module owns command persistence, matching, permissions, cooldowns, context,
  and chat dispatch.
- **Automation > Counters** hosts the Core-owned Counter management page. Its
  store, service, Variables, and task providers remain under
  `products/hub/counters/`.
- Twitch authentication is not duplicated on the hidden Core Connections
  shell; users connect, reauthorize, inspect, or disconnect Twitch identities
  through **Twitch > Account**.
- **Logs > Twitch Events** contains an in-memory, restart-cleared view of
  searchable raw EventSub diagnostics and sanitized payload details. Raw
  payloads are not written to application logs or a durable EventSub store.
- **Developer Tools** contains message and event simulators.
- The channel splitter, activity filter, window geometry, and dock state are
  restored with `products/hub/core/window_state.py`.

## Simulation

The local HTTP listener validates Twitch-style signatures and routes simulated
events through the same parser, normalized bus, Activity Feed, and diagnostics
used by live traffic.

Moderation triggers can be tested without moderating a real viewer. Open
**Developer Tools > Event Simulator**, choose `channel.ban`, `channel.unban`,
`channel.moderator.add`, `channel.moderator.remove`,
`channel.unban_request.create`, or `channel.unban_request.resolve` with version
`1`, then send the editable payload. The `channel.ban` preset is a permanent
ban; set `is_permanent` to `false` and supply valid `banned_at` and `ends_at`
timestamps to test **User Timed Out**. Hub's WebSocket EventSub transport uses
this signed local simulator rather than Twitch CLI's webhook callback command.

## Health and persistence

Connection health is modeled separately from page widgets. It tracks auth,
EventSub, missing scopes, Streamhouse AI refresh success, and endpoint-specific
failures. Local JSON histories use atomic replacement plus one last-known-good
backup. Command triggers persist in the exact current v6 schema at
`twitch/commands.json`; their managed routines and the Commands group persist at
`automation/routines.json`. The six self-contained defaults are materialized on
load when absent; unconfigured setup-dependent templates are not persisted in
either file. The never-public v5 seeded-default format is rejected, not
migrated. Publicly shipped command schemas require forward migration. Both
stores are included in current Streamhouse Hub backups.
External Commands use a separate versioned `twitch/external-commands.json`
file. They carry a stable listing ID, command name, description, and enabled
state; they are not triggers or routines. The Commands page and `!commands`
can list them without changing chat dispatch. The separate file is not part
of the existing executable-command Backup/transfer contracts.
Chatter records require the current management-only schema v9. It persists
stable identity, observed bot metadata, known Twitch status,
first/last seen, and aggregate participation counts. It rejects message text,
message samples, memories/evidence, private notes, and timeline content; schema
v8 is a released migration input: Hub preserves the original, projects explicit
Bots, Regulars and Viewers assignments into the unified group store, preserves unrelated
chatter fields, and then writes only schema v9 without `manual_group`. There is
no runtime fallback to the old field. Schema v7 was discarded before Alpha
rather than migrated. Activity history requires schema v2 and uses
stable Twitch user IDs for viewer deletion; stream-session history requires
schema v1 while preserving a current incomplete session across a restart.
Older schemas verified as never publicly released are rejected/reset. Publicly
shipped versions require migration. These history files
retain same-schema last-known-good backup recovery.

The channel snapshot refresh reads Twitch's ad schedule with `channel:read:ads`.
`AdsService` owns the single cached `AdsState`, including the next/last break,
duration, preroll-free time, snoozes, manual-commercial retry time, and active
break timing. The compact Ad Manager remains on the Chat tab and shows the next
or active countdown, next duration, snooze count/refresh, a remembered
30–180-second commercial duration (180 seconds by default), Run Ads, and
Snooze. It intentionally has no preroll-free progress bar or separate Ads
settings workspace; a compact `Preroll-free` time readout uses the same cached
state. Unknown/offline values display a dash rather than an invented countdown.
Live Helix Ads responses use Unix-second timestamps (zero means unavailable),
while EventSub and Twitch's documented examples use RFC3339. `AdsService`
normalizes these external wire formats to UTC before calculating countdowns,
warnings and snooze refresh times. Only the successful commercial response sets
the local manual-ad cooldown; a schedule snapshot does not estimate it. Snooze
requires a known upcoming automatic ad and a remaining snooze. API operations
use the existing Qt worker pattern. Ad writes are serialized for Live and
Automation, and never retried automatically. If either response is lost, Hub
shows the outcome as unknown, clears the stale countdown and snooze count,
and disables both writes. An explicit Twitch rejection shows its reason instead.
Only a valid schedule requested after the failure for the current broadcaster
and token can restore Snooze eligibility. That read establishes what is
available now, not whether the earlier request succeeded.

The schedule reports the last ad but not the remaining commercial cooldown.
After an unconfirmed Run Ads request or Twitch HTTP 429, Hub does not reopen
Run Ads in that stream, even if a refreshed schedule reports no ad yet.
Without a confirmed cooldown, Hub waits for a different confirmed live stream
whose valid schedule reports no prior ad. Use Twitch Creator Dashboard to
check the current state. Hub preserves a known `retry_after` and never guesses
or shortens it from schedule data. Each stable broadcaster ID has its own
in-memory write restrictions and cooldown across account switches, token
renewal, and reconnect. Hub reloads the displayed schedule rather than
restoring it from another view. A late write result affects only the account
that sent it. **Accepted 0.4 limitation:** a full Hub restart loses both an
unresolved write restriction and a known local cooldown. Hub does not replay
the request, and the restart does not prove that Twitch rejected it. A fresh
schedule can show whether another Snooze is available, but cannot identify
the earlier write or recover a manual-ad cooldown. Check Twitch Creator
Dashboard after an uncertain result; do not restart just to retry. No ad
safety state is stored on disk. The integrated changes passed mocked
regression tests and packaged offline acceptance. The maintainer later
confirmed real Snooze and Run Ads operations; exact cooldown and EventSub
timing variants remain deferred. See the [acceptance runbook](twitch-final-acceptance.md).

Hub validates ad responses before updating restrictions. A commercial
acknowledgement without a usable cooldown keeps the conservative Run Ads
restriction. A malformed schedule cannot reconcile an uncertain write or
restore the stale countdown. Hub does not retry either write automatically.

Stream online/offline EventSub notifications update stream status and Ads
controls immediately, then request a fresh snapshot. A snapshot requested
before that transition cannot overwrite it. The normal periodic snapshot path
still detects live state when Hub connects to an already-live channel.

With `channel:read:ads`, Hub subscribes to `channel.ad_break.begin` v1. The service
retains Twitch's start time, duration, automatic/manual flag, and requester
identity when supplied. Twitch has no public ad-break-end EventSub event, so
Hub calculates the estimated end as start time plus duration, clears active
state then, refreshes the schedule, and publishes Ads Ended. This is a Hub
timing estimate, not confirmation of each viewer's playback completion.

`AdsVariableProvider` exposes the authoritative state as typed `ads.*` values:
`ads.next_at`, `ads.next_in`, `ads.next_duration`, `ads.last_at`, snooze and
preroll fields, `ads.in_progress`, `ads.remaining`, active duration/start/mode,
and `ads.manual_retry_after`. `ads.requester.id` and
`ads.requester.name` are contextual to Ads Started when Twitch supplies them.

Editing a Twitch command updates its managed chat-response task in place. Any
additional tasks attached in Automation remain ordered and intact, even when
the response task has been moved away from the first position.

`!followage` uses Helix Get Channel Followers with `user_id`. Twitch requires
the broadcaster user token to include `moderator:read:followers`, and the token
identity must be the broadcaster or a moderator for that channel. Hub requests
that scope in its existing broadcaster permission set and reports missing or
rejected authorization distinctly from a genuine not-following result.

## Automation event triggers

Twitch EventSub automation triggers persist at
`twitch/event_triggers.json` in the exact current v4 schema; unversioned and
obsolete private-development formats are rejected rather than migrated. The
existing live-ready set includes follow, subscribe, subscription gift,
subscription message, cheer, incoming and outgoing raid, custom channel point
redemption, stream online/offline, and the supported moderation events.
Moderation includes User Banned, User Timed Out, User Unbanned, Moderator
Added/Removed, and Unban Request
Created/Resolved. These correspond to the activity subscriptions Hub currently
establishes with Twitch.

Hub subscribes to `channel.ban` and `channel.unban` v1 with
`channel:moderate`, moderator add/remove v1 with `moderation:read`, and unban
request create/resolve v1 with `moderator:read:unban_requests`. An existing token
missing a permission leaves only those optional subscriptions unavailable and
prompts normal broadcaster reauthorization; unrelated EventSub traffic remains
connected. One `channel.ban` notification becomes exactly one friendly trigger:
`is_permanent=true` maps to User Banned and `false` maps to User Timed Out.

Moderation routines receive the affected account through `user.*`, the acting
or affected moderator through `moderator.*` where Twitch supplies it, plus
canonical `event.*` reason, timestamp, timeout, request, resolution, and status
values appropriate to the event. Friendly User filters match Twitch login, and
Unban Request Resolved also offers Any/Approved/Denied status choices. Raw
EventSub filters remain an advanced option. EventSub message-ID deduplication
continues to ensure one notification creates one trigger evaluation.

A trigger may optionally match exact EventSub payload fields. Dot notation
addresses nested fields, for example `reward.id` or `reward.title`. Matching is
case-insensitive. Source adapters may carry raw keys internally, but
user-facing templates use the registry's canonical dotted definitions, such as
`{event.type}`, `{user.display_name}`, `{chat.message}`, `{event.input}`,
`{event.amount}`, `{event.bits}`, `{event.viewers}`, `{event.tier}`,
`{event.reward}`, `{event.reward_id}`, and `{event.reward_cost}`. Live traffic
and Developer Simulation enter the same routing path.

**Channel Point Redemption** is a dedicated trigger in the Twitch tree rather
than a free-form payload-filter workflow. Hub creates one broadcaster-level
`channel.channel_points_custom_reward_redemption.add` v1 EventSub subscription
when the broadcaster token has either `channel:read:redemptions` or
`channel:manage:redemptions`; configured routines then match locally. The
editor discovers all custom rewards asynchronously and stores the stable Twitch
reward ID plus its title for display. Matching uses only the ID, so a renamed
reward continues to work; a deleted or temporarily unavailable reward remains
visible as a missing saved selection. **Any Custom Reward** leaves the ID empty
and matches every custom reward. Multiple routines may match one redemption.

Each matching execution receives normal `user.*` values plus the routine-scoped
`channel_points.redemption_id`, `channel_points.reward_id`,
`channel_points.reward_title`, `channel_points.reward_cost`,
`channel_points.reward_prompt`, `channel_points.user_input`,
`channel_points.status`, and `channel_points.redeemed_at` definitions. Viewer
input remains an available empty string when a reward has no input. These
values flow through nested routines and disappear with the root execution.
EventSub message-ID deduplication remains owned by the shared Twitch ingress.

### Stream and lifecycle events (0.4)

The existing **Channel Point Redemption** trigger is the added event; its ID
and saved reward selections are unchanged. **Channel Point Redemption
Updated** fires for status updates only. Select Any Custom Reward or a
specific stable reward ID, and optionally select a new status such as
Fulfilled or Canceled / Refunded. Added events can already be fulfilled if
the reward skips Twitch's request queue. Do not use the redemption ID alone
to deduplicate across added and updated triggers: these are separate events.
Routine Transfer preserves the reward ID, display title, and status filter.
A reward that is absent in the destination channel stays a specific, missing
selection; it does not silently become Any Custom Reward.

| Trigger family and EventSub IDs | Version | Broadcaster sign-in permission | Context |
| --- | --- | --- | --- |
| Stream Information Updated (`channel.update`) | 2 | No additional scope | `channel_update.title`, `category_id`, `category_name`, `language`, `classification_labels` |
| Custom redemption added/updated (`channel.channel_points_custom_reward_redemption.add`, `.update`) | 1 | `channel:read:redemptions` or `channel:manage:redemptions` | Existing `channel_points.*` and `user.*`; updated also has `event.broadcaster_*` |
| Poll Began/Progressed/Ended (`channel.poll.begin`, `.progress`, `.end`) | 1 | `channel:read:polls` or `channel:manage:polls` | `poll.id`, `title`, `status`, `choices`, `choice_ids`, `started_at`, `ends_at`, `ended_at` |
| Prediction Began/Progressed/Locked/Ended (`channel.prediction.begin`, `.progress`, `.lock`, `.end`) | 1 | `channel:read:predictions` or `channel:manage:predictions` | `prediction.id`, `title`, `status`, `outcomes`, `outcome_ids`, `winning_outcome_id`, `winning_outcome`, `started_at`, `locks_at`, `locked_at`, `ended_at` |
| Hype Train Began/Progressed/Ended (`channel.hype_train.begin`, `.progress`, `.end`) | 2 | `channel:read:hype_train` | `hype_train.id`, `level`, `progress`, `goal`, `total`, `top_contributions`, `started_at`, `expires_at`, `ended_at`, `cooldown_ends_at` |
| Shield Mode Activated/Deactivated (`channel.shield_mode.begin`, `.end`) | 1 | `moderator:read:shield_mode` or `moderator:manage:shield_mode` | `shield_mode.started_at`, `shield_mode.ended_at`, `moderator.*` |
| Shoutout Created/Received (`channel.shoutout.create`, `.receive`) | 1 | `moderator:read:shoutouts` or `moderator:manage:shoutouts` | `shoutout.other_id`, `other_login`, `other_name`, `viewer_count`, `started_at`; sent events also have cooldown timestamps and `moderator.*` |

Unqualified names in the table use the first listed prefix in that row.
New events also provide `event.broadcaster_id`, `event.broadcaster_login` and
`event.broadcaster_name`. Values are available in the current routine as
Twitch supplies them; for example vote counts aren't present at Poll Begin
and a canceled Prediction may not have a winner. Lists use short text or
comma-separated IDs rather than the raw event payload.

Use **Twitch → Account** to reauthorize the broadcaster for newly requested
read permissions. Bot permissions are unchanged. Hub registers one
broadcaster-level subscription per supported event on a fresh session, using
the broadcaster token's ID as the moderator condition for Shield Mode and
Shoutouts. Missing scopes or rejected optional subscriptions do not block
unrelated chat/activity. No polling or subscription changes are triggered by
editing a routine.

Hub ignores repeated EventSub message IDs in the socket's recent-delivery
history. Reconnects do not create synthetic events or replay missed history.
Twitch may send distinct notifications for one change (such as a title and
classification change), and delivery order is not guaranteed. Hype Train
progress can arrive before begin. Channel Update can arrive while offline and
does not identify which field changed. Reward-definition events and
automatic-reward/Power-up triggers are outside this pass.

See Twitch's [EventSub Reference](https://dev.twitch.tv/docs/eventsub/reference/)
and [WebSocket delivery notes](https://dev.twitch.tv/docs/eventsub/handling-websocket-events/).

Subscription events keep the direct `channel.subscribe`,
`channel.subscription.message`, or `channel.subscription.gift` EventSub event
as the single Automation event. Hub normalizes `subscription.tier`, gifted and
anonymous state, resub cumulative/streak/duration months, plain message text,
and gift count/cumulative count when Twitch supplies them. Twitch's direct
subscribe/resub events do not identify Prime subscriptions, so Hub briefly
correlates the same viewer's `channel.chat.notification` metadata to add
`subscription.is_prime` when reliable. The bounded correlation waits up to one
second, expires transient entries, clears them on disconnect, and falls back to
the direct event without inventing a Prime value. The chat notification never
creates a second subscription Automation execution. A gift aggregate remains
one Gift Subscription execution with `subscription.gift_count`. Twitch's
separate `channel.subscribe` events for individual gifted recipients remain
available to Activity and subscriber/user state, but are excluded from
Subscribe Automation by default; users do not need an `is_gift=false` filter.

Hub creates both official `channel.raid` v1 conditions on the broadcaster
EventSub socket: `to_broadcaster_user_id` for **Incoming Raid** and
`from_broadcaster_user_id` for **Outgoing Raid Completed**. Raid routines receive
`raid.direction`, `raid.source.*`, `raid.target.*`, and `raid.viewers` Routine
Variables. `user.*` represents the initiating/source broadcaster. Twitch does
not publish a separate completed-raid EventSub type; Hub's trigger name refers
only to the authoritative outgoing `channel.raid` confirmation. Starting the
raid countdown, reaching zero locally, or cancelling never fires it.

**Raid Out Started** is a separate Hub-derived trigger. It fires once after a
user confirms a Raid-page action and Twitch accepts the Start Raid request. It
does not fire for target selection, a cancelled confirmation, or a failed
request. Its raid context contains the broadcaster identity, selected target,
and target viewer count observed by the Raid page when the attempt started.

An incoming raid also starts the shared First Message raid-suppression window,
enabled by default for three minutes and configurable with First Message. The
newest incoming raid restarts the window. Eligible chatters are still recorded
as seen during suppression, so they do not receive a delayed welcome afterward;
Chat Commands and Keyword/Phrase triggers continue normally. The current-stream
expiry survives a same-stream Hub restart and is cleared with a new stream.
Outgoing raids never activate it, and suppressed welcomes do not create fake
Run History entries. Twitch's raid event includes source, target, and viewer
count but no viewer roster, so this protection intentionally applies to all
first-time chatters during the short grace period.

The Twitch trigger tree also provides an Ads category with 5-, 3-, 2-, and
1-minute warnings, Ads Started, and Ads Ended. Warning state belongs to
`AdsService`: each threshold fires at most once for one scheduled timestamp,
and a successful snooze replaces that timestamp and recalculates warning
eligibility. There are no built-in chat messages; users compose a warning
trigger with an ordinary Chat task and any registry Variables they need.

Counter actions do not require a counter-specific trigger system. The four
registered Counter tasks—Increase, Decrease, Set, and Reset—may be placed in
any routine reached by a Twitch chat command, supported EventSub trigger,
OBS/Core trigger, or manual execution. Amount/Value fields accept literals or
modern Variables. New tasks select every scope configured on the chosen Counter
by default, while the editor permits any non-empty subset. One task applies its
operation to every selected scope. Thus `!counterset 4.5` plus Set value `{command.data}` and
`!coffee 0.5` plus Increase amount `{command.data}` are ordinary composed
automations, not hardcoded Counter commands.

## Poll and Prediction Automation (Pass 2A)

Use **Automation → Add Task → Twitch → Polls** or **Predictions**. Enter
choice/outcome titles one per line in display order. Title, list entries,
durations, point cost, IDs and the winning outcome support the Variable Picker
where applicable. Twitch owns the records. Hub stores only the routine
configuration, not a copy of Poll or Prediction data.

| Task | ID | Configuration |
| --- | --- | --- |
| Create Poll | `twitch.create_poll` | Title up to 60 characters; 2–5 choices up to 25 characters each; 15–1800 seconds. Optional extra Channel Points votes cost 1–1,000,000 points each. |
| End Poll | `twitch.end_poll` | Current active Poll or specific ID. Terminate stops voting and leaves results visible; Archive hides an eligible Poll from chat. Use an explicit ID to archive a completed or terminated Poll. |
| Get Poll Information | `twitch.get_poll_information` | Specific ID, Current active, or Latest (may be ended). |
| Create Prediction | `twitch.create_prediction` | Title up to 45 characters; 2–10 outcomes up to 25 characters each; 1–1800 second entry window. |
| Lock Prediction | `twitch.lock_prediction` | Current or specific ID. Locks an active Prediction without settling it. |
| Resolve Prediction | `twitch.resolve_prediction` | Current or specific ID; active or locked. Enter the winning outcome's ID or unambiguous title (case-insensitive). Duplicate titles require a stable outcome ID. |
| Cancel Prediction | `twitch.cancel_prediction` | Current or specific ID; active or locked. Twitch handles point returns. No winner is selected. |
| Get Prediction Information | `twitch.get_prediction_information` | Specific ID, Current active or locked, or Latest (may be ended). |

**Authorization.** Writes need broadcaster `channel:manage:polls` or
`channel:manage:predictions`. Reads accept the matching `channel:read:*` or
`channel:manage:*` scope. Older broadcaster sessions keep existing
permissions and may need reauthorization for writes. Hub never substitutes
the bot account. See Twitch's official [Polls](https://dev.twitch.tv/docs/api/reference/polls/)
and [Predictions](https://dev.twitch.tv/docs/api/reference/predictions/) API references.

Current never substitutes an ended item. A current lookup checks up to five
pages and reports an incomplete lookup rather than guessing beyond that
limit. A task can fail if Twitch changes the item after lookup. Hub does not
automatically retry a POST or PATCH. A rejected request reports an HTTP
error; if a write's outcome is unknown or Twitch acknowledges a request
but returns unusable data, check Twitch before retrying.

**Outputs.** The following suffixes are prefixed with `automation.poll_`
or `automation.prediction_`. They're available only to later tasks in the
same root execution, and the next task for that family replaces them.
On failure previous results are cleared; check the task result and lookup
status. Ordered lists are newline-separated in Twitch's returned order;
missing per-option totals are blank.

| Family | Output suffixes |
| --- | --- |
| Both | `lookup_status`, `id`, `title`, `status`, `started_at` (Prediction creation time), `ended_at`, `summary`, `winner_id`, `winner_title` |
| Poll | `choice_titles`, `choice_ids`, `vote_totals`, `channel_points_vote_totals`, `scheduled_end_at`, `tied` |
| Prediction | `outcome_titles`, `outcome_ids`, `user_totals`, `channel_points_totals`, `locked_at`, `scheduled_lock_at` |

Poll winners and ties are derived from complete, nonzero totals on a
finished Poll. An active lead, tied vote, or unavailable result is not a
winner. A Prediction winner comes from Twitch's resolved outcome, not
from vote totals. Scheduled times are estimates derived from the
reported start and window; actual lock/end timestamps appear only when
Twitch supplies them. Existing EventSub triggers continue receiving Twitch
lifecycle notifications; task responses never emit duplicates.

**Integration and acceptance:** Pass 2A is merged into `develop`, bringing
the Twitch Automation catalog to 24 executable tasks. Manual offline
acceptance passed on the isolated Windows build from
`95b3b241cd4e9eb7d56d0555e88449f0000d48e0` (product and file version
`0.3.0-alpha`). Final integration passed 224 focused tests and 39 subtests,
and 1,822 full-suite tests and 486 subtests in one uninterrupted run.
The maintainer later confirmed live Poll and Prediction flows, without
establishing every Automation variant. The historical native Qt crash remains unresolved.

## General-purpose Twitch Automation (Pass 2B)

Use **Automation → Add Task → Twitch**. The 15 additions bring Twitch to 39
executable tasks. Categories are Chat, Moderation, Stream, Users, Clips, Raids,
Channel Points, Ads, Polls, Predictions, Hype Train, and Utilities. Existing
task IDs and saved configuration are unchanged. Status: **merged into
`develop`; manual offline acceptance passed**. Clip creation was later
confirmed live; the Automation entry point and other unobserved write
variants are deferred in the [acceptance runbook](twitch-final-acceptance.md).

| Category | Task ID | Inputs and behavior | Main account scope |
| --- | --- | --- | --- |
| Chat | `twitch.send_announcement` | 1–500 characters; Primary, Blue, Green, Orange, or Purple. Twitch may send a user-token announcement across Shared Chat. Acceptance is not proof of delivery. | `moderator:manage:announcements` |
| Chat | `twitch.update_chat_settings` | Leave unchanged, Enable, or Disable each of Emote-only, Followers-only, Subscribers-only, Slow Mode and Unique Chat. For enabled modes, follow time is 0–129600 minutes and slow wait is 3–120 seconds. | `moderator:manage:chat_settings` |
| Chat | `twitch.clear_chat` | Clears the connected channel chat without a message or user target. | `moderator:manage:chat_messages` |
| Stream | `twitch.update_stream_tags` | One tag per line, in order; replaces all custom tags. Empty clears them. Up to 10 distinct tags, 25 characters each, no spaces or punctuation. Twitch can reject tags under its moderation rules. | `channel:manage:broadcast` |
| Stream | `twitch.update_stream_language` | Official language code or `other`; common codes are selectable by name. Twitch validates the supported language set. | `channel:manage:broadcast` |
| Stream | `twitch.update_content_classification` | Enable/disable one of the six editable labels. Twitch assigns Mature-Rated Games from the category and disallows manual changes. | `channel:manage:broadcast` |
| Moderation | `twitch.manage_moderator` | Add/remove a specific login or ID. Does not swap roles. | `channel:manage:moderators` |
| Moderation | `twitch.manage_vip` | Add/remove a specific login or ID. Requires eligible VIP slots and no conflicting role. | `channel:manage:vips` |
| Moderation | `twitch.set_shield_mode` | Enable or disable using Twitch’s configured Shield Mode settings. | `moderator:manage:shield_mode` |
| Channel Points | `twitch.set_reward_enabled` | Stable reward ID; enable/disable only. | `channel:manage:redemptions` |
| Channel Points | `twitch.set_reward_paused` | Stable reward ID; pause/resume only. Resume does not enable disabled rewards. | `channel:manage:redemptions` |
| Raids | `twitch.start_raid` | Resolve a channel login or ID; submit one raid and share its pending countdown with the Raid page. | `channel:manage:raids` |
| Raids | `twitch.cancel_raid` | Cancel a locally tracked pending raid. No target input. Twitch may reject cancellation after completion. | `channel:manage:raids` |
| Clips | `twitch.create_clip` | Current broadcaster or another eligible live channel, optional title and 5–60 seconds (0.1s precision). Twitch defaults to 30 seconds. This is the live-stream endpoint, not VOD clipping. | `clips:edit` |
| Hype Train | `twitch.get_hype_train_status` | Read-only; no input. Reads current Twitch state rather than waiting for EventSub. | `channel:read:hype_train` |

Automation uses the Main / Broadcaster Account. Moderator routes send the
authorized user's ID as the moderator ID. The bot is not a fallback. Only
`clips:edit` and `moderator:manage:shield_mode` were added; reauthorize the
Main account if an older token lacks a required permission. Twitch enforces
eligibility, role conflicts, ownership and rate limits. Channel Point reward
updates apply only to rewards created by this Twitch application, even when
other rewards are visible on the channel. Reward creation/deletion stays in
the management page. Applicable text fields support Variables.

Announcement, chat settings/clear, and roles reuse the slash-command paths.
Stream tasks reuse the Helix title/category update path and send only the
selected field. Reward tasks reuse the Channel Points management update
path after checking the authoritative manageable list. Raid tasks and the
Raid page share initiation, cancellation, and the pending-write guard.
Confirmed initiation uses the existing **Raid Out Started** trigger and
countdown; only an actual EventSub notification confirms raid completion.
Automation does not open the target channel in a browser. Automation raid
starts do not independently measure viewer count. Shield Mode and Hype Train
EventSub triggers stay unchanged. The new Shield Mode, live clip creation,
clip-ID lookup and Hype Train status methods use the existing Twitch client.
Raid tracking is in memory for this Hub session. For raids started outside Hub,
use Twitch directly. Check Twitch before attempting another raid if the
first request's result was unknown.

**Routine-scoped outputs.** Create Clip sets `automation.created_clip_id`,
`automation.created_clip_edit_url`, `automation.created_clip_url`, and
`automation.clip_creation_status`. Status is `initiated` after acceptance or
`available` when a short authoritative lookup confirms the clip. If not yet
available, the public URL remains blank. Edit URLs are temporary.
Hype Train sets `automation.hype_train_lookup_status`,
`automation.hype_train_active`, and, where present, the `automation.hype_train_`
fields `id`, `level`, `progress`, `goal`, `total`, `top_contributors`,
`started_at`, and `expires_at`. The current endpoint exposes no cooldown or
last-ended timestamp. `inactive` is distinct from a missing scope or failed
read. Failed operations clear old outputs from the same task family.

Writes are not retried automatically. If Twitch's outcome is unknown or
an acknowledged response cannot be verified, check Twitch before retrying
manually. See the official [Chat](https://dev.twitch.tv/docs/api/reference/chat/),
[Channels](https://dev.twitch.tv/docs/api/reference/channels/),
[Moderation](https://dev.twitch.tv/docs/api/reference/moderation/),
[Channel Points](https://dev.twitch.tv/docs/api/reference/channel-points/),
[Raids](https://dev.twitch.tv/docs/api/reference/raids/),
[Clips](https://dev.twitch.tv/docs/api/reference/clips/), and
[Hype Train](https://dev.twitch.tv/docs/api/reference/hype-train/) contracts.

**Offline acceptance:** In a fresh PowerShell window, set
`$env:STREAMHOUSE_DATA_DIR = Join-Path $env:TEMP ("Streamhouse-Pass2B-" + [guid]::NewGuid())`
and launch the isolated acceptance executable from that same window.
Stay signed out of Twitch. Hub keeps Qt preferences in `hub-ui.ini` under
that disposable folder; no native settings are read or copied. Use the same
folder to reopen the test session; close the shell afterward so normal Hub
launches do not inherit the override. Check all 15 new tasks and the existing
Twitch tasks in the grouped menu. Configure an announcement, a
single chat-mode change, tags/classification, roles, separate reward
enable/pause actions, a Variable-based raid target, and the clip/Hype Train
tasks. Save, reload and duplicate the routine. In **Test Selected**, check
that Clear Chat and other writes identify their real external effect, while
Get Hype Train Status has no write warning. Test actions are live when signed
in, not simulated. While still signed out, check the connection-required
feedback and close Hub. Do not send real Twitch writes.

Manual offline acceptance passed on the Windows build from
`add232197955d777cfae75fb320ecef0ef65b185` (product and file version
`0.3.0-alpha`). The integrated feature tip
`c823555ab4676c217df2d3ae105bb14a221a0cad` added only the deterministic
uptime test correction and documentation after that build. The final gate
passed 326 focused tests and 92 subtests and 1,927 full-suite tests and 501
subtests without interruption. Preview warnings describe the real effects of
Twitch write tasks; they do not turn Test Selected or Test Routine into a
simulation.

### Automation write execution (Stability Pass 2C)

The legacy Twitch Automation writes no longer wait on network I/O on the GUI
thread. The routine keeps its queue position and captured account while it
waits. If you cancel after a request is sent, Twitch may still apply it;
check Twitch before trying again. Hub does not retry an ambiguous write.
Automation Run Ads and Snooze use the same safety guards as the Ad Manager.
Test Selected and Test Routine still perform real actions when signed in.

## Planned Hub channel workspace

The planned **Twitch** structure is:

- Overview
- Chat
- Analytics
- Engagement (implemented and integrated)
  - Polls
  - Predictions
  - Hype Train
- Raid (implemented as the live-followed-channel finder)
- Moderation
- Soundboard
- Channel Points

Analytics contains stream-session history as well as aggregate reporting;
Stream Sessions is not a separate workspace. This is a product plan, not the
current tab list.

### Stream Information (Pass 4)

Open **Live → Panels → Twitch Stream Information**. The dock is hidden by
default. Drag its title bar onto the center of another Live dock to tab-stack
them, or to an edge to split them. Live saves and restores the arrangement;
the existing controls can also float, hide, or reset the dock. This panel
edits the settings published on Twitch.
**Twitch → Channel Information** still holds locally saved links, schedules,
rules, and server details.

The Published card shows Twitch's last verified title, category and cover,
language, tag count, and classifications separately from the five compact
editor sections. Normal connected and clean-draft states stay quiet; loading,
disconnect, errors, conflicts, and unsaved edits are still shown. The
title editor counts characters up to the 140-character limit and never
truncates an over-limit draft. Type into category search to get up to ten
thumbnail suggestions in a floating list. Click a result to draft a change
by ID. The selected draft gets its own cover and name. Typing or pressing
Enter does not select a category or apply changes.
Escape and clicks outside the list dismiss it. Missing artwork uses a
placeholder; the published cover uses Twitch's read-only
[Get Games](https://dev.twitch.tv/docs/api/reference/games/#get-games) lookup.
Use **Add** and the tag cards' **×** buttons to edit up to ten distinct tags.
Removing every card clears the custom tags when applied. Use the language
selector and editable classification checkboxes. Twitch sets Mature-Rated Games
automatically. Read-only access
needs a signed-in broadcaster; editing uses the existing
`channel:manage:broadcast` permission. No new scope is required.

**Refresh** reads Twitch without replacing unsaved edits. Live
[`channel.update` v2](https://dev.twitch.tv/docs/eventsub/reference/channel)
notifications also trigger a read. That notification does not list tags;
use Refresh to see tag-only changes made elsewhere. Drafts are kept only in
memory, separately per broadcaster. They are not saved across Hub restarts.

**Apply Changes** checks the latest Twitch values for conflicts on edited
fields, then sends only the intended fields and individual label changes
via [Modify Channel Information](https://dev.twitch.tv/docs/api/reference/channels/#modify-channel-information).
If an edited field changed elsewhere, no update is sent: compare the
published values, then discard and re-enter the edits you still want.
The API has no atomic compare-and-set; a concurrent change can still occur
between the check and the patch. Hub reads the result back and reports
verified and unverified fields separately. Check Twitch before retrying an
uncertain result; Hub does not automatically retry the write.

**Offline acceptance passed** on the packaged build from `fd99b64`, including
Chat tab switching, floating/redocking, and access to the stacked composer
at 858 × 437. To repeat the check, in a fresh PowerShell session set
`$env:STREAMHOUSE_DATA_DIR = Join-Path $env:TEMP ("Streamhouse-Pass4-" + [guid]::NewGuid())`,
then open the isolated build from the same session. Stay signed out. Open
the Live panel and check the disconnected message, compact sections, and
disabled Apply. Drag Stream Information onto another dock to tab-stack,
restart using the same disposable data directory and confirm restoration,
then try Reset to Default Layout. Resize, tab, and float Twitch Chat. Its
history should fill the height above the bottom-anchored composer. Narrow
the dock until the message field sits above the Variable Picker and Send,
then widen it to return to one row. If the whole Live layout no longer fits,
use the workspace scrollbars to reach the dock and its controls. Confirm the
saved Channel Information page still opens separately.
Signed-out testing cannot populate the published card or editor. Mocked tests cover the artwork
fallback, populated drafts, dropdown placement, Enter/Escape and outside
clicks, title limits, tag cards, stale responses, and write outcomes.
The maintainer later confirmed live Stream Information updates and conflict
handling; this does not establish every field or reconciliation variant.
Pass 4 was integrated under a one-time exception for a native test crash on
the prior baseline. That full run did not pass; later integrated gates did.
See [Development Status](../DEVELOPMENT_STATUS.md).

### Stream overview

The **Twitch Stream Status** dock in **Live** includes Stream Overview cards
for live/offline status, uptime, live viewers, followers, and subscribers.
Uptime uses Twitch's stream start time. Missing subscriber data is not a
zero count. Estimated hours watched from sampled viewer counts and a broader
stream health summary are not part of these cards; a future local estimate
must not be presented as official Twitch analytics.

### Engagement (Pass 3)

Open **Twitch → Engagement** and choose **Polls**, **Predictions**, or
**Hype Train**. Hub shows the broadcaster's current or latest Poll/Prediction
and the current Hype Train. **Polls** shows vote totals, shares, countdown,
and the final winner or tie when supported by the returned totals. Create,
End, and Archive use the existing Poll service. **Predictions** shows
participants and Channel Points per outcome, the lock countdown, and results.
Lock, Cancel, and Resolve require confirmation; to resolve, choose a winning
outcome by name before confirming. **Hype Train** is read-only; level, progress,
goal, total, contributors, and remaining time depend on Twitch's response.

The page reads Helix on open, visible reconnect, **Refresh from Twitch**, and
once when a reported deadline expires. The countdown is local; zero does not
confirm a lifecycle transition. Existing EventSub Poll/Prediction v1 and Hype
Train v2 notifications supply progress and lifecycle updates. Poll and
Prediction controls require their existing broadcaster management scopes;
read-only scopes allow the corresponding displays, and Hype Train uses
`channel:read:hype_train`. No new scope is required. Events with missing
optional fields leave those measurements unavailable instead of inventing
totals. If a write outcome is unknown, check Twitch and refresh before
retrying; Hub never automatically replays a write.

The existing **Live → Activity** feed has **Polls**, **Predictions**, and
**Hype Train** filters. It shows starts, locks, results, cancellations,
archives, endings, and observed Hype Train level advances. Ordinary
progress does not create entries. A first Hype Train progress notification
without a known prior level establishes a baseline. Helix responses update
the page but do not synthesize feed entries or Automation triggers. Existing
developer simulations can exercise the feed; they do not populate or enable
Engagement management controls.

**Integration and acceptance:** Pass 3 is merged into `develop`. Manual
offline acceptance passed on the isolated Windows build from
`fafef1662b600c722caa6d186dae6a3e22d648be` (product and file version
`0.3.0-alpha`). Final integration passed 267 focused tests and 39 subtests,
then 1,946 full-suite tests and 518 subtests in one uninterrupted run.
The maintainer later confirmed live Poll and Prediction testing. Active Hype
Train eligibility and unobserved variants remain deferred.

**Offline checklist:** in a fresh PowerShell session, set
`$env:STREAMHOUSE_DATA_DIR = Join-Path $env:TEMP ("Streamhouse-Pass3-" + [guid]::NewGuid())`,
then open the isolated executable from that same session. Stay signed out.
Open Twitch → Engagement, visit all three
sections, resize the window, and verify the unavailable state and disabled
management controls. Confirm there are no Hype Train write controls. Check
the three new Activity Feed filters, navigate away and back, then close and
reopen with the same disposable folder. Do not sign in or perform live
writes for this checklist. Mocked regressions cover populated states,
confirmed writes and errors, EventSub updates, and feed entries. The
[acceptance runbook](twitch-final-acceptance.md) separates those results from
live evidence.

### Raids

Raid controls and normalized events distinguish:

- **Raid Initiated**: Hub successfully starts the Twitch raid countdown.
- **Outgoing Raid Completed**: Twitch confirms through the outgoing
  `channel.raid` subscription that the raid occurred.
- **Incoming Raid**: another broadcaster raids the channel.

Incoming and outgoing `channel.raid` observation are implemented. Outgoing
raid controls are implemented through the shared service used by `/raid` and
**Twitch > Raid**. The Raid page keeps its prepared message and active
90-second countdown in memory only. Message sending reuses normal broadcaster
chat sending; cancellation reuses Helix Cancel Raid. Twitch executes the raid
automatically when the countdown expires, and Hub exposes no forced-completion
action. An outgoing `channel.raid` event clears matching active UI state as soon
as Twitch confirms the raid and fires **Twitch — Outgoing Raid Completed** once.
The earlier **Twitch — Raid Out Started** trigger remains distinct from that
completion event.

**Open raided channel in browser when raid starts** is an optional machine-local
preference and is off by default. When enabled, Hub opens
`https://www.twitch.tv/<target_login>` in the user's normal default browser as
soon as Twitch accepts the Start Raid request. The countdown and later outgoing
`channel.raid` confirmation continue independently. Target selection, a
cancelled confirmation, failed Start Raid requests, countdown expiry, and
incoming raids never open the browser. Hub uses the selected target login and
rejects missing or invalid logins. There is no embedded player, temporary target
chat, Streamhouse-hosted origin, Backup component, or additional OAuth scope.

### Stream Health and Moderation

Stream Health remains separate from Moderation. Stream Health may summarize
Twitch authentication, EventSub health, missing scopes, OBS or broadcaster
connection, broadcast state, Streamhouse AI availability, relay status, and
recent API failures. Moderation remains its own workspace for channel and
viewer moderation.

New manual controls and product integrations should enter through Services,
normalized trigger events, Routines, registered task providers, Queues, and
documented versioned APIs. They should not create direct special-case calls
between unrelated UI pages. Plugins remain a late-stage capability.
