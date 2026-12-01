import sys
import unittest
from dataclasses import dataclass, replace
from datetime import datetime
from importlib.util import find_spec
from logging import Logger
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, call, patch
from uuid import uuid4

if find_spec("endstone") is None:
    raise unittest.SkipTest("The session tests require the Endstone Python SDK")

from endstone import GameMode, Player
from endstone.command import Command, CommandSender
from endstone.event import EventPriority, PacketSendEvent, PlayerDimensionChangeEvent, PlayerJoinEvent, PlayerQuitEvent
from endstone.scheduler import Task

from endstone_spectator import plugin
from endstone_spectator.recovery import RecoveryStore, capture


@dataclass(frozen=True)
class Location:
    dimension: SimpleNamespace
    x: float
    y: float
    z: float
    pitch: float = 0
    yaw: float = 0


class PluginHarness(plugin.SpectatorPlugin):
    # Endstone normally fills these native properties when it loads a plugin.
    server = None
    logger = None
    name = "spectator"
    data_folder = None
    plugin_loader = None
    is_enabled = True


class SessionTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data_folder = Path(directory.name)
        self.recovery = RecoveryStore(self.data_folder / "recovery")

        self.overworld = SimpleNamespace(name="Overworld")
        self.nether = SimpleNamespace(name="Nether")
        self.players = []
        self.next_runtime_id = 0
        self.events = {}
        self.event_options = {}
        self.deferred = []
        self.scheduler = SimpleNamespace(run_task=Mock(side_effect=self.schedule_tick))
        self.server = SimpleNamespace(
            get_player=self.get_player,
            online_players=self.players,
            protocol_version=2259,
            start_time=datetime(2026, 12, 1),
            plugin_manager=SimpleNamespace(register_event=self.register_event),
            scheduler=self.scheduler,
        )
        self.viewer = self.player("Viewer", Location(self.overworld, 2, 81, 7, pitch=-13, yaw=28), GameMode.CREATIVE)
        self.target = self.player("Target One", Location(self.overworld, 155, 68, 77, pitch=25, yaw=90))
        self.original = capture(self.viewer)
        self.command = Command("spectate")

        self.follow = Mock(side_effect=self.follow_target)
        self.pending_dimension = Mock(return_value=None)
        self.clear = Mock()
        self.inventory = Mock()
        self.camera_applied = True
        self.camera = Mock(side_effect=lambda: SimpleNamespace(
            follow=self.follow, pending_dimension=self.pending_dimension, applied=self.camera_applied
        ))
        camera = patch.object(plugin, "Camera", self.camera)
        clear = patch.object(plugin, "clear_camera", self.clear)
        inventory = patch.object(plugin, "send_inventory", self.inventory)
        location = patch("endstone.level.Location", Location)
        for replacement in (camera, clear, inventory, location):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.plugin = self.enable_plugin()

    def enable_plugin(self):
        self.events.clear()
        self.event_options.clear()
        observer = PluginHarness()
        observer.server = self.server
        observer.logger = Mock(spec=Logger)
        observer.data_folder = str(self.data_folder)
        observer.on_enable()
        return observer

    def player(self, name, position, mode=GameMode.SURVIVAL, *, player_id=None, allowed=True):
        player = Mock(spec=Player)
        player.name = name
        player.unique_id = player_id or uuid4()
        self.next_runtime_id += 1
        player.runtime_id = self.next_runtime_id
        player.id = -self.next_runtime_id
        player.is_valid = True
        player.is_dead = False
        player.location = position
        player.game_mode = mode
        player.has_permission.return_value = allowed
        player.level.get_dimension.side_effect = {dim.name: dim for dim in (self.overworld, self.nether)}.get

        def teleport(destination):
            player.location = destination
            return True

        player.teleport.side_effect = teleport
        self.players.append(player)
        return player

    def get_player(self, identifier):
        for player in self.players:
            if identifier == player.unique_id or (
                isinstance(identifier, str) and identifier.casefold() == player.name.casefold()
            ):
                return player
        return None

    def follow_target(self, viewer, target):
        viewer.teleport(target.location)

    def schedule_tick(self, owner, callback, delay=0, period=0):
        task = Mock(spec=Task)
        if period:
            self.tick = callback
            self.task = task
        else:
            self.deferred.append(callback)
        return task

    def register_event(self, name, callback, priority, owner, ignore_cancelled):
        self.events[name] = callback
        self.event_options[name] = (priority, ignore_cancelled)

    def event(self, event_type, player, **properties):
        event = Mock(spec=event_type)
        event.configure_mock(player=player, **properties)
        self.events[getattr(event_type, "NAME", event_type.__name__)](event)
        return event

    def run_command(self, *args, sender=None):
        self.assertTrue(self.plugin.on_command(self.viewer if sender is None else sender, self.command, list(args)))

    def assert_untouched(self, target, original):
        self.assertEqual(capture(target), original)
        target.teleport.assert_not_called()
        target.set_rotation.assert_not_called()
        target.send_message.assert_not_called()

    def enable_mask(self):
        mask = Mock(spec=["follow", "outgoing", "release", "forget"])
        module = SimpleNamespace(ModelMask=Mock(return_value=mask))
        with patch.dict(sys.modules, {"endstone_spectator.model_mask": module}):
            self.plugin = self.enable_plugin()
        return mask

    def test_old_python_keeps_spectator_without_model_mask(self):
        with patch.object(plugin, "version_info", (3, 11)):
            self.plugin = self.enable_plugin()
        self.assertNotIn(getattr(PacketSendEvent, "NAME", PacketSendEvent.__name__), self.events)
        self.plugin.logger.warning.assert_called_once()
        self.run_command("start", "Target One")
        self.follow.assert_called_once_with(self.viewer, self.target)

    @unittest.skipUnless(sys.version_info >= (3, 12), "Model masking requires Python 3.12")
    def test_model_mask_registration_and_session_lifecycle(self):
        packet_event = getattr(PacketSendEvent, "NAME", PacketSendEvent.__name__)
        mask = self.enable_mask()
        self.assertEqual(self.events[packet_event], mask.outgoing)
        self.assertEqual(self.event_options[packet_event], (EventPriority.HIGHEST, True))

        alternate = self.player("Alternate", self.target.location)
        self.run_command("start", "Target One")
        self.run_command("start", "Alternate")
        self.event(PlayerQuitEvent, alternate)
        self.assertEqual(mask.mock_calls, [
            call.follow(self.viewer, self.target),
            call.follow(self.viewer, alternate),
            call.forget(alternate),
            call.release(self.viewer),
        ])
        self.deferred.pop()()

        self.run_command("start", "Target One")
        self.plugin.on_disable()
        self.assertEqual(mask.mock_calls[-2:], [call.follow(self.viewer, self.target), call.release(self.viewer)])
        self.assertEqual(capture(self.viewer), self.original)

    @unittest.skipUnless(find_spec("bedrock_protocol") is not None, "Model masking requires the Bedrock protocol codec")
    def test_model_mask_uses_the_announced_protocols_packet_layout(self):
        from bedrock_protocol import (
            DataItemBytePayload,
            DataItemEntry,
            DataItemFloatPayload,
            DataItemInt64Payload,
            DataItemStringPayload,
            PassengerOfBlockArguments,
            v712,
            v2168,
            v2225,
            v2259,
        )

        def metadata(container, *entries):
            container.data = [DataItemEntry(id=id_, payload=payload) for id_, payload in entries]
            return container

        visible_flags = (0, DataItemInt64Payload(value=0xC008))
        always_show = (81, DataItemBytePayload(value=1))
        spawn_values = (
            visible_flags,
            (4, DataItemStringPayload(value="Original name")),
            (38, DataItemFloatPayload(value=1.25)),
            always_show,
        )
        hidden_values = (4, DataItemStringPayload(value="\u200b")), (38, DataItemFloatPayload(value=0))
        updated_values = (4, DataItemStringPayload(value="Updated name")), (38, DataItemFloatPayload(value=1.5))
        hidden_spawn = (0, DataItemInt64Payload(value=8)), *hidden_values, (81, DataItemBytePayload(value=0))
        passenger_2225 = v712.PassengerOfBlockArguments(rotation=12, rotation_limit=45)
        passenger_2259 = PassengerOfBlockArguments(rotation=12, rotation_limit=45, block_type=4, pack_uuid=uuid4())
        for announced, codec, passenger in (
            (712, v712, None),
            (2168, v2168, None),
            (2225, v2225, passenger_2225),
            (2259, v2259, passenger_2259),
            (711, v712, None),
            (2192, v2168, None),
            (2260, v2259, passenger_2259),
        ):
            with self.subTest(announced=announced, codec=codec.__name__):
                self.server.protocol_version = announced
                self.plugin = self.enable_plugin()
                self.plugin.logger.warning.assert_not_called()
                self.viewer.send_packet.reset_mock()

                spawn = codec.packets[12](uuid=self.target.unique_id, runtime_id=self.target.runtime_id, device_id="Test")
                abilities = spawn.abilities_data
                abilities.target_player = self.target.id
                spawn.abilities_data = abilities
                item = spawn.carried_item
                item.id = 7
                item.stack_size = 8
                spawn.carried_item = item
                if passenger is not None:
                    spawn.passenger_of_block_data = passenger

                self.run_command("start", "Target One")
                spawn.unpack = metadata(spawn.unpack, *spawn_values)
                event = self.event(PacketSendEvent, self.viewer, packet_id=spawn.ID, payload=codec.encode(spawn))
                spawn.unpack = metadata(spawn.unpack, *hidden_spawn)
                self.assertEqual(event.payload, codec.encode(spawn))

                update = codec.packets[39](id=self.target.runtime_id, tick=113)
                update.packed_items = metadata(update.packed_items, *updated_values)
                event = self.event(PacketSendEvent, self.viewer, packet_id=update.ID, payload=codec.encode(update))
                update.packed_items = metadata(update.packed_items, *hidden_values)
                self.assertEqual(event.payload, codec.encode(update))

                self.run_command("stop")
                self.deferred.pop()()
                update.tick = 0
                update.packed_items = metadata(update.packed_items, visible_flags, *updated_values, always_show)
                self.viewer.send_packet.assert_called_once_with(update.ID, codec.encode(update))
                self.assertEqual(capture(self.viewer), self.original)

    @unittest.skipUnless(find_spec("bedrock_protocol") is not None, "Model masking requires the Bedrock protocol codec")
    def test_disagreeing_spawn_layouts_pass_through_on_an_unlisted_protocol(self):
        from bedrock_protocol import DataItemEntry, DataItemFloatPayload, PassengerOfBlockArguments, v712, v2225, v2259

        self.server.protocol_version = 2258
        self.plugin = self.enable_plugin()
        self.run_command("start", "Target One")
        for codec, passenger in (
            (v2225, v712.PassengerOfBlockArguments(rotation=12)),
            (v2259, PassengerOfBlockArguments(block_type=4, pack_uuid=uuid4())),
        ):
            with self.subTest(codec=codec.__name__):
                packet = codec.packets[12](uuid=self.target.unique_id, runtime_id=self.target.runtime_id)
                packet.passenger_of_block_data = passenger
                metadata = packet.unpack
                metadata.data = [DataItemEntry(id=38, payload=DataItemFloatPayload(value=1.25))]
                packet.unpack = metadata
                payload = codec.encode(packet)
                event = self.event(PacketSendEvent, self.viewer, packet_id=packet.ID, payload=payload)
                self.assertEqual(event.payload, payload)
        self.run_command("inventory")
        self.inventory.assert_called_once_with(self.viewer, self.target)
        self.run_command("stop")
        self.deferred.pop()()
        self.viewer.send_packet.assert_not_called()
        self.assertEqual(capture(self.viewer), self.original)

    @unittest.skipUnless(find_spec("bedrock_protocol") is not None, "Model masking requires the Bedrock protocol codec")
    def test_disagreeing_metadata_layouts_cannot_create_a_synthetic_baseline(self):
        from bedrock_protocol import DataItemEntry, DataItemFloatPayload, v1001, v2168

        self.server.protocol_version = 1600
        self.plugin = self.enable_plugin()
        self.run_command("start", "Target One")
        update = v1001.packets[39](id=self.target.runtime_id, tick=7)
        metadata = update.packed_items
        metadata.data = [DataItemEntry(id=38, payload=DataItemFloatPayload(value=1.25))]
        update.packed_items = metadata
        originals = v1001.encode(update), v2168.encode(update)
        self.assertNotEqual(*originals)
        for payload in originals:
            event = self.event(PacketSendEvent, self.viewer, packet_id=update.ID, payload=payload)
            self.assertEqual(event.payload, payload)
        self.run_command("stop")
        self.deferred.pop()()
        self.viewer.send_packet.assert_not_called()

    @unittest.skipUnless(sys.version_info >= (3, 12), "Model masking requires Python 3.12")
    def test_failed_model_release_retains_snapshot_and_recovers_on_retry(self):
        mask = self.enable_mask()
        self.run_command("start", "Target One")
        mask.release.side_effect = OSError("visibility packet failed")
        self.run_command("stop")
        self.assertEqual(capture(self.viewer), self.original)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.deferred.pop()()
        mask.release.side_effect = None
        self.run_command("stop")
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))

    def test_rejected_commands_leave_players_and_recovery_untouched(self):
        target_original = capture(self.target)
        console = Mock(spec=CommandSender)
        ordinary = self.player("Ordinary", self.viewer.location, allowed=False)
        ordinary_original = capture(ordinary)
        for sender, args, feedback in (
            (console, ("start", "Target One"), "Only players"),
            (ordinary, ("start", "Target One"), "permission"),
            (self.viewer, ("start", "viewer"), "yourself"),
            (self.viewer, ("start", "Missing User"), "No online player"),
            (self.viewer, ("inventory",), "Start spectating"),
        ):
            with self.subTest(args=args, feedback=feedback):
                self.run_command(*args, sender=sender)
                self.assertIn(feedback, sender.send_message.call_args.args[0])
        self.assertEqual(capture(self.viewer), self.original)
        self.assertEqual(capture(ordinary), ordinary_original)
        self.viewer.teleport.assert_not_called()
        ordinary.teleport.assert_not_called()
        self.assert_untouched(self.target, target_original)
        self.follow.assert_not_called()
        self.clear.assert_not_called()
        self.scheduler.run_task.assert_not_called()
        self.assertFalse(self.recovery.directory.exists())

    def test_two_admins_follow_independently_and_switch_preserves_first_state(self):
        other = self.player("Other Admin", Location(self.overworld, -5, 68, 4), GameMode.ADVENTURE)
        other_original = capture(other)
        alternate = self.player("Alternate", Location(self.nether, 260, 45, -88, pitch=15, yaw=-150))
        target_original, alternate_original = capture(self.target), capture(alternate)

        self.run_command("start", "Target", "One")
        self.run_command("start", '"Target One"', sender=other)
        self.assertEqual(self.viewer.game_mode, GameMode.SPECTATOR)
        self.assertEqual(other.game_mode, GameMode.SPECTATOR)
        self.scheduler.run_task.assert_called_once()

        self.run_command("start", "Alternate")
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.run_command("inventory")
        self.inventory.assert_called_once_with(self.viewer, alternate)
        self.follow.reset_mock()
        self.tick()
        self.assertCountEqual(
            [call.args for call in self.follow.call_args_list], [(self.viewer, alternate), (other, self.target)]
        )

        self.run_command("stop")
        self.assertEqual(capture(self.viewer), self.original)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.clear.assert_not_called()
        self.deferred.pop()()
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        self.clear.assert_called_once_with(self.viewer)
        self.task.cancel.assert_not_called()
        self.assertEqual(other.game_mode, GameMode.SPECTATOR)
        self.follow.reset_mock()
        self.tick()
        self.follow.assert_called_once_with(other, self.target)

        self.event(PlayerQuitEvent, self.target)
        self.assertEqual(capture(other), other_original)
        self.assertEqual(self.recovery.load(other.unique_id), other_original)
        self.deferred.pop()()
        self.assertIsNone(self.recovery.load(other.unique_id))
        self.clear.assert_called_with(other)
        self.task.cancel.assert_called_once()
        self.assert_untouched(self.target, target_original)
        self.assert_untouched(alternate, alternate_original)

    def test_viewer_quit_and_join_recovers_across_plugin_instances(self):
        self.player("Cross Dimension", Location(self.nether, 31, 55, -16))
        self.run_command("start", "Cross Dimension")
        self.event(PlayerQuitEvent, self.viewer)
        self.players.remove(self.viewer)
        self.task.cancel.assert_called_once()
        self.clear.assert_not_called()
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)

        self.plugin.on_disable()
        self.plugin = self.enable_plugin()
        rejoined = self.player(
            self.viewer.name,
            self.viewer.location,
            self.viewer.game_mode,
            player_id=self.viewer.unique_id,
        )
        rejoined.teleport.side_effect = lambda destination: True
        self.event(PlayerJoinEvent, rejoined)
        self.assertEqual(rejoined.game_mode, GameMode.SPECTATOR)
        self.assertEqual(self.recovery.load(rejoined.unique_id), self.original)
        rejoined.teleport.assert_called_once()

        # The dimension event precedes the new location becoming observable.
        self.event(PlayerDimensionChangeEvent, rejoined, to_dimension=self.overworld)
        self.assertEqual(len(self.deferred), 1)
        rejoined.location = rejoined.teleport.call_args.args[0]
        self.deferred.pop()()
        self.assertEqual(capture(rejoined), self.original)
        self.assertIsNone(self.recovery.load(rejoined.unique_id))
        rejoined.teleport.assert_called_once()
        self.clear.assert_not_called()
        self.assertIn("restored", rejoined.send_message.call_args.args[0])

    def test_rejoin_restores_recorded_mode_after_server_applies_default(self):
        self.assertEqual(self.viewer.game_mode, GameMode.CREATIVE)
        self.run_command("start", "Target One")
        self.event(PlayerQuitEvent, self.viewer)
        self.players.remove(self.viewer)
        rejoined = self.player(
            self.viewer.name,
            self.viewer.location,
            GameMode.SURVIVAL,
            player_id=self.viewer.unique_id,
        )

        self.event(PlayerJoinEvent, rejoined)

        self.assertEqual(capture(rejoined), self.original)
        self.assertIsNone(self.recovery.load(rejoined.unique_id))
        self.clear.assert_not_called()

    def test_snapshot_write_failure_prevents_game_mode_and_camera_changes(self):
        mode = PropertyMock(return_value=self.viewer.game_mode)
        with (
            patch.object(type(self.viewer), "game_mode", mode, create=True),
            patch.object(RecoveryStore, "save", side_effect=OSError("write failed")),
        ):
            self.run_command("start", "Target One")
        self.assertFalse(any(call.args for call in mode.call_args_list))
        self.assertEqual(capture(self.viewer), self.original)
        self.viewer.teleport.assert_not_called()
        self.follow.assert_not_called()
        self.clear.assert_not_called()
        self.scheduler.run_task.assert_not_called()
        self.assertIn("recovery state", self.viewer.send_message.call_args.args[0])

    def test_initial_camera_failure_restores_the_viewer_after_movement(self):
        def fail_after_movement(viewer, target):
            self.follow_target(viewer, target)
            raise RuntimeError("initial camera failed")

        target_original = capture(self.target)
        self.camera_applied = False
        self.follow.side_effect = fail_after_movement
        self.run_command("start", "Target One")
        self.assertEqual(capture(self.viewer), self.original)
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        self.clear.assert_not_called()
        self.scheduler.run_task.assert_not_called()
        self.assertIn("Could not start", self.viewer.send_message.call_args.args[0])
        self.assert_untouched(self.target, target_original)

    def test_camera_update_and_body_restore_failures_keep_snapshot_for_stop_retry(self):
        target_original = capture(self.target)
        self.run_command("start", "Target One")
        self.follow.side_effect = RuntimeError("follow failed")
        # An accepted teleport is insufficient until the original location is visible.
        teleport = self.viewer.teleport.side_effect
        self.viewer.teleport.side_effect = lambda destination: True
        self.tick()
        self.assertEqual(self.viewer.game_mode, GameMode.SPECTATOR)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.clear.assert_not_called()
        self.task.cancel.assert_called_once()
        self.assertIn("Recovery is pending", self.viewer.send_message.call_args.args[0])

        self.run_command("start", "Target One")
        self.assertEqual(self.follow.call_count, 2)
        self.viewer.teleport.side_effect = teleport
        self.run_command("stop")
        self.assertEqual(capture(self.viewer), self.original)
        self.clear.assert_not_called()
        self.deferred.pop()()
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        self.clear.assert_called_once_with(self.viewer)
        self.assert_untouched(self.target, target_original)

    def test_stop_waits_for_queued_outward_transfer_after_switch(self):
        alternate = self.player("Cross Dimension", Location(self.nether, 31, 55, -16))
        self.viewer.teleport.side_effect = lambda destination: True

        def queue_original_target(viewer, target):
            if target is alternate:
                viewer.teleport(target.location)

        self.follow.side_effect = queue_original_target
        self.pending_dimension.return_value = self.nether.name
        self.run_command("start", "Cross Dimension")
        self.run_command("start", "Target One")
        self.camera.assert_called_once()
        self.viewer.teleport.assert_called_once_with(alternate.location)

        self.run_command("stop")
        self.run_command("stop")
        self.assertEqual(self.viewer.game_mode, GameMode.SPECTATOR)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.assertEqual(len(self.deferred), 1)
        self.clear.assert_not_called()

        # The bounded check leaves recovery pending when the transfer has yet to apply.
        self.deferred.pop()()
        self.assertEqual(self.viewer.game_mode, GameMode.SPECTATOR)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.viewer.location = alternate.location
        self.event(PlayerDimensionChangeEvent, self.viewer, to_dimension=self.nether)
        self.deferred.pop()()
        return_destination = self.viewer.teleport.call_args.args[0]
        self.assertEqual(return_destination.dimension, self.overworld)
        self.assertEqual(self.viewer.game_mode, GameMode.SPECTATOR)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)

        self.event(PlayerDimensionChangeEvent, self.viewer, to_dimension=self.overworld)
        self.viewer.location = return_destination
        self.deferred.pop()()
        self.assertEqual(capture(self.viewer), self.original)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.clear.assert_not_called()
        self.deferred.pop()()
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        self.clear.assert_called_once_with(self.viewer)

    def test_target_quit_before_first_frame_allows_manual_recovery_after_timeout(self):
        alternate = self.player("Cross Dimension", Location(self.nether, 31, 55, -16))
        self.camera_applied = False
        self.viewer.teleport.side_effect = lambda destination: True
        self.pending_dimension.return_value = self.nether.name
        self.run_command("start", "Cross Dimension")
        self.event(PlayerQuitEvent, alternate)
        self.assertEqual(self.viewer.game_mode, GameMode.SPECTATOR)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.deferred.pop()()
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        self.run_command("stop")
        self.assertEqual(capture(self.viewer), self.original)
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        self.viewer.teleport.assert_called_once_with(alternate.location)
        self.clear.assert_not_called()

    def test_tick_preserves_an_external_game_mode_change(self):
        original_location = self.viewer.location
        self.run_command("start", "Target One")
        self.viewer.game_mode = GameMode.ADVENTURE
        self.tick()
        self.assertEqual(self.viewer.location, original_location)
        self.assertEqual(self.viewer.game_mode, GameMode.ADVENTURE)
        self.deferred.pop()()
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        self.clear.assert_called_once_with(self.viewer)

    def test_stop_queues_one_clear_after_body_restore_and_blocks_immediate_start(self):
        def verify_clear_order(viewer):
            self.assertEqual(capture(viewer), self.original)
            self.assertEqual(self.recovery.load(viewer.unique_id), self.original)

        self.clear.side_effect = verify_clear_order
        self.run_command("start", "Target One")
        self.viewer.send_message.reset_mock()
        self.run_command("stop")
        self.assertEqual(capture(self.viewer), self.original)
        self.assertEqual(self.scheduler.run_task.call_args.kwargs, {"delay": 2, "period": 0})
        self.clear.assert_not_called()
        self.viewer.send_message.assert_not_called()

        self.run_command("stop")
        self.assertEqual(len(self.deferred), 1)
        self.run_command("start", "Target One")
        self.assertIn("Camera recovery is finishing", self.viewer.send_message.call_args.args[0])
        self.follow.assert_called_once_with(self.viewer, self.target)

        finish = self.deferred.pop()
        finish()
        self.clear.assert_called_once_with(self.viewer)
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        self.run_command("start", "Target One")
        finish()
        self.clear.assert_called_once_with(self.viewer)
        self.assertEqual(self.viewer.game_mode, GameMode.SPECTATOR)

    def test_failed_delayed_clear_can_be_retried_after_body_recovery(self):
        self.clear.side_effect = RuntimeError("clear failed")
        self.run_command("start", "Target One")
        self.run_command("stop")
        self.deferred.pop()()
        self.assertEqual(capture(self.viewer), self.original)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), self.original)
        restored_teleports = self.viewer.teleport.call_count
        self.viewer.location = Location(self.overworld, 10, 75, -2)

        self.clear.side_effect = None
        self.run_command("stop")
        self.deferred.pop()()
        self.assertEqual(self.clear.call_count, 2)
        self.assertEqual(self.viewer.teleport.call_count, restored_teleports)
        self.assertEqual(self.viewer.location.x, 10)
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))

    def test_disable_finishes_pending_clear_without_waiting_for_callback(self):
        self.run_command("start", "Target One")
        self.run_command("stop")
        self.assertEqual(capture(self.viewer), self.original)
        finish = self.deferred.pop()
        self.plugin.on_disable()
        self.clear.assert_called_once_with(self.viewer)
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        finish()
        self.clear.assert_called_once_with(self.viewer)

    def test_rejoin_cancels_pending_clear_for_the_previous_connection(self):
        self.run_command("start", "Target One")
        self.run_command("stop")
        finish = self.deferred.pop()
        moved = Location(self.overworld, 15, 81, 9)
        self.viewer.location = moved
        self.event(PlayerQuitEvent, self.viewer)
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))
        self.players.remove(self.viewer)
        rejoined = self.player(
            self.viewer.name, self.viewer.location, self.viewer.game_mode, player_id=self.viewer.unique_id
        )
        self.event(PlayerJoinEvent, rejoined)
        finish()
        self.assertEqual(rejoined.location, moved)
        rejoined.teleport.assert_not_called()
        self.assertIsNone(self.recovery.load(rejoined.unique_id))
        self.clear.assert_not_called()

    def test_stop_releases_known_camera_when_snapshot_is_unreadable(self):
        self.run_command("start", "Target One")
        record = next(self.recovery.directory.glob("*.json"))
        record.write_text("{broken", encoding="utf-8")
        self.run_command("stop")
        self.deferred.pop()()
        self.clear.assert_called_once_with(self.viewer)
        self.assertEqual(record.read_text(encoding="utf-8"), "{broken")
        self.assertEqual(self.viewer.game_mode, GameMode.SPECTATOR)
        self.assertIn("Recovery is pending", self.viewer.send_message.call_args.args[0])

    def test_reload_retries_failed_disable_clear_on_same_connection(self):
        def fail_camera_clear(viewer):
            self.assertEqual(capture(viewer), self.original)
            raise RuntimeError("clear failed")

        self.run_command("start", "Target One")
        self.clear.side_effect = fail_camera_clear
        self.plugin.on_disable()
        self.assertEqual(capture(self.viewer), self.original)
        saved = self.recovery.load(self.viewer.unique_id)
        self.assertEqual(replace(saved, camera_retry=None), self.original)
        self.assertTrue(saved.camera_retry.body_restored)
        self.assertTrue(saved.camera_retry.needs_clear)
        self.clear.assert_called_once_with(self.viewer)
        self.task.cancel.assert_called_once()

        self.clear.side_effect = None
        self.viewer.location = moved = Location(self.overworld, 15, 81, 9)
        self.viewer.teleport.reset_mock()
        self.plugin = self.enable_plugin()
        self.clear.assert_called_once_with(self.viewer)
        self.assertEqual(self.recovery.load(self.viewer.unique_id), saved)
        self.deferred.pop()()
        self.assertEqual(self.clear.call_args_list, [call(self.viewer), call(self.viewer)])
        self.assertEqual(self.viewer.location, moved)
        self.viewer.teleport.assert_not_called()
        self.assertIsNone(self.recovery.load(self.viewer.unique_id))

    def test_reload_does_not_clear_camera_of_new_connection(self):
        self.run_command("start", "Target One")
        self.clear.side_effect = RuntimeError("clear failed")
        self.plugin.on_disable()
        self.clear.reset_mock(side_effect=True)
        self.players.remove(self.viewer)
        rejoined = self.player(
            self.viewer.name, Location(self.overworld, 15, 81, 9), GameMode.CREATIVE, player_id=self.viewer.unique_id
        )
        self.plugin = self.enable_plugin()
        self.assertEqual(self.deferred, [])
        self.clear.assert_not_called()
        rejoined.teleport.assert_not_called()
        self.assertIsNone(self.recovery.load(rejoined.unique_id))
