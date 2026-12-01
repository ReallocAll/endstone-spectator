from __future__ import annotations

import json
from math import dist, isfinite
from time import monotonic
from typing import TYPE_CHECKING

from endstone.command import CommandSenderWrapper
from endstone.level import Location

if TYPE_CHECKING:
    from endstone import Player
    from endstone.lang import Translatable


_ANCHOR_RADIUS = 32
_TELEPORT_TIMEOUT = 5.0


def _player_selector(player: Player) -> str:
    name = player.name
    # Endstone's command dispatcher compresses consecutive ASCII spaces.
    if not name or not name.isprintable() or "  " in name:
        raise ValueError("The player name cannot be represented in a camera command")
    return f"@a[name={json.dumps(name, ensure_ascii=False)}]"


def _dispatch(viewer: Player, command: str) -> None:
    server = viewer.server
    errors: list[str | Translatable] = []
    sender = CommandSenderWrapper(server.command_sender, on_error=errors.append)
    success = server.dispatch_command(sender, command)
    if errors:
        error = errors[0]
        detail = error if isinstance(error, str) else error.text
        raise RuntimeError(f"Spectator camera command failed: {detail}")
    if not success:
        raise RuntimeError("The server rejected the spectator camera command")


def clear_camera(viewer: Player) -> None:
    _dispatch(viewer, f"camera {_player_selector(viewer)} clear")


def _nearby(body: Location, destination: Location) -> bool:
    return body.dimension.name == destination.dimension.name and dist(
        (body.x, body.y, body.z), (destination.x, destination.y, destination.z)
    ) <= _ANCHOR_RADIUS


class Camera:
    def __init__(self) -> None:
        self.applied = False
        self._pending: tuple[Location, float, bool] | None = None

    def pending_dimension(self, viewer: Player) -> str | None:
        if self._pending is None:
            return None
        destination, _, cross_dimension = self._pending
        if cross_dimension and viewer.location.dimension.name != destination.dimension.name:
            return destination.dimension.name
        return None

    def follow(self, viewer: Player, target: Player) -> None:
        if not target.is_valid or target.is_dead:
            raise RuntimeError("The spectator target is unavailable")
        target_location = target.location
        coordinates = (target_location.x, target_location.y, target_location.z)
        pitch, yaw = target_location.pitch, target_location.yaw
        if not all(isfinite(value) for value in (*coordinates, pitch, yaw)):
            raise RuntimeError("The spectator target has an invalid location")
        viewer_selector, target_selector = _player_selector(viewer), _player_selector(target)
        if not self._anchor(viewer, target_location):
            return

        # Resolve the eyes on every update, including pose changes at a fixed location.
        _dispatch(
            viewer,
            f"execute as {target_selector} at @s anchored eyes positioned ^ ^ ^ "
            f"run camera {viewer_selector} set minecraft:free pos ~ ~ ~ rot {pitch:.6f} {yaw:.6f}",
        )
        self.applied = True

    def _anchor(self, viewer: Player, target_location: Location) -> bool:
        body = viewer.location
        if self._pending is not None:
            requested, deadline, _ = self._pending
            if not _nearby(body, requested):
                if monotonic() >= deadline:
                    raise RuntimeError("The spectator body did not reach the requested location")
                return False
            self._pending = None

        if _nearby(body, target_location):
            return True

        destination = Location(
            target_location.dimension,
            target_location.x,
            target_location.y,
            target_location.z,
            pitch=target_location.pitch,
            yaw=target_location.yaw,
        )
        cross_dimension = body.dimension.name != destination.dimension.name
        if not viewer.teleport(destination):
            raise RuntimeError("The server rejected the spectator body teleport")
        if _nearby(viewer.location, destination):
            return True

        # A successful teleport call can queue a dimension transition.
        self._pending = (destination, monotonic() + _TELEPORT_TIMEOUT, cross_dimension)
        return False
