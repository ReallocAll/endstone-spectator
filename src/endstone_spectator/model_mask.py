from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from bedrock_protocol import (
    ChangeDimensionPacket,
    DataItemEntry,
    DataItemFloatPayload,
    DecodeError,
    EncodeError,
    RemoveActorPacket,
    SetActorDataPacket,
    SynchedActorData,
    v2225,
)
from bedrock_protocol.v2225 import AddPlayerPacket

if TYPE_CHECKING:
    from endstone import Player
    from endstone.event import PacketSendEvent


_SCALE_ID = 38
_TRACKED_PACKETS = {AddPlayerPacket.ID, SetActorDataPacket.ID, RemoveActorPacket.ID, ChangeDimensionPacket.ID}


@dataclass
class _TrackedPlayer:
    player_id: UUID
    entity_id: int
    runtime_id: int
    scale: DataItemFloatPayload | None = None
    masked: bool = False


@dataclass
class _View:
    runtime_id: int
    players: dict[int, _TrackedPlayer] = field(default_factory=dict)
    followed: UUID | None = None
    awaiting_scale: _TrackedPlayer | None = None


def _runtime_id(payload: bytes) -> int | None:
    # SetActorData starts with an unsigned 64-bit VarInt in protocol 2225.
    value = 0
    for index, byte in enumerate(payload[:10]):
        if index == 9 and byte > 1:
            break
        value |= (byte & 0x7f) << (index * 7)
        if byte < 0x80:
            return value
    return None


class ModelMask:
    """Maintain a scale overlay for each viewer's currently followed player."""

    def __init__(self) -> None:
        self._views: dict[UUID, _View] = {}
        self._sending: list[tuple[UUID, int, int]] = []

    def follow(self, viewer: Player, target: Player) -> None:
        if not viewer.is_valid or not target.is_valid or target.is_dead or viewer.unique_id == target.unique_id:
            return
        view = self._view(viewer)
        if view.followed == target.unique_id:
            return

        self.release(viewer)
        view.followed = target.unique_id
        actor = view.players.get(target.runtime_id)
        if actor is None:
            # A reload can leave this player visible without an observed AddPlayer.
            view.awaiting_scale = _TrackedPlayer(target.unique_id, target.id, target.runtime_id)
        elif actor.player_id == target.unique_id and actor.entity_id == target.id:
            if actor.scale is not None and actor.scale.value != 0.0:
                # A failed send can already have reached the client.
                actor.masked = True
                self._send_scale(viewer, actor, DataItemFloatPayload(value=0.0))

    def release(self, viewer: Player) -> None:
        view = self._views.get(viewer.unique_id)
        if view is None:
            return
        if not viewer.is_valid or view.runtime_id != viewer.runtime_id:
            self._views.pop(viewer.unique_id)
            return

        followed = view.followed
        if followed is None:
            return
        for actor in view.players.values():
            if actor.player_id == followed and actor.masked and actor.scale is not None:
                self._send_scale(viewer, actor, actor.scale)
                actor.masked = False
                break
        view.followed = None
        view.awaiting_scale = None

    def forget(self, player: Player) -> None:
        player_id = player.unique_id
        self._views.pop(player_id, None)
        for view in self._views.values():
            if view.followed == player_id:
                view.followed = None
                view.awaiting_scale = None
            for runtime_id, actor in tuple(view.players.items()):
                if actor.player_id == player_id:
                    del view.players[runtime_id]

    def outgoing(self, event: PacketSendEvent) -> None:
        packet_id = event.packet_id
        if packet_id not in _TRACKED_PACKETS:
            return
        viewer = event.player
        if viewer is None or not viewer.is_valid:
            return

        view = self._views.get(viewer.unique_id)
        if view is not None and view.runtime_id != viewer.runtime_id:
            self._views.pop(viewer.unique_id)
            view = None

        try:
            if packet_id == AddPlayerPacket.ID:
                self._add_player(event, viewer, view)
            elif view is not None:
                if packet_id == SetActorDataPacket.ID:
                    self._update_player(event, viewer, view)
                elif packet_id == RemoveActorPacket.ID and (view.players or view.awaiting_scale is not None):
                    packet = v2225.decode(RemoveActorPacket, event.payload)
                    if view.awaiting_scale is not None and view.awaiting_scale.entity_id == packet.entity_id:
                        view.awaiting_scale = None
                    for runtime_id, actor in view.players.items():
                        if actor.entity_id == packet.entity_id:
                            del view.players[runtime_id]
                            break
                elif packet_id == ChangeDimensionPacket.ID:
                    v2225.decode(ChangeDimensionPacket, event.payload)
                    view.players.clear()
                    view.awaiting_scale = None
        except DecodeError:
            return

    def _view(self, viewer: Player) -> _View:
        view = self._views.get(viewer.unique_id)
        if view is None or view.runtime_id != viewer.runtime_id:
            view = self._views[viewer.unique_id] = _View(viewer.runtime_id)
        return view

    def _add_player(self, event: PacketSendEvent, viewer: Player, view: _View | None) -> None:
        original = event.payload
        packet = v2225.decode(AddPlayerPacket, original)
        if packet.uuid == viewer.unique_id:
            return
        if view is None:
            view = self._view(viewer)
        actor = _TrackedPlayer(packet.uuid, packet.abilities_data.target_player, packet.runtime_id)
        for runtime_id, previous in tuple(view.players.items()):
            if previous.player_id == actor.player_id or previous.entity_id == actor.entity_id:
                del view.players[runtime_id]
        view.players[packet.runtime_id] = actor
        pending = view.awaiting_scale
        if pending is not None and (
            pending.player_id == actor.player_id or pending.runtime_id == actor.runtime_id
            or pending.entity_id == actor.entity_id
        ):
            view.awaiting_scale = None
        self._observe_scale(event, original, packet, actor, view.followed == actor.player_id)

    def _update_player(self, event: PacketSendEvent, viewer: Player, view: _View) -> None:
        original = event.payload
        runtime_id = _runtime_id(original)
        if runtime_id is None:
            return
        if (viewer.unique_id, view.runtime_id, runtime_id) in self._sending:
            return
        actor = view.players.get(runtime_id)
        if actor is None:
            actor = view.awaiting_scale
            if actor is None or actor.runtime_id != runtime_id:
                return
        packet = v2225.decode(SetActorDataPacket, original)
        self._observe_scale(event, original, packet, actor, view.followed == actor.player_id)
        if actor is view.awaiting_scale and actor.scale is not None:
            view.players[runtime_id] = actor
            view.awaiting_scale = None

    @staticmethod
    def _observe_scale(
        event: PacketSendEvent, original: bytes, packet: AddPlayerPacket | SetActorDataPacket,
        actor: _TrackedPlayer, hide: bool,
    ) -> None:
        metadata = packet.unpack if isinstance(packet, AddPlayerPacket) else packet.packed_items
        items = metadata.data
        scale = None
        changed = False
        for item in items:
            if item.id != _SCALE_ID:
                continue
            payload = item.payload
            if isinstance(payload, DataItemFloatPayload):
                scale = payload
                if hide and scale.value != 0.0:
                    item.payload = DataItemFloatPayload(value=0.0)
                    changed = True
        if scale is None:
            return
        actor.scale = scale
        actor.masked = False
        if not changed:
            return

        try:
            # Check that the typed codec preserves every untouched wire field.
            if v2225.encode(packet) != original:
                return
            metadata.data = items
            if isinstance(packet, AddPlayerPacket):
                packet.unpack = metadata
            else:
                packet.packed_items = metadata
            event.payload = v2225.encode(packet)
            actor.masked = scale.value != 0.0
        except EncodeError:
            return

    def _send_scale(self, viewer: Player, actor: _TrackedPlayer, scale: DataItemFloatPayload) -> None:
        entry = DataItemEntry(id=_SCALE_ID, payload=scale)
        packet = SetActorDataPacket(id=actor.runtime_id, packed_items=SynchedActorData.CopyableDataList(data=[entry]))
        payload = v2225.encode(packet)
        # Endstone dispatches synchronously. Earlier listeners can edit the payload.
        self._sending.append((viewer.unique_id, viewer.runtime_id, actor.runtime_id))
        try:
            viewer.send_packet(SetActorDataPacket.ID, payload)
        finally:
            self._sending.pop()
