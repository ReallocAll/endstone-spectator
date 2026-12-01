import unittest
from importlib.util import find_spec
from struct import unpack
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

if find_spec("bedrock_protocol") is None:
    raise unittest.SkipTest("The model mask tests require the Bedrock protocol codec")

from bedrock_protocol import (
    ChangeDimensionPacket,
    DataItemBytePayload,
    DataItemEntry,
    DataItemFloatPayload,
    DataItemInt64Payload,
    DataItemIntPayload,
    DataItemStringPayload,
    PropertySyncData,
    RemoveActorPacket,
    SerializedAbilitiesData,
    SerializedNetworkItemStackDescriptor,
    SetActorDataPacket,
    SynchedActorData,
    Vec3,
    v2225,
)
from bedrock_protocol.v2225 import AddPlayerPacket

from endstone_spectator.model_mask import ModelMask


def metadata(*entries):
    return SynchedActorData.CopyableDataList(data=[DataItemEntry(id=id_, payload=payload) for id_, payload in entries])


def scale(value):
    return 38, DataItemFloatPayload(value=value)


class Player:
    def __init__(self, runtime_id, mask, *, unique_id=None):
        self.unique_id = unique_id or uuid4()
        self.runtime_id = runtime_id
        self.id = -runtime_id - 1000
        self.is_valid = True
        self.is_dead = False
        self.sent = []
        self.send_hook = None
        self.mask = mask

    def send_packet(self, packet_id, payload):
        event = SimpleNamespace(player=self, packet_id=packet_id, payload=payload)
        if self.send_hook is not None:
            self.send_hook(event)
        self.mask.outgoing(event)
        self.sent.append((packet_id, event.payload))


class ModelMaskTest(unittest.TestCase):
    def setUp(self):
        self.mask = ModelMask(2225)
        self.viewer = Player(0x4051, self.mask)
        self.target = Player(0x5051, self.mask)
        self.witness = Player(0x5052, self.mask)

    def spawn(self, actor, *entries, name=""):
        return AddPlayerPacket(
            uuid=actor.unique_id,
            name=name,
            runtime_id=actor.runtime_id,
            platform_online_id="test platform",
            pos=Vec3(x=20.5, y=81, z=-3),
            carried_item=SerializedNetworkItemStackDescriptor(id=7, stack_size=8),
            unpack=metadata(*entries),
            abilities_data=SerializedAbilitiesData(target_player=actor.id),
            device_id="&\x03\x03ABCD",
            build_platform=7,
        )

    def update(self, actor, *entries):
        return SetActorDataPacket(
            id=actor.runtime_id,
            packed_items=metadata(*entries),
            synched_properties=PropertySyncData(
                int_entries=[PropertySyncData.PropertySyncIntEntry(property_index=1, data=-5)],
                float_entries=[PropertySyncData.PropertySyncFloatEntry(property_index=2, data=1.5)],
            ),
            tick=81762,
        )

    def outgoing(self, viewer, packet):
        return self.outgoing_raw(viewer, packet.ID, v2225.encode(packet))

    def outgoing_raw(self, viewer, packet_id, payload):
        event = SimpleNamespace(player=viewer, packet_id=packet_id, payload=payload)
        self.mask.outgoing(event)
        return event.payload

    def assert_metadata_sends(self, viewer, *updates):
        packets = [
            SetActorDataPacket(id=actor.runtime_id, packed_items=metadata(*entries)) for actor, entries in updates
        ]
        self.assertEqual(viewer.sent, [(packet.ID, v2225.encode(packet)) for packet in packets])

    def assert_scale_sends(self, viewer, *updates):
        self.assert_metadata_sends(viewer, *((actor, (scale(value),)) for actor, value in updates))

    def test_add_player_changes_only_the_scale_bytes_for_the_follower(self):
        self.mask.follow(self.viewer, self.target)
        # The name/device data contains the same bytes as the typed scale item.
        size = unpack("<f", b"ABCD")[0]
        first = (0, DataItemInt64Payload(value=844459290394624))
        rest = (
            (84, DataItemStringPayload(value="&\x03\x03ABCD")),
            (53, DataItemFloatPayload(value=0.6)),
            (54, DataItemFloatPayload(value=1.8)),
            (92, DataItemInt64Payload(value=35184405643264)),
        )
        spawn = self.spawn(self.target, first, scale(size), *rest)
        expected = self.spawn(self.target, first, scale(0), *rest)
        self.assertEqual(self.outgoing(self.viewer, spawn), v2225.encode(expected))
        self.assertEqual(self.outgoing(self.witness, spawn), v2225.encode(spawn))
        own_spawn = self.spawn(self.viewer, scale(size))
        self.assertEqual(self.outgoing(self.target, own_spawn), v2225.encode(own_spawn))
        self.assert_scale_sends(self.viewer)
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer, (self.target, size))

    def test_follow_hides_nametag_and_restores_the_latest_recipient_metadata(self):
        flags = (0, DataItemInt64Payload(value=(1 << 56) | (1 << 15) | (1 << 14) | (1 << 3)))
        hidden_flags = (0, DataItemInt64Payload(value=(1 << 56) | (1 << 3)))
        name = (4, DataItemStringPayload(value="Viewer's target"))
        hidden_name = (4, DataItemStringPayload(value="\u200b"))
        visible = (81, DataItemBytePayload(value=1))
        hidden = (81, DataItemBytePayload(value=0))
        spawn = self.spawn(self.target, flags, name, scale(1.25), visible)
        for recipient in (self.viewer, self.witness, self.target):
            self.assertEqual(self.outgoing(recipient, spawn), v2225.encode(spawn))

        self.mask.follow(self.viewer, self.target)
        hide_entries = (hidden_flags, hidden_name, scale(0), hidden)
        self.assert_metadata_sends(self.viewer, (self.target, hide_entries))

        renamed = (4, DataItemStringPayload(value="Renamed by another plugin"))
        new_flags = (0, DataItemInt64Payload(value=(1 << 57) | (1 << 14) | (1 << 5)))
        masked_new_flags = (0, DataItemInt64Payload(value=(1 << 57) | (1 << 5)))
        for original, expected in (((renamed,), (hidden_name,)), ((new_flags, hidden), (masked_new_flags, hidden))):
            update = self.update(self.target, *original)
            self.assertEqual(self.outgoing(self.viewer, update), v2225.encode(self.update(self.target, *expected)))
            self.assertEqual(self.outgoing(self.witness, update), v2225.encode(update))
            self.assertEqual(self.outgoing(self.target, update), v2225.encode(update))

        self.mask.release(self.viewer)
        self.assert_metadata_sends(self.viewer, (self.target, hide_entries), (self.target, (new_flags, renamed, scale(1.25))))
        self.assert_metadata_sends(self.witness)
        self.assert_metadata_sends(self.target)

    def test_spawn_hides_nametag_before_delivery_without_changing_player_identity(self):
        name = (4, DataItemStringPayload(value="Custom Name"))
        hidden_name = (4, DataItemStringPayload(value="\u200b"))
        gamertag = (4, DataItemStringPayload(value="Original Gamertag"))
        visible = (81, DataItemBytePayload(value=1))
        hidden = (81, DataItemBytePayload(value=0))
        for names in ((), (name,)):
            with self.subTest(custom_name=bool(names)):
                self.mask.forget(self.viewer)
                self.viewer.sent.clear()
                self.mask.follow(self.viewer, self.target)
                original = self.spawn(self.target, *names, scale(1), visible, name="Original Gamertag")
                expected_entries = (hidden_name, scale(0), hidden) if names else (scale(0), hidden, hidden_name)
                expected = self.spawn(self.target, *expected_entries, name="Original Gamertag")
                self.assertEqual(self.outgoing(self.viewer, original), v2225.encode(expected))
                self.assertEqual(self.outgoing(self.witness, original), v2225.encode(original))
                self.mask.release(self.viewer)
                restored_name = name if names else gamertag
                self.assert_metadata_sends(self.viewer, (self.target, (restored_name, scale(1), visible)))

    def test_initial_overlay_restores_an_explicit_empty_name(self):
        original = (4, DataItemStringPayload(value=""))
        hidden = (4, DataItemStringPayload(value="\u200b"))
        self.outgoing(self.viewer, self.spawn(self.target, original, name="Original Gamertag"))
        self.mask.follow(self.viewer, self.target)
        self.mask.release(self.viewer)
        self.assert_metadata_sends(self.viewer, (self.target, (hidden,)), (self.target, (original,)))

    def test_reload_waits_for_nametag_metadata_and_switch_restores_it(self):
        self.mask.follow(self.viewer, self.target)
        name = (4, DataItemStringPayload(value="Restorable name"))
        update = self.update(self.target, name)
        hidden = self.update(self.target, (4, DataItemStringPayload(value="\u200b")))
        self.assertEqual(self.outgoing(self.viewer, update), v2225.encode(hidden))
        self.assert_metadata_sends(self.viewer)
        self.mask.follow(self.viewer, self.witness)
        self.assert_metadata_sends(self.viewer, (self.target, (name,)))

    def test_follow_and_release_remember_latest_scale_without_reprocessing_own_send(self):
        self.outgoing(self.viewer, self.spawn(self.target, scale(1.25)))
        self.mask.follow(self.viewer, self.target)
        self.mask.follow(self.viewer, self.target)
        self.assert_scale_sends(self.viewer, (self.target, 0))

        flags = (0, DataItemInt64Payload(value=844459290394656))
        data = self.update(self.target, flags, scale(0.75))
        expected = self.update(self.target, flags, scale(0))
        self.assertEqual(self.outgoing(self.viewer, data), v2225.encode(expected))
        self.assertEqual(self.outgoing(self.witness, data), v2225.encode(data))
        flags_only = self.update(self.target, flags)
        self.assertEqual(self.outgoing(self.viewer, flags_only), v2225.encode(flags_only))

        self.mask.release(self.viewer)
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer, (self.target, 0), (self.target, 0.75))
        self.assertEqual(self.outgoing(self.viewer, data), v2225.encode(data))

    def test_external_zero_replaces_a_previously_masked_scale(self):
        self.outgoing(self.viewer, self.spawn(self.target, scale(1.25)))
        self.mask.follow(self.viewer, self.target)
        data = self.update(self.target, scale(-0.0))
        self.assertEqual(self.outgoing(self.viewer, data), v2225.encode(data))
        self.mask.release(self.viewer)
        self.mask.follow(self.viewer, self.target)
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer, (self.target, 0))

    def test_two_followers_keep_their_own_upstream_scales(self):
        for viewer, initial, last in ((self.viewer, 1.25, 0.5), (self.witness, 1.5, 2.5)):
            self.outgoing(viewer, self.spawn(self.target, scale(initial)))
            self.mask.follow(viewer, self.target)
            observed = self.outgoing(viewer, self.update(self.target, scale(last)))
            self.assertEqual(observed, v2225.encode(self.update(self.target, scale(0))))
        for viewer, last in ((self.viewer, 0.5), (self.witness, 2.5)):
            self.mask.release(viewer)
            self.assert_scale_sends(viewer, (self.target, 0), (self.target, last))

    def test_switch_restores_old_target_before_masking_new_target(self):
        self.outgoing(self.viewer, self.spawn(self.target, scale(0.5)))
        self.outgoing(self.viewer, self.spawn(self.witness, scale(1.25)))
        self.mask.follow(self.viewer, self.target)
        self.mask.follow(self.viewer, self.witness)
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer, (self.target, 0), (self.target, 0.5), (self.witness, 0), (self.witness, 1.25))

    def test_failed_send_can_be_released_and_failed_release_can_be_retried(self):
        def fail(event):
            raise RuntimeError("could not send")

        self.outgoing(self.viewer, self.spawn(self.target, scale(1.25)))
        self.viewer.send_hook = fail
        with self.assertRaises(RuntimeError):
            self.mask.follow(self.viewer, self.target)
        with self.assertRaises(RuntimeError):
            self.mask.release(self.viewer)
        self.viewer.send_hook = None
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer, (self.target, 1.25))

    def test_synthetic_packet_with_modified_tick_does_not_replace_upstream_scale(self):
        def edit_tick(event):
            packet = v2225.decode(SetActorDataPacket, event.payload)
            packet.tick = 134
            event.payload = v2225.encode(packet)
            self.outgoing(self.witness, self.update(self.target, scale(2.5)))

        self.outgoing(self.viewer, self.spawn(self.target, scale(1.25)))
        self.outgoing(self.witness, self.spawn(self.target, scale(1.5)))
        self.viewer.send_hook = edit_tick
        self.mask.follow(self.viewer, self.target)
        self.mask.release(self.viewer)

        expected = [
            SetActorDataPacket(id=self.target.runtime_id, packed_items=metadata(scale(value)), tick=134)
            for value in (0, 1.25)
        ]
        self.assertEqual(self.viewer.sent, [(packet.ID, v2225.encode(packet)) for packet in expected])
        self.mask.follow(self.witness, self.target)
        self.mask.release(self.witness)
        self.assert_scale_sends(self.witness, (self.target, 0), (self.target, 2.5))

    def test_removal_uses_unique_entity_id_and_fresh_spawn_replaces_runtime_id(self):
        self.mask.follow(self.viewer, self.target)
        self.outgoing(self.viewer, self.spawn(self.target, scale(1.0)))
        self.outgoing(self.viewer, RemoveActorPacket(entity_id=self.target.runtime_id))
        old_update = self.update(self.target, scale(0.75))
        self.assertEqual(self.outgoing(self.viewer, old_update), v2225.encode(self.update(self.target, scale(0))))
        self.outgoing(self.viewer, RemoveActorPacket(entity_id=self.target.id))
        self.assertEqual(self.outgoing(self.viewer, old_update), v2225.encode(old_update))

        replacement = Player(0x6028, self.mask, unique_id=self.target.unique_id)
        self.assertEqual(
            self.outgoing(self.viewer, self.spawn(replacement, scale(1.5))),
            v2225.encode(self.spawn(replacement, scale(0))),
        )
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer, (replacement, 1.5))

    def test_remove_or_change_dimension_discards_the_previous_client_actor(self):
        for packet in (RemoveActorPacket(entity_id=self.target.id), ChangeDimensionPacket()):
            with self.subTest(packet=type(packet)):
                self.mask.follow(self.viewer, self.target)
                self.outgoing(self.viewer, self.spawn(self.target, scale(1.0)))
                self.assertEqual(self.outgoing(self.viewer, packet), v2225.encode(packet))
                self.mask.release(self.viewer)
                self.assert_scale_sends(self.viewer)

    def test_remove_before_first_scale_closes_reload_fallback(self):
        self.mask.follow(self.viewer, self.target)
        self.outgoing(self.viewer, RemoveActorPacket(entity_id=self.target.id))
        stale = self.update(self.target, scale(1.25))
        self.assertEqual(self.outgoing(self.viewer, stale), v2225.encode(stale))
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer)

    def test_reload_waits_for_real_scale_and_allows_an_unrelated_reentrant_update(self):
        self.mask.follow(self.viewer, self.target)
        flags_only = self.update(self.target, (0, DataItemInt64Payload(value=1 << 5)))
        invalid_scale = self.update(self.target, (38, DataItemIntPayload(value=3)))
        self.assertEqual(self.outgoing(self.viewer, flags_only), v2225.encode(flags_only))
        self.assertEqual(self.outgoing(self.viewer, invalid_scale), v2225.encode(invalid_scale))
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer)

        self.mask.follow(self.viewer, self.target)
        actual = self.update(self.target, scale(0.5))
        self.assertEqual(self.outgoing(self.viewer, actual), v2225.encode(self.update(self.target, scale(0))))
        self.outgoing(self.viewer, self.spawn(self.witness, scale(1)))
        self.viewer.send_hook = lambda event: self.outgoing(self.viewer, self.update(self.witness, scale(1.75)))
        self.mask.release(self.viewer)
        self.viewer.send_hook = None
        self.mask.follow(self.viewer, self.witness)
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer, (self.target, 0.5), (self.witness, 0), (self.witness, 1.75))

    def test_forget_quit_discards_viewer_and_target_state(self):
        self.mask.follow(self.viewer, self.target)
        self.outgoing(self.viewer, self.spawn(self.target, scale(1.25)))
        self.mask.forget(self.target)
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer)

        spawn = self.spawn(self.target, scale(1))
        self.assertEqual(self.outgoing(self.viewer, spawn), v2225.encode(spawn))
        self.mask.follow(self.viewer, self.target)
        self.mask.forget(self.viewer)
        self.assert_scale_sends(self.viewer, (self.target, 0))

        rejoined = Player(self.viewer.runtime_id + 100, self.mask, unique_id=self.viewer.unique_id)
        self.mask.follow(rejoined, self.target)
        self.mask.release(rejoined)
        self.assert_scale_sends(rejoined)

    def test_invalid_players_and_uncached_actor_updates_are_ignored(self):
        self.target.is_valid = False
        self.mask.follow(self.viewer, self.target)
        self.target.is_valid = True
        self.target.is_dead = True
        self.mask.follow(self.viewer, self.target)
        self.target.is_dead = False
        spawn = self.spawn(self.target, scale(1))
        self.assertEqual(self.outgoing(self.viewer, spawn), v2225.encode(spawn))
        self.assertEqual(self.outgoing(None, spawn), v2225.encode(spawn))
        self.mask.follow(self.viewer, self.target)
        non_player = self.update(self.witness, scale(7))
        payload = v2225.encode(non_player)
        with patch.object(v2225, "decode", wraps=v2225.decode) as decode:
            self.assertEqual(self.outgoing_raw(self.viewer, non_player.ID, payload), payload)
            decode.assert_not_called()
        self.viewer.is_valid = False
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer, (self.target, 0))

    def test_malformed_and_noncanonical_packets_keep_original_bytes(self):
        self.mask.follow(self.viewer, self.target)
        malformed = b"\x80"
        self.assertEqual(self.outgoing_raw(self.viewer, AddPlayerPacket.ID, malformed), malformed)
        self.assertEqual(self.outgoing_raw(self.viewer, SetActorDataPacket.ID, malformed), malformed)

        actor = Player(1, self.mask)
        self.mask.follow(self.viewer, actor)
        original = v2225.encode(self.update(actor, scale(5)))
        self.assertEqual(original[:1], b"\x01")
        noncanonical = b"\x81\x00" + original[1:]
        self.assertEqual(v2225.decode(SetActorDataPacket, noncanonical), v2225.decode(SetActorDataPacket, original))
        self.assertEqual(self.outgoing_raw(self.viewer, SetActorDataPacket.ID, noncanonical), noncanonical)
        self.mask.release(self.viewer)
        self.mask.follow(self.viewer, actor)
        self.mask.release(self.viewer)
        self.assert_scale_sends(self.viewer)

    def test_rejected_metadata_drops_the_stale_scale_and_accepts_a_fresh_one(self):
        actor = Player(1, self.mask)
        update = v2225.encode(self.update(actor, scale(1.5)))
        wrong_type = v2225.encode(self.update(actor, (38, DataItemIntPayload(value=3))))
        for payload in (update[:-1], b"\x81\x00" + update[1:], b"\x80", wrong_type):
            with self.subTest(payload=payload):
                self.viewer.sent.clear()
                self.mask.forget(self.viewer)
                self.mask.follow(self.viewer, actor)
                self.outgoing(self.viewer, self.spawn(actor, scale(1.25)))
                self.assertEqual(self.outgoing_raw(self.viewer, SetActorDataPacket.ID, payload), payload)
                self.mask.release(self.viewer)
                self.mask.follow(self.viewer, actor)
                self.assert_scale_sends(self.viewer)

                expected = v2225.encode(self.update(actor, scale(0)))
                self.assertEqual(self.outgoing_raw(self.viewer, SetActorDataPacket.ID, update), expected)
                self.mask.release(self.viewer)
                self.assert_scale_sends(self.viewer, (actor, 1.5))

    def test_rejected_lifecycle_packets_discard_the_previous_client_actor(self):
        for packet_type in (AddPlayerPacket, RemoveActorPacket, ChangeDimensionPacket):
            with self.subTest(packet=packet_type):
                self.mask.follow(self.viewer, self.target)
                self.outgoing(self.viewer, self.spawn(self.target, scale(1.25)))
                original = b"\x80"
                self.assertEqual(self.outgoing_raw(self.viewer, packet_type.ID, original), original)
                update = self.update(self.target, scale(1.5))
                self.assertEqual(self.outgoing(self.viewer, update), v2225.encode(update))
                self.mask.release(self.viewer)
                self.assert_scale_sends(self.viewer)
