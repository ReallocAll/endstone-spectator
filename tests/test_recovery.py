import sys
import unittest
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import PropertyMock, patch
from uuid import uuid4

from endstone_spectator.recovery import CameraRetry, RecoverySnapshot, RecoveryStore, capture, restore_body


class GameMode(Enum):
    CREATIVE = 1
    SPECTATOR = 3


@dataclass
class Dimension:
    name: str


@dataclass
class Location:
    dimension: Dimension
    x: float
    y: float
    z: float
    pitch: float = 0
    yaw: float = 0


class Player:
    def __init__(self, original: Location):
        self.original = original
        self.location = original
        self.game_mode = GameMode.CREATIVE
        self.level = self
        self.teleports = []

    def get_dimension(self, name):
        return self.original.dimension if name == self.original.dimension.name else None

    def teleport(self, destination):
        # Model the API accepting a request before the world state changes.
        self.teleports.append(destination)
        return True


class RecoveryStoreTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "plugin" / "recovery"
        self.store = RecoveryStore(self.path)
        self.snapshot = RecoverySnapshot("Overworld", 1.5, 64.2, -4.7, 121.25, -20.5, "CREATIVE")

    def test_first_snapshot_survives_later_save_and_other_players(self):
        player_id, other_id = uuid4(), uuid4()
        later = replace(self.snapshot, x=200, dimension="Nether")
        self.assertIsNone(self.store.load(player_id))
        self.assertEqual(self.store.save(player_id, self.snapshot), self.snapshot)
        self.assertEqual(self.store.save(player_id, later), self.snapshot)
        self.assertEqual(self.store.save(other_id, later), later)

        reopened = RecoveryStore(self.path)
        self.assertEqual(reopened.load(player_id), self.snapshot)
        reopened.remove(player_id)
        reopened.remove(player_id)
        self.assertIsNone(reopened.load(player_id))
        self.assertEqual(reopened.load(other_id), later)

    def test_failed_publication_leaves_no_record_or_partial_file(self):
        player_id = uuid4()
        with patch("endstone_spectator.recovery.os.link", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                self.store.save(player_id, self.snapshot)
        self.assertIsNone(self.store.load(player_id))
        self.assertEqual(list(self.path.iterdir()), [])

    def test_camera_retry_preserves_first_snapshot_and_can_be_removed(self):
        player_id = uuid4()
        self.store.save(player_id, self.snapshot)
        retry = CameraRetry("2026-12-01T00:00:00", 21, body_restored=True, needs_clear=True)
        self.store.record_camera_retry(player_id, retry)
        reopened = RecoveryStore(self.path)
        self.assertEqual(reopened.load(player_id), replace(self.snapshot, camera_retry=retry))
        reopened.record_camera_retry(player_id, None)
        self.assertEqual(reopened.load(player_id), self.snapshot)

    def test_corrupt_record_is_preserved(self):
        player_id = uuid4()
        self.path.mkdir(parents=True)
        record = self.path / f"{player_id}.json"
        record.write_text('{"dimension":', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid recovery record"):
            self.store.save(player_id, self.snapshot)
        self.assertEqual(record.read_text(encoding="utf-8"), '{"dimension":')


class RestoreBodyTest(unittest.TestCase):
    def setUp(self):
        endstone = ModuleType("endstone")
        endstone.GameMode = GameMode
        level = ModuleType("endstone.level")
        level.Location = Location
        modules = patch.dict(sys.modules, {"endstone": endstone, "endstone.level": level})
        modules.start()
        self.addCleanup(modules.stop)
        self.original = Location(Dimension("Overworld"), -3.5, 67.0, 0.1, -20, 120)
        self.player = Player(self.original)
        self.snapshot = capture(self.player)
        self.player.location = Location(Dimension("Nether"), 100, 10, 3)
        self.player.game_mode = GameMode.SPECTATOR

    def test_deferred_teleport_and_wrapped_yaw(self):
        self.player.location = replace(self.original, dimension=Dimension("Nether"))
        self.assertFalse(restore_body(self.player, self.snapshot))
        self.assertEqual(self.player.teleports, [self.original])
        self.assertEqual(self.player.game_mode, GameMode.SPECTATOR)

        self.player.location = replace(self.original, yaw=-240)
        self.assertTrue(restore_body(self.player, self.snapshot))
        self.assertEqual(self.player.teleports, [self.original])
        self.assertEqual(self.player.game_mode, GameMode.CREATIVE)

    def test_wrong_destination_keeps_spectator_mode(self):
        self.player.location = replace(self.original, y=self.original.y + 1)
        self.assertFalse(restore_body(self.player, self.snapshot))
        self.assertEqual(self.player.game_mode, GameMode.SPECTATOR)

    def test_rejected_teleport_keeps_spectator_mode(self):
        with patch.object(self.player, "teleport", return_value=False):
            self.assertFalse(restore_body(self.player, self.snapshot))
        self.assertEqual(self.player.game_mode, GameMode.SPECTATOR)

    def test_unapplied_game_mode_keeps_restore_incomplete(self):
        self.player.location = self.original
        setter = PropertyMock(return_value=GameMode.SPECTATOR)
        with patch.object(Player, "game_mode", setter, create=True):
            self.assertFalse(restore_body(self.player, self.snapshot))
        setter.assert_any_call(GameMode.CREATIVE)
