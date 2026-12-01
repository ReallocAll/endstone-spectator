from __future__ import annotations

from dataclasses import dataclass, field
from types import ModuleType
from typing import TYPE_CHECKING
from uuid import UUID

import bedrock_protocol
from bedrock_protocol import (
    DataItemBytePayload,
    DataItemEntry,
    DataItemFloatPayload,
    DataItemInt64Payload,
    DataItemStringPayload,
    DecodeError,
    EncodeError,
)

if TYPE_CHECKING:
    from endstone import Player
    from endstone.event import PacketSendEvent


_FLAGS_ID = 0
_NAME_ID = 4
_SCALE_ID = 38
_NAMETAG_ALWAYS_SHOW_ID = 81
_NAME_FLAGS = (1 << 14) | (1 << 15)
# Give clients a glyph-free name instead of triggering their empty-name fallback.
_HIDDEN_NAME = "\u200b"
_HIDDEN_VALUES = {_NAME_ID: _HIDDEN_NAME, _SCALE_ID: 0.0, _NAMETAG_ALWAYS_SHOW_ID: 0}
_PAYLOAD_TYPES = {
    _FLAGS_ID: DataItemInt64Payload,
    _NAME_ID: DataItemStringPayload,
    _SCALE_ID: DataItemFloatPayload,
    _NAMETAG_ALWAYS_SHOW_ID: DataItemBytePayload,
}
_MetadataPayload = DataItemBytePayload | DataItemFloatPayload | DataItemInt64Payload | DataItemStringPayload


def _packet_codecs(protocol_version: int) -> tuple[ModuleType, ModuleType | None]:
    bindings = {
        int(name[1:]): module
        for name, module in vars(bedrock_protocol).items()
        if name.startswith("v") and name[1:].isdecimal() and isinstance(module, ModuleType)
    }
    if not bindings:
        raise ImportError("No versioned Bedrock packet codecs were found")
    if protocol_version in bindings:
        return bindings[protocol_version], None
    lower = max((number for number in bindings if number < protocol_version), default=None)
    upper = min((number for number in bindings if number > protocol_version), default=None)
    if lower is None:
        return bindings[min(bindings)], None
    return bindings[lower], bindings[upper] if upper is not None else None


@dataclass
class _TrackedPlayer:
    player_id: UUID
    entity_id: int
    runtime_id: int
    original: dict[int, _MetadataPayload] = field(default_factory=dict)
    masked: set[int] = field(default_factory=set)

    def forget_metadata(self) -> None:
        self.original.clear()
        self.masked.clear()


@dataclass
class _View:
    runtime_id: int
    players: dict[int, _TrackedPlayer] = field(default_factory=dict)
    followed: UUID | None = None
    awaiting_metadata: _TrackedPlayer | None = None

    def clear_players(self) -> None:
        self.players.clear()
        self.awaiting_metadata = None


def _hidden_payload(metadata_id: int, payload: _MetadataPayload) -> _MetadataPayload | None:
    original = payload.value
    hidden = original & ~_NAME_FLAGS if metadata_id == _FLAGS_ID else _HIDDEN_VALUES[metadata_id]
    return type(payload)(value=hidden) if hidden != original else None


def _runtime_id(payload: bytes) -> int | None:
    # The known SetActorData formats start with an unsigned 64-bit VarInt.
    value = 0
    for index, byte in enumerate(payload[:10]):
        if index == 9 and byte > 1:
            break
        value |= (byte & 0x7f) << (index * 7)
        if byte < 0x80:
            return value
    return None


class ModelMask:
    """Maintain a model and nametag overlay for each viewer's followed player."""

    def __init__(self, protocol_version: int) -> None:
        self._codec, self._comparison_codec = _packet_codecs(protocol_version)
        packets = {packet.__name__: packet for packet in self._codec.packets.values()}
        self._add_player_packet = packets["AddPlayerPacket"]
        self._set_actor_data_packet = packets["SetActorDataPacket"]
        self._remove_actor_packet = packets["RemoveActorPacket"]
        self._change_dimension_packet = packets["ChangeDimensionPacket"]
        self._tracked_packets = {
            self._add_player_packet.ID,
            self._set_actor_data_packet.ID,
            self._remove_actor_packet.ID,
            self._change_dimension_packet.ID,
        }
        self._comparison_only_ids = set()
        if self._comparison_codec is not None:
            packet_names = {self._codec.packets[packet_id].__name__ for packet_id in self._tracked_packets}
            self._comparison_only_ids = {
                packet_id for packet_id, packet in self._comparison_codec.packets.items()
                if packet.__name__ in packet_names and packet_id not in self._tracked_packets
            }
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
            view.awaiting_metadata = _TrackedPlayer(target.unique_id, target.id, target.runtime_id)
        elif actor.player_id == target.unique_id and actor.entity_id == target.id:
            hidden = {
                metadata_id: replacement
                for metadata_id, value in actor.original.items()
                if (replacement := _hidden_payload(metadata_id, value)) is not None
            }
            if hidden:
                payload = self._encode_metadata(actor, hidden)
                if payload is None:
                    return
                # A failed send can already have reached the client.
                actor.masked.update(hidden)
                self._send_metadata(viewer, actor, payload)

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
            if actor.player_id == followed and actor.masked:
                original = {metadata_id: actor.original[metadata_id] for metadata_id in actor.masked}
                payload = self._encode_metadata(actor, original)
                if payload is not None:
                    self._send_metadata(viewer, actor, payload)
                actor.masked.clear()
                break
        view.followed = None
        view.awaiting_metadata = None

    def forget(self, player: Player) -> None:
        player_id = player.unique_id
        self._views.pop(player_id, None)
        for view in self._views.values():
            if view.followed == player_id:
                view.followed = None
                view.awaiting_metadata = None
            for runtime_id, actor in tuple(view.players.items()):
                if actor.player_id == player_id:
                    del view.players[runtime_id]

    def outgoing(self, event: PacketSendEvent) -> None:
        packet_id = event.packet_id
        if packet_id not in self._tracked_packets and packet_id not in self._comparison_only_ids:
            return
        viewer = event.player
        if viewer is None or not viewer.is_valid:
            return

        view = self._views.get(viewer.unique_id)
        if view is not None and view.runtime_id != viewer.runtime_id:
            self._views.pop(viewer.unique_id)
            view = None

        if packet_id == self._add_player_packet.ID:
            self._add_player(event, viewer, view)
        elif view is not None:
            if packet_id == self._set_actor_data_packet.ID:
                self._update_player(event, viewer, view)
            elif packet_id == self._remove_actor_packet.ID and (view.players or view.awaiting_metadata is not None):
                packet = self._decode_exact(self._remove_actor_packet, event.payload)
                if packet is None:
                    # The client may remove an actor we can no longer identify.
                    view.clear_players()
                    return
                if view.awaiting_metadata is not None and view.awaiting_metadata.entity_id == packet.entity_id:
                    view.awaiting_metadata = None
                for runtime_id, actor in view.players.items():
                    if actor.entity_id == packet.entity_id:
                        del view.players[runtime_id]
                        break
            elif packet_id == self._change_dimension_packet.ID or packet_id in self._comparison_only_ids:
                view.clear_players()

    def _encode_agreed(self, packet) -> bytes | None:
        comparison = self._comparison_codec
        if comparison is not None and comparison.packets.get(packet.ID) is not type(packet):
            return None
        payload = self._codec.encode(packet)
        if comparison is None:
            return payload
        try:
            return payload if comparison.encode(packet) == payload else None
        except EncodeError:
            return None

    def _decode_exact(self, packet_type: type, original: bytes):
        comparison = self._comparison_codec
        try:
            packet = self._codec.decode(packet_type, original)
            if self._encode_agreed(packet) != original:
                return None
            if comparison is not None and comparison.decode(packet_type, original) != packet:
                return None
            return packet
        except (DecodeError, EncodeError):
            return None

    def _view(self, viewer: Player) -> _View:
        view = self._views.get(viewer.unique_id)
        if view is None or view.runtime_id != viewer.runtime_id:
            view = self._views[viewer.unique_id] = _View(viewer.runtime_id)
        return view

    def _add_player(self, event: PacketSendEvent, viewer: Player, view: _View | None) -> None:
        packet = self._decode_exact(self._add_player_packet, event.payload)
        if packet is None:
            if view is not None:
                # An unrecognized spawn may reuse a tracked actor's runtime ID.
                view.clear_players()
            return
        if packet.uuid == viewer.unique_id:
            return
        if view is None:
            view = self._view(viewer)
        actor = _TrackedPlayer(packet.uuid, packet.abilities_data.target_player, packet.runtime_id)
        if packet.name:
            actor.original[_NAME_ID] = DataItemStringPayload(value=packet.name)
        for runtime_id, previous in tuple(view.players.items()):
            if previous.player_id == actor.player_id or previous.entity_id == actor.entity_id:
                del view.players[runtime_id]
        view.players[packet.runtime_id] = actor
        pending = view.awaiting_metadata
        if pending is not None and (
            pending.player_id == actor.player_id or pending.runtime_id == actor.runtime_id
            or pending.entity_id == actor.entity_id
        ):
            view.awaiting_metadata = None
        self._observe_metadata(event, packet, "unpack", actor, view.followed == actor.player_id)

    def _update_player(self, event: PacketSendEvent, viewer: Player, view: _View) -> None:
        original = event.payload
        runtime_id = _runtime_id(original)
        if runtime_id is None:
            for actor in view.players.values():
                actor.forget_metadata()
            return
        if (viewer.unique_id, view.runtime_id, runtime_id) in self._sending:
            return
        actor = view.players.get(runtime_id)
        if actor is None:
            actor = view.awaiting_metadata
            if actor is None or actor.runtime_id != runtime_id:
                return
        packet = self._decode_exact(self._set_actor_data_packet, original)
        if packet is None or packet.id != runtime_id:
            actor.forget_metadata()
            return
        self._observe_metadata(event, packet, "packed_items", actor, view.followed == actor.player_id)
        if actor is view.awaiting_metadata and actor.original:
            view.players[runtime_id] = actor
            view.awaiting_metadata = None

    def _observe_metadata(
        self, event: PacketSendEvent, packet, metadata_field: str,
        actor: _TrackedPlayer, hide: bool,
    ) -> None:
        metadata = getattr(packet, metadata_field)
        items = metadata.data
        observed = {}
        for item in items:
            if item.id in _PAYLOAD_TYPES:
                observed[item.id] = None if item.id in observed else item

        changed = set()
        for metadata_id, item in observed.items():
            payload = item.payload if item is not None else None
            actor.masked.discard(metadata_id)
            if not isinstance(payload, _PAYLOAD_TYPES[metadata_id]):
                actor.original.pop(metadata_id, None)
                continue
            actor.original[metadata_id] = payload
            if hide and (replacement := _hidden_payload(metadata_id, payload)) is not None:
                item.payload = replacement
                changed.add(metadata_id)
        if hide and metadata_field == "unpack" and _NAME_ID not in observed and _NAME_ID in actor.original:
            # The player's spawn name is the baseline when NAME was omitted.
            items.append(DataItemEntry(id=_NAME_ID, payload=DataItemStringPayload(value=_HIDDEN_NAME)))
            changed.add(_NAME_ID)
        if not changed:
            return

        metadata.data = items
        setattr(packet, metadata_field, metadata)
        try:
            if self._comparison_codec is not None:
                originals = {metadata_id: actor.original[metadata_id] for metadata_id in changed}
                if self._encode_metadata(actor, originals) is None:
                    return
            payload = self._encode_agreed(packet)
        except EncodeError:
            return
        if payload is None:
            return
        event.payload = payload
        actor.masked.update(changed)

    def _encode_metadata(self, actor: _TrackedPlayer, values: dict[int, _MetadataPayload]) -> bytes | None:
        packet = self._set_actor_data_packet(id=actor.runtime_id)
        metadata = packet.packed_items
        metadata.data = [DataItemEntry(id=metadata_id, payload=values[metadata_id]) for metadata_id in sorted(values)]
        packet.packed_items = metadata
        return self._encode_agreed(packet)

    def _send_metadata(self, viewer: Player, actor: _TrackedPlayer, payload: bytes) -> None:
        # Endstone dispatches synchronously. Earlier listeners can edit the payload.
        self._sending.append((viewer.unique_id, viewer.runtime_id, actor.runtime_id))
        try:
            viewer.send_packet(self._set_actor_data_packet.ID, payload)
        finally:
            self._sending.pop()
