from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass

from products.hub.twitch.engagement_view import ENGAGEMENT_EVENTS
from products.hub.twitch.models import TwitchEvent


@dataclass(frozen=True, slots=True)
class TwitchActivityEntry:
    category: str
    text: str
    color: str


ENGAGEMENT_ACTIVITY_CATEGORIES = ("Polls", "Predictions", "Hype Train")


class EngagementActivity:
    """Bounded semantic deduplication on top of the existing message-ID filter."""

    def __init__(self):
        self._items = OrderedDict()

    def format(self, notification, family, phase, event):
        identifier = event.get("id")
        if not isinstance(identifier, str) or not identifier or len(identifier) > 128:
            return None
        key = (notification.transport, notification.broadcaster_user_id, family, identifier)
        if phase == "progress" and family != "hype_train":
            return None
        level = event.get("level")
        if type(level) is not int or not 0 < level < 1000:
            level = 0
        status = event.get("status")
        status = status.upper() if isinstance(status, str) else ""
        if phase == "end" and family == "poll" and status not in {"COMPLETED", "TERMINATED", "ARCHIVED"}:
            return None
        if phase == "end" and family == "prediction" and status not in {"RESOLVED", "CANCELED"}:
            return None
        seen, highest, ended = self._items.get(key, (set(), 0, False))
        marker = (phase, status if phase == "end" else "")
        if (phase != "progress" and marker in seen) or (ended and phase != "end"):
            return None
        if family == "hype_train" and phase == "progress" and (not level or level <= highest):
            return None
        seen.add(marker)
        self._items[key] = (seen, max(level, highest), ended or phase == "end")
        self._items.move_to_end(key)
        if len(self._items) > 200:
            self._items.popitem(last=False)
        if family == "hype_train":
            if phase == "progress" and not highest:
                return None  # First observed progress establishes a baseline.
            text = {"begin": "Hype Train began", "end": "Hype Train ended",
                    "progress": "Hype Train reached"}[phase]
            if level:
                text += (" level " if phase == "progress" else " at level ") + str(level)
            return TwitchActivityEntry("Hype Train", text, "#ff9c65")
        title = event.get("title")
        suffix = f": {title[:100]}" if isinstance(title, str) and title.strip() else ""
        if phase == "begin":
            verb = "created"
        elif phase == "lock":
            verb = "locked"
        else:
            verb = {"COMPLETED": "completed", "TERMINATED": "ended", "ARCHIVED": "archived",
                    "RESOLVED": "resolved", "CANCELED": "cancelled"}[status]
        if family == "poll":
            return TwitchActivityEntry("Polls", f"Poll {verb}{suffix}", "#a991f7")
        return TwitchActivityEntry("Predictions", f"Prediction {verb}{suffix}", "#68c9f0")


def format_twitch_activity(
    twitch_event: TwitchEvent,
    engagement: EngagementActivity | None = None,
) -> TwitchActivityEntry | None:
    event = twitch_event.payload.get("event", {})
    if not isinstance(event, dict):
        return None
    event_type = twitch_event.subscription_type
    if engagement is not None and (kind := ENGAGEMENT_EVENTS.get(event_type)):
        return engagement.format(twitch_event, *kind, event)
    user = str(
        event.get("user_name")
        or event.get("from_broadcaster_user_name")
        or event.get("chatter_user_name")
        or "Someone"
    )
    if event_type == "channel.follow":
        return TwitchActivityEntry("Follows", f"{user} followed the channel", "#bf94ff")
    if event_type == "channel.subscribe":
        return TwitchActivityEntry("Subscriptions", f"{user} subscribed", "#ff75e6")
    if event_type == "channel.subscription.gift":
        total = int(event.get("total", 1))
        return TwitchActivityEntry(
            "Subscriptions", f"{user} gifted {total} subscription(s)", "#ff75e6"
        )
    if event_type == "channel.subscription.message":
        return TwitchActivityEntry("Subscriptions", f"{user} resubscribed", "#ff75e6")
    if event_type == "channel.raid":
        viewers = int(event.get("viewers", 0))
        return TwitchActivityEntry(
            "Raids", f"{user} raided with {viewers:,} viewers", "#f5c542"
        )
    if event_type == "channel.cheer":
        bits = int(event.get("bits", 0))
        return TwitchActivityEntry("Cheers", f"{user} cheered {bits:,} bits", "#5cafff")
    if event_type == "channel.channel_points_custom_reward_redemption.add":
        reward = event.get("reward", {})
        title = (
            str(reward.get("title", "a channel reward"))
            if isinstance(reward, dict)
            else "a channel reward"
        )
        return TwitchActivityEntry("Rewards", f"{user} redeemed {title}", "#00c7ac")
    return None
