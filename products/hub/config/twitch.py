"""Public Twitch application configuration for Streamhouse Hub."""

TWITCH_CLIENT_ID = "5vcq2b7cedxv7moa92pbf0gg0f74v2"
TWITCH_SCOPES = (
    "user:read:chat",
    "user:write:chat",
    "channel:bot",
    "moderator:read:chatters",
    "moderator:read:followers",
    "moderation:read",
    "channel:moderate",
    "moderator:read:unban_requests",
    "moderator:manage:banned_users",
    "moderator:manage:chat_messages",
    "moderator:manage:chat_settings",
    "moderator:manage:announcements",
    "moderator:manage:shoutouts",
    "channel:manage:moderators",
    "channel:manage:vips",
    "channel:manage:raids",
    "user:read:follows",
    "channel:read:vips",
    "channel:read:subscriptions",
    "channel:read:ads",
    "channel:manage:ads",
    "channel:edit:commercial",
    "channel:manage:broadcast",
    "bits:read",
    "channel:manage:redemptions",
    "channel:read:polls",
    "channel:manage:polls",
    "channel:read:predictions",
    "channel:manage:predictions",
    "channel:read:hype_train",
    "moderator:read:shield_mode",
    "moderator:manage:shield_mode",
    "clips:edit",
)

TWITCH_BOT_SCOPES = (
    "user:read:chat",
    "user:write:chat",
    "user:bot",
)

TWITCH_AD_SCOPES = frozenset(
    {
        "channel:read:ads",
        "channel:manage:ads",
        "channel:edit:commercial",
    }
)

TWITCH_REDEMPTION_SCOPES = frozenset(
    {
        "channel:read:redemptions",
        "channel:manage:redemptions",
    }
)

TWITCH_CHANNEL_SNAPSHOT_SCOPES = frozenset(
    {
        "moderator:read:chatters",
        "moderator:read:followers",
        "moderation:read",
        "channel:read:vips",
        "channel:read:subscriptions",
        "channel:read:ads",
    }
)
