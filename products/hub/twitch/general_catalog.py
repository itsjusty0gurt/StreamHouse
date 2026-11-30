"""Twitch-owned static metadata for the general-purpose Automation actions."""

CHAT_SETTINGS = (
    ("emote_mode", "Emote-only mode"), ("follower_mode", "Follower-only mode"),
    ("subscriber_mode", "Subscriber-only mode"), ("slow_mode", "Slow mode"),
    ("unique_chat_mode", "Unique chat mode"),
)
CLASSIFICATIONS = (
    ("Politics and Sensitive Social Issues", "DebatedSocialIssuesAndPolitics"),
    ("Drugs, Intoxication, or Excessive Tobacco Use", "DrugsIntoxication"),
    ("Sexual Themes", "SexualThemes"), ("Violent and Graphic Depictions", "ViolentGraphic"),
    ("Gambling", "Gambling"), ("Significant Profanity or Vulgarity", "ProfanityVulgarity"),
)
COLORS = ("primary", "blue", "green", "orange", "purple")
LANGUAGES = {
    "ar": "Arabic", "bg": "Bulgarian", "ca": "Catalan", "cs": "Czech",
    "da": "Danish", "de": "German", "el": "Greek", "en": "English",
    "es": "Spanish", "fi": "Finnish", "fr": "French", "hi": "Hindi",
    "hu": "Hungarian", "id": "Indonesian", "it": "Italian", "ja": "Japanese",
    "ko": "Korean", "ms": "Malay", "nl": "Dutch", "no": "Norwegian",
    "pl": "Polish", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian",
    "sk": "Slovak", "sv": "Swedish", "th": "Thai", "tl": "Tagalog",
    "tr": "Turkish", "uk": "Ukrainian", "vi": "Vietnamese", "zh": "Chinese",
    "other": "Other",
}

# Use Twitch's stored task IDs; the category changes only the add menu.
GENERAL_TASKS = {
    "twitch.send_announcement": ("Send Announcement", "Chat", "moderator:manage:announcements", "Submits one chat announcement using the Main account. Twitch can share it across Shared Chat."),
    "twitch.update_chat_settings": ("Change Chat Settings", "Chat", "moderator:manage:chat_settings", "Updates only explicitly selected chat settings."),
    "twitch.clear_chat": ("Clear Chat", "Chat", "moderator:manage:chat_messages", "Clears messages from the connected channel's chat."),
    "twitch.update_stream_tags": ("Update Stream Tags", "Stream", "channel:manage:broadcast", "Replaces the full custom tag list; an empty list clears the custom tags."),
    "twitch.update_stream_language": ("Update Stream Language", "Stream", "channel:manage:broadcast", "Updates only the broadcaster's stream language."),
    "twitch.update_content_classification": ("Update Content Classification", "Stream", "channel:manage:broadcast", "Enables or disables the selected classification; Twitch assigns Mature-Rated Games based on category."),
    "twitch.manage_moderator": ("Manage Moderator", "Moderation", "channel:manage:moderators", "Adds or removes a moderator without changing other roles."),
    "twitch.manage_vip": ("Manage VIP", "Moderation", "channel:manage:vips", "Adds or removes a VIP without changing other roles."),
    "twitch.set_shield_mode": ("Set Shield Mode", "Moderation", "moderator:manage:shield_mode", "Sets Twitch Shield Mode without synthesizing an EventSub notification."),
    "twitch.set_reward_enabled": ("Enable / Disable Channel Point Reward", "Channel Points", "channel:manage:redemptions", "Updates only the enabled state of a reward created by this Twitch application."),
    "twitch.set_reward_paused": ("Pause / Resume Channel Point Reward", "Channel Points", "channel:manage:redemptions", "Updates only the pause state of a reward created by this Twitch application."),
    "twitch.start_raid": ("Start Raid", "Raids", "channel:manage:raids", "Initiates a pending outgoing raid; Twitch EventSub confirms completion."),
    "twitch.cancel_raid": ("Cancel Raid", "Raids", "channel:manage:raids", "Cancels a pending outgoing raid tracked in this Hub session."),
    "twitch.create_clip": ("Create Clip", "Clips", "clips:edit", "Requests a clip from a live channel; submission does not confirm availability."),
    "twitch.get_hype_train_status": ("Get Hype Train Status", "Hype Train", "channel:read:hype_train", "Reads the broadcaster's current Hype Train status directly from Twitch."),
}

TWITCH_MENU_GROUPS = ("Chat", "Moderation", "Stream", "Users", "Clips", "Raids", "Channel Points", "Ads", "Polls", "Predictions", "Hype Train", "Utilities")
GENERAL_MENU = {
    **{key: item[1] for key, item in GENERAL_TASKS.items()},
    **dict.fromkeys(("twitch.send_chat_message", "twitch.send_pinned_message"), "Chat"),
    **dict.fromkeys(("twitch.shoutout_user", "twitch.moderate_user"), "Moderation"),
    **dict.fromkeys(("twitch.update_stream_title", "twitch.update_stream_category", "twitch.get_stream_information"), "Stream"),
    **dict.fromkeys(("twitch.get_user_info", "twitch.resolve_user", "twitch.get_follow_relationship"), "Users"),
    "twitch.get_user_clip": "Clips",
    "twitch.update_redemption": "Channel Points",
    **dict.fromkeys(("twitch.run_commercial", "twitch.snooze_ad"), "Ads"),
}


def _text(key, label, default="", *, required=False, multiline=False, placeholder=""):
    return dict(key=key, label=label, kind="multiline" if multiline else "text",
                default=default, required=required, placeholder=placeholder)


def _choice(key, label, choices, default):
    return dict(key=key, label=label, kind="choice", choices=choices, default=default)


_state = (("Enable", "on"), ("Disable", "off"))
_role = (_text("target", "Twitch login or user ID", required=True),
         _choice("action", "Action", (("Add", "add"), ("Remove", "remove")), "add"))
_reward = _text("reward_id", "Reward ID", required=True, placeholder="Stable reward ID or a Variable")
GENERAL_SCHEMAS = {
    "twitch.send_announcement": (
        _text("message", "Message", required=True, multiline=True),
        _choice("color", "Announcement color", tuple((c.title(), c) for c in COLORS), "primary"),
    ),
    "twitch.update_chat_settings": (
        *(_choice(key, label, (("Leave unchanged", "keep"), *_state), "keep")
          for key, label in CHAT_SETTINGS),
        _text("follower_mode_duration", "Follow time (minutes)", "0", placeholder="0–129600 when enabling"),
        _text("slow_mode_wait_time", "Slow mode wait (seconds)", "30", placeholder="3–120 when enabling"),
    ),
    "twitch.clear_chat": (),
    "twitch.update_stream_tags": (_text("tags", "Replace custom tags", multiline=True, placeholder="One tag per line (up to 10); empty clears all"),),
    "twitch.update_stream_language": (_text("language", "Broadcast language", "en", required=True, placeholder="Language code (en, fr, other) or a Variable"),),
    "twitch.update_content_classification": (
        _choice("label", "Content classification", CLASSIFICATIONS, CLASSIFICATIONS[0][1]),
        _choice("state", "Action", _state, "on"),
    ),
    "twitch.manage_moderator": _role,
    "twitch.manage_vip": _role,
    "twitch.set_shield_mode": (_choice("state", "Shield Mode", _state, "on"),),
    "twitch.set_reward_enabled": (_reward, _choice("state", "Reward", _state, "on")),
    "twitch.set_reward_paused": (_reward, _choice("state", "Redemption", (("Pause", "on"), ("Resume", "off")), "on")),
    "twitch.start_raid": (_text("target", "Channel login or ID", required=True),),
    "twitch.cancel_raid": (),
    "twitch.create_clip": (
        _text("target", "Live channel", placeholder="Empty uses your channel; login, ID, or Variable"),
        _text("title", "Optional title"),
        _text("duration", "Optional length (seconds)", placeholder="5–60; Twitch defaults to 30"),
    ),
    "twitch.get_hype_train_status": (),
}
GENERAL_INPUTS = {
    key: tuple(field["key"] for field in fields if field["kind"] in {"text", "multiline"})
    for key, fields in GENERAL_SCHEMAS.items()
}
GENERAL_OUTPUTS = {
    "twitch.create_clip": ("created_clip_id", "created_clip_edit_url", "created_clip_url", "clip_creation_status"),
    "twitch.get_hype_train_status": tuple(f"hype_train_{key}" for key in (
        "lookup_status", "active", "id", "level", "progress", "goal", "total",
        "top_contributors", "started_at", "expires_at",
    )),
}
