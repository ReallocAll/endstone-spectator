from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, replace
from math import isclose, isfinite, remainder
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from endstone import Player
    from endstone.level import Location


@dataclass(frozen=True)
class CameraRetry:
    server_start_time: str
    runtime_id: int
    body_restored: bool
    needs_clear: bool

    def __post_init__(self) -> None:
        if not isinstance(self.server_start_time, str) or not self.server_start_time:
            raise ValueError("Invalid camera recovery server start time")
        if type(self.runtime_id) is not int or self.runtime_id < 0:
            raise ValueError("Invalid camera recovery runtime ID")
        if type(self.body_restored) is not bool or type(self.needs_clear) is not bool:
            raise ValueError("Invalid camera recovery state")


@dataclass(frozen=True)
class RecoverySnapshot:
    dimension: str
    x: float
    y: float
    z: float
    yaw: float
    pitch: float
    game_mode: str
    camera_retry: CameraRetry | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.dimension, str) or not self.dimension:
            raise ValueError("Invalid recovery dimension")
        if not isinstance(self.game_mode, str) or not self.game_mode:
            raise ValueError("Invalid recovery game mode")
        for number in (self.x, self.y, self.z, self.yaw, self.pitch):
            if type(number) not in (int, float) or not isfinite(number):
                raise ValueError("Invalid recovery position or rotation")

    def matches_location(self, location: Location) -> bool:
        return (
            location.dimension.name == self.dimension
            and isclose(location.x, self.x, rel_tol=0, abs_tol=0.001)
            and isclose(location.y, self.y, rel_tol=0, abs_tol=0.001)
            and isclose(location.z, self.z, rel_tol=0, abs_tol=0.001)
            and abs(remainder(location.yaw - self.yaw, 360)) <= 0.001
            and abs(location.pitch - self.pitch) <= 0.001
        )


def _sync_directory(directory: Path) -> None:
    if os.name == "posix":
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _ensure_directory(directory: Path) -> None:
    try:
        directory.mkdir()
    except FileExistsError:
        if not directory.is_dir():
            raise
        return
    except FileNotFoundError:
        _ensure_directory(directory.parent)
        directory.mkdir(exist_ok=True)
    _sync_directory(directory.parent)


class RecoveryStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, player_id: UUID) -> Path:
        return self.directory / f"{player_id}.json"

    def load(self, player_id: UUID) -> RecoverySnapshot | None:
        path = self._path(player_id)
        try:
            with path.open(encoding="utf-8") as stream:
                fields = json.load(stream)
            if not isinstance(fields, dict):
                raise ValueError("Recovery record must be an object")
            if fields.get("camera_retry") is not None:
                fields["camera_retry"] = CameraRetry(**fields["camera_retry"])
            return RecoverySnapshot(**fields)
        except FileNotFoundError:
            return None
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid recovery record at {path}") from exc

    def save(self, player_id: UUID, snapshot: RecoverySnapshot) -> RecoverySnapshot:
        """Publish the first complete snapshot and return the stored snapshot."""
        return self._write(player_id, snapshot, replace_existing=False)

    def record_camera_retry(self, player_id: UUID, retry: CameraRetry | None) -> None:
        """Record an unfinished cleanup without changing the original player state."""
        snapshot = self.load(player_id)
        if snapshot is not None and snapshot.camera_retry != retry:
            self._write(player_id, replace(snapshot, camera_retry=retry), replace_existing=True)

    def _write(self, player_id: UUID, snapshot: RecoverySnapshot, *, replace_existing: bool) -> RecoverySnapshot:
        _ensure_directory(self.directory)
        path = self._path(player_id)
        temporary_path = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.directory, suffix=".tmp", delete=False
            ) as stream:
                temporary_path = Path(stream.name)
                fields = asdict(snapshot)
                if snapshot.camera_retry is None:
                    del fields["camera_retry"]
                json.dump(fields, stream, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                if replace_existing:
                    os.replace(temporary_path, path)
                    temporary_path = None
                else:
                    # An existing record wins even if two saves reach publication together.
                    os.link(temporary_path, path)
            except FileExistsError:
                existing = self.load(player_id)
                if existing is None:
                    raise
                snapshot = existing
        finally:
            if temporary_path is not None:
                temporary_path.unlink()
        _sync_directory(self.directory)
        return snapshot

    def remove(self, player_id: UUID) -> None:
        try:
            self._path(player_id).unlink()
        except FileNotFoundError:
            return
        _sync_directory(self.directory)


def capture(player: Player) -> RecoverySnapshot:
    location = player.location
    return RecoverySnapshot(
        dimension=location.dimension.name,
        x=location.x,
        y=location.y,
        z=location.z,
        yaw=location.yaw,
        pitch=location.pitch,
        game_mode=player.game_mode.name,
    )


def restore_body(player: Player, snapshot: RecoverySnapshot) -> bool:
    """Restore and verify the body. A queued or cancelled teleport can require a retry."""
    from endstone import GameMode
    from endstone.level import Location

    mode = GameMode[snapshot.game_mode]
    if not snapshot.matches_location(player.location):
        dimension = player.level.get_dimension(snapshot.dimension)
        if dimension is None:
            return False
        destination = Location(
            dimension, snapshot.x, snapshot.y, snapshot.z, pitch=snapshot.pitch, yaw=snapshot.yaw
        )
        if not player.teleport(destination) or not snapshot.matches_location(player.location):
            return False

    if player.game_mode != mode:
        player.game_mode = mode
    return player.game_mode == mode and snapshot.matches_location(player.location)
