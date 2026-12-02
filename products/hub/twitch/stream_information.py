"""Authoritative broadcaster metadata and a verified, field-scoped update."""
from dataclasses import dataclass, field

from products.hub.twitch.auth import TwitchAuthState
from products.hub.twitch.general_actions import (
    TwitchActionError, stream_classification, stream_language, stream_tags, twitch_request,
)
from products.hub.twitch.general_catalog import CLASSIFICATIONS


MANAGE_SCOPE = "channel:manage:broadcast"
LABEL_NAMES = {f"label:{key}": name for name, key in CLASSIFICATIONS}
FIELD_NAMES = {
    "title": "Title", "game_id": "Category", "tags": "Tags",
    "broadcaster_language": "Language", **LABEL_NAMES,
}


@dataclass(frozen=True, slots=True)
class Category:
    identifier: str
    name: str = field(compare=False)
    art_url: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True)
class StreamInformation:
    title: str
    category: Category
    tags: tuple[str, ...]
    language: str
    labels: frozenset[str]

    def value(self, key):
        if key.startswith("label:"):
            return key.removeprefix("label:") in self.labels
        return {
            "title": self.title, "game_id": self.category, "tags": self.tags,
            "broadcaster_language": self.language,
        }[key]


@dataclass(frozen=True, slots=True)
class StreamEdit:
    baseline: object
    desired: object


@dataclass(frozen=True, slots=True)
class StreamApplyResult:
    published: StreamInformation | None
    expected: dict
    issue: str = ""
    conflicts: tuple[str, ...] = ()
    read_issue: str = ""


def normalize_stream_edit(key, desired):
    if key == "title":
        title = desired.strip()
        if not title or len(title) > 140 or len(title.splitlines()) != 1:
            raise TwitchActionError("Enter a single-line stream title of 1–140 characters.")
        return title
    if key == "game_id" and isinstance(desired, Category) and (
        desired.identifier == "" or desired.identifier.isascii() and desired.identifier.isdecimal()
    ):
        return desired
    if key == "tags":
        return tuple(stream_tags(desired))
    if key == "broadcaster_language":
        return stream_language(desired)
    if key in LABEL_NAMES and type(desired) is bool:
        return desired
    raise TwitchActionError("Choose a supported Twitch stream setting.")


class TwitchStreamInformationService:
    def __init__(self, twitch):
        self._twitch = twitch

    def _require_session(self, token, *, write=False):
        auth = self._twitch.auth
        if (
            token is None or not token.user_id or not token.access_token
            or auth is None or auth.state is not TwitchAuthState.SIGNED_IN
            or self._twitch.engagement_token() is not token
        ):
            raise TwitchActionError("The Twitch broadcaster session changed. Refresh before trying again.", "unavailable")
        if write and MANAGE_SCOPE not in token.scopes:
            raise TwitchActionError("Reauthorize the broadcaster in Twitch → Account to edit stream information.", "missing_scope")

    def read(self, token):
        self._require_session(token)
        raw = twitch_request(
            lambda: self._twitch.helix.get_channel_information(token.user_id, token), write=False,
        )
        self._require_session(token)
        text_keys = ("title", "game_id", "game_name", "broadcaster_language")
        list_keys = ("tags", "content_classification_labels")
        if not isinstance(raw, dict) or raw.get("broadcaster_id") != token.user_id or any(
            not isinstance(raw.get(key), str) for key in text_keys
        ) or any(
            not isinstance(raw.get(key), list) or any(not isinstance(item, str) for item in raw[key])
            for key in list_keys
        ):
            raise TwitchActionError("Twitch did not return complete stream information for this broadcaster.", "invalid_response")
        identifier = raw["game_id"]
        return StreamInformation(
            raw["title"], Category("" if identifier == "0" else identifier, raw["game_name"]),
            tuple(raw["tags"]), raw["broadcaster_language"], frozenset(raw["content_classification_labels"]),
        )

    def search(self, token, query):
        query = query.strip()
        if not 1 <= len(query) <= 100:
            raise TwitchActionError("Enter a category search of 1–100 characters.")
        self._require_session(token)
        raw = twitch_request(lambda: self._twitch.helix.search_categories(query, token), write=False)
        self._require_session(token)
        results = {}
        for item in raw[:20]:
            identifier, name = item.get("id"), item.get("name")
            if isinstance(identifier, str) and identifier.isascii() and identifier.isdecimal() and isinstance(name, str) and name.strip():
                artwork = item.get("box_art_url")
                results.setdefault(identifier, Category(identifier, name, artwork if isinstance(artwork, str) else ""))
        return tuple(results.values())

    def category_art(self, token, identifier):
        self._require_session(token)
        raw = twitch_request(lambda: self._twitch.helix.get_category(identifier, token), write=False)
        self._require_session(token)
        artwork = raw.get("box_art_url") if isinstance(raw, dict) and raw.get("id") == identifier else None
        return artwork if isinstance(artwork, str) else ""

    def apply(self, token, edits, cancellation=None):
        self._require_session(token, write=True)
        expected = {key: normalize_stream_edit(key, edit.desired) for key, edit in edits.items()}
        before = self.read(token)
        pending = {key: value for key, value in expected.items() if before.value(key) != value}
        conflicts = tuple(key for key in pending if before.value(key) != edits[key].baseline)
        if conflicts or not pending:
            return StreamApplyResult(before, expected, conflicts=conflicts)
        fields = {key: value for key, value in pending.items() if key in FIELD_NAMES and key not in LABEL_NAMES}
        if "game_id" in fields:
            fields["game_id"] = fields["game_id"].identifier or "0"
        if "tags" in fields:
            fields["tags"] = list(fields["tags"])
        labels = [stream_classification(key.removeprefix("label:"), value)
                  for key, value in pending.items() if key in LABEL_NAMES]
        if labels:
            fields["content_classification_labels"] = labels
        self._require_session(token, write=True)
        issue = ""
        try:
            self._twitch.general_actions.write_stream_information(
                token.user_id, token, fields, cancellation, allow_disconnected=True,
            )
        except TwitchActionError as error:
            issue = str(error)
        read_issue = ""
        try:
            after = self.read(token)
        except TwitchActionError as error:
            after = None
            read_issue = f"Could not verify published changes. {error} Refresh before trying again."
        return StreamApplyResult(after, expected, issue=issue, read_issue=read_issue)
