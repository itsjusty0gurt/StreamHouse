from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from products.hub.core.profile_transactions import TransactionBlocked, reserve_guarded_json_changes
from products.hub.twitch.chatter_history import ChatterHistoryStore, ChatterRecord
from products.hub.twitch.user_groups import UserGroupService, UserGroupStore
from shared.streamhouse_runtime.json_store import guarded_publication


@dataclass(frozen=True)
class ViewerMerge:
    """Management-only projections and permits captured on the model owner's thread."""

    history_path: Path
    groups_path: Path
    history_generation: tuple[str | None, str | None] | None
    groups_generation: tuple[str | None, str | None] | None
    source_id: str
    target_id: str
    records: tuple[dict[str, Any], dict[str, Any]]
    memberships: tuple[frozenset[str], frozenset[str]]

    @classmethod
    def capture(cls, history: ChatterHistoryStore, groups: UserGroupService, source_id: str, target_id: str) -> ViewerMerge:
        if source_id == target_id or not source_id or not target_id:
            raise ValueError("Choose two different viewers.")
        return cls(
            history.path, groups.store.path,
            history._storage.loaded_generation(), groups.store._storage.loaded_generation(),
            source_id, target_id,
            (history.management_record(history.records[source_id]), history.management_record(history.records[target_id])),
            (frozenset(groups.store.memberships.get(source_id, ())), frozenset(groups.store.memberships.get(target_id, ()))),
        )

    def publish(self, *, apply_now: bool = True) -> tuple[ChatterHistoryStore, UserGroupStore] | None:
        """Publish on the profile worker, without reading or modifying live models."""
        with guarded_publication():
            history = ChatterHistoryStore(self.history_path)
            groups = UserGroupStore(self.groups_path)
            history.load()
            groups.load()
            if (self.history_generation != history._storage.loaded_generation()
                    or self.groups_generation != groups._storage.loaded_generation()):
                raise TransactionBlocked("Viewer data changed. Reopen the editor before merging.")

            for user_id, record, memberships in zip((self.source_id, self.target_id), self.records, self.memberships):
                history.records[user_id] = ChatterRecord.from_dict(record)
                if memberships:
                    groups.memberships[user_id] = set(memberships)
                else:
                    groups.memberships.pop(user_id, None)
            history.merge_records(self.source_id, self.target_id)
            UserGroupService(groups).merge_users(self.source_id, self.target_id, save=False)
            if not reserve_guarded_json_changes((
                (history._storage, history._payload(), None),
                (groups._storage, groups.to_payload(), None),
            ), apply_now=apply_now):
                raise TransactionBlocked("The viewer merge made no durable change.")
            if apply_now:
                history.load()
                groups.load()
                return history, groups

    def adopt(
        self, live_history: ChatterHistoryStore, live_groups: UserGroupService,
        result: tuple[ChatterHistoryStore, UserGroupStore],
    ) -> None:
        """Merge the still-live records once, including arrivals since capture."""
        if not {self.source_id, self.target_id} <= live_history.records.keys():
            raise TransactionBlocked("Live viewer state changed. Reopen Hub to load the committed merge.")
        history, groups = result
        live_history._storage.adopt_loaded_permission(history._storage)
        live_groups.store._storage.adopt_loaded_permission(groups._storage)
        live_history.merge_records(self.source_id, self.target_id)
        live_groups.merge_users(self.source_id, self.target_id, save=False)
