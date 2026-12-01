from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from sys import version_info
from typing import TYPE_CHECKING
from uuid import UUID

from endstone import GameMode, Player
from endstone.command import Command, CommandSender
from endstone.event import (
    EventPriority,
    PacketSendEvent,
    PlayerDimensionChangeEvent,
    PlayerJoinEvent,
    PlayerQuitEvent,
    event_handler,
)
from endstone.plugin import Plugin
from endstone.scheduler import Task

from .camera import Camera, clear_camera
from .inventory import send_inventory
from .recovery import CameraRetry, RecoverySnapshot, RecoveryStore, capture, restore_body

if TYPE_CHECKING:
    from .model_mask import ModelMask


_COMMAND = "spectate"
_PERMISSION = "spectator.command.use"
_USAGE = f"/{_COMMAND} start <player> | /{_COMMAND} inventory | /{_COMMAND} stop"
_RESTORE_PENDING = f"Recovery is pending. Use /{_COMMAND} stop to retry or reconnect."
_CAMERA_FINISHING = "Camera recovery is finishing. Try again in a moment."
_CAMERA_CLEAR_DELAY_TICKS = 2
_TRANSFER_TIMEOUT_TICKS = 100
_MODEL_MASK_PROTOCOL = 2225


@dataclass(frozen=True)
class _Session:
    target_id: UUID
    camera: Camera


@dataclass(frozen=True)
class _DimensionRecovery:
    dimension: str
    awaiting_outward_transfer: bool = False
    preserve_game_mode: bool = False


@dataclass
class _CameraRecovery:
    runtime_id: int
    body_restored: bool = False
    clear_scheduled: bool = False
    needs_clear: bool = True


class SpectatorPlugin(Plugin):
    api_version = "0.11"
    description = "Follow an online player and inspect their inventory privately."
    commands = {
        _COMMAND: {
            "description": description,
            "usages": [
                f"/{_COMMAND}",
                f"/{_COMMAND} start <player: message>",
                f"/{_COMMAND} inventory",
                f"/{_COMMAND} stop",
            ],
            "permissions": [_PERMISSION],
        },
    }
    permissions = {
        _PERMISSION: {
            "description": "Use administrator spectator commands.",
            "default": "op",
        },
    }

    def on_enable(self) -> None:
        self._sessions: dict[UUID, _Session] = {}
        self._dimension_recoveries: dict[UUID, _DimensionRecovery] = {}
        self._camera_recoveries: dict[UUID, _CameraRecovery] = {}
        self._tick_task: Task | None = None
        self._recovery = RecoveryStore(Path(self.data_folder) / "recovery")
        self._model_mask: ModelMask | None = None
        self.register_events(self)
        if self.server.protocol_version == _MODEL_MASK_PROTOCOL:
            self._enable_model_mask()
        self._restore_online()

    def _enable_model_mask(self) -> None:
        if version_info < (3, 12):
            self.logger.warning("Spectator model masking requires Python 3.12 or later.")
            return
        try:
            from .model_mask import ModelMask

            mask = ModelMask()
        except (ImportError, AttributeError) as exc:
            self.logger.warning(f"Spectator model masking is unavailable: {exc}")
            return
        self.server.plugin_manager.register_event(
            getattr(PacketSendEvent, "NAME", PacketSendEvent.__name__),
            mask.outgoing,
            EventPriority.HIGHEST,
            self,
            ignore_cancelled=True,
        )
        self._model_mask = mask

    def on_disable(self) -> None:
        sessions = self._sessions
        self._sessions = {}
        self._cancel_idle_tick()
        self._restore_online(sessions, defer=False)
        for viewer_id, camera in self._camera_recoveries.items():
            try:
                retry = None
                if camera.needs_clear or camera.body_restored:
                    retry = CameraRetry(
                        self.server.start_time.isoformat(), camera.runtime_id, camera.body_restored, camera.needs_clear
                    )
                self._recovery.record_camera_retry(viewer_id, retry)
            except Exception as exc:
                self.logger.warning(f"Could not save spectator camera recovery for {viewer_id}: {exc}")
        self._dimension_recoveries.clear()
        self._camera_recoveries.clear()

    def on_command(self, sender: CommandSender, command: Command, args: list[str]) -> bool:
        if command.name != _COMMAND:
            return False
        if not isinstance(sender, Player):
            sender.send_message("Only players can use spectator commands.")
            return True
        if not sender.has_permission(_PERMISSION):
            sender.send_message("You do not have permission to use spectator commands.")
            return True

        match args:
            case ["start", *name_parts] if name_parts:
                name = " ".join(name_parts).strip()
                if len(name) >= 2 and name[0] == name[-1] == '"':
                    name = name[1:-1]
                if name:
                    self._start(sender, name)
                else:
                    sender.send_message(_USAGE)
            case ["inventory"]:
                self._show_inventory(sender)
            case ["stop"]:
                self._stop(sender)
            case _:
                sender.send_message(_USAGE)
        return True

    @event_handler
    def on_player_join(self, event: PlayerJoinEvent) -> None:
        viewer = event.player
        # A new connection has no camera left over from the previous client.
        self._dimension_recoveries.pop(viewer.unique_id, None)
        if self._forget_camera_recovery(viewer.unique_id):
            return
        restored = self._restore_pending(viewer, fresh_connection=True)
        if restored is not None:
            viewer.send_message("Spectator state restored." if restored else _RESTORE_PENDING)

    @event_handler
    def on_player_quit(self, event: PlayerQuitEvent) -> None:
        player = event.player
        player_id = player.unique_id
        if self._model_mask is not None:
            try:
                self._model_mask.forget(player)
            except Exception as exc:
                self.logger.warning(f"Could not forget spectator model state for {player_id}: {exc}")
        self._dimension_recoveries.pop(player_id, None)
        self._forget_camera_recovery(player_id)
        self._sessions.pop(player_id, None)
        for viewer_id, session in tuple(self._sessions.items()):
            if session.target_id != player_id:
                continue
            try:
                viewer = self.server.get_player(viewer_id)
                if viewer is None:
                    self._sessions.pop(viewer_id, None)
                else:
                    self._stop(viewer, "The target left. Spectating ended.")
            except Exception as exc:
                self.logger.warning(f"Could not end spectator session for {viewer_id}: {exc}")
        self._cancel_idle_tick()

    def _forget_camera_recovery(self, viewer_id: UUID) -> bool:
        camera = self._camera_recoveries.pop(viewer_id, None)
        if camera is None or not camera.body_restored:
            return False
        # Camera and mask state belong to the disconnected client. Its body was already restored.
        try:
            self._recovery.remove(viewer_id)
        except OSError as exc:
            self.logger.warning(f"Could not retire completed spectator recovery for {viewer_id}: {exc}")
        return True

    @event_handler
    def on_player_dimension_change(self, event: PlayerDimensionChangeEvent) -> None:
        viewer_id = event.player.unique_id
        pending = self._dimension_recoveries.get(viewer_id)
        if pending is None or event.to_dimension.name != pending.dimension:
            return

        # The transition event can run before the new body location settles.
        self.server.scheduler.run_task(
            self, lambda: self._finish_dimension_recovery(viewer_id, pending), delay=1, period=0
        )

    def _finish_dimension_recovery(
        self, viewer_id: UUID, pending: _DimensionRecovery, *, expired: bool = False
    ) -> None:
        if self._dimension_recoveries.get(viewer_id) is not pending or viewer_id in self._sessions:
            return
        viewer = self.server.get_player(viewer_id)
        if viewer is None:
            self._dimension_recoveries.pop(viewer_id, None)
            return
        if viewer.location.dimension.name == pending.dimension:
            if self._restore_pending(viewer):
                viewer.send_message("Spectator state restored.")
        elif expired:
            # Keep the snapshot and allow another explicit stop after the wait.
            self._dimension_recoveries[viewer_id] = replace(pending, awaiting_outward_transfer=False)

    def _start(self, viewer: Player, name: str) -> None:
        target = self.server.get_player(name)
        if target is None:
            viewer.send_message("No online player has that name.")
            return
        viewer_id = viewer.unique_id
        target_id = target.unique_id
        if target_id == viewer_id:
            viewer.send_message("You cannot spectate yourself.")
            return

        session = self._sessions.get(viewer_id)
        if session is None:
            try:
                if self._recovery.load(viewer_id) is not None:
                    viewer.send_message(self._pending_message(viewer_id))
                    return
                self._recovery.save(viewer_id, capture(viewer))
            except Exception as exc:
                self.logger.warning(f"Could not save spectator state for {viewer_id}: {exc}")
                viewer.send_message("Could not save your recovery state. Spectating did not start.")
                return

        try:
            if session is None:
                viewer.game_mode = GameMode.SPECTATOR
            if viewer.game_mode != GameMode.SPECTATOR:
                raise RuntimeError("The player is not in spectator mode")

            camera = Camera() if session is None else session.camera
            self._sessions[viewer_id] = _Session(target_id, camera)
            if self._model_mask is not None:
                self._model_mask.follow(viewer, target)
            camera.follow(viewer, target)
            if self._tick_task is None:
                task = self.server.scheduler.run_task(self, self._tick, delay=1, period=1)
                if task is None:
                    raise RuntimeError("The server rejected the spectator task")
                self._tick_task = task
        except Exception as exc:
            self.logger.warning(f"Could not start spectator camera for {viewer_id}: {exc}")
            self._stop(viewer, "Could not start the spectator camera.")
            return

        viewer.send_message(f"Spectating {target.name}.")

    def _show_inventory(self, viewer: Player) -> None:
        session = self._sessions.get(viewer.unique_id)
        if session is None:
            viewer.send_message("Start spectating a player first.")
            return
        target = self.server.get_player(session.target_id)
        if target is None:
            self._stop(viewer, "The target left. Spectating ended.")
            return
        try:
            send_inventory(viewer, target)
        except Exception as exc:
            self.logger.warning(f"Could not read inventory for spectator {viewer.unique_id}: {exc}")
            viewer.send_message("Could not read the target's inventory.")

    def _tick(self) -> None:
        for viewer_id, session in tuple(self._sessions.items()):
            try:
                self._tick_session(viewer_id, session)
            except Exception as exc:
                self.logger.warning(f"Could not update spectator session for {viewer_id}: {exc}")
        self._cancel_idle_tick()

    def _tick_session(self, viewer_id: UUID, session: _Session) -> None:
        viewer = self.server.get_player(viewer_id)
        if viewer is None:
            self._sessions.pop(viewer_id, None)
            return
        try:
            if not viewer.has_permission(_PERMISSION):
                reason = "Spectating ended because your permission changed."
            elif viewer.game_mode != GameMode.SPECTATOR:
                reason = "Spectating ended because your game mode changed."
            else:
                target = self.server.get_player(session.target_id)
                if target is not None:
                    session.camera.follow(viewer, target)
                    return
                reason = "The target left. Spectating ended."
        except Exception as exc:
            self.logger.warning(f"Spectator camera failed for {viewer_id}: {exc}")
            reason = "Spectating ended because the camera failed."

        self._stop(viewer, reason)

    def _stop(self, viewer: Player, message: str | None = None) -> None:
        session = self._sessions.pop(viewer.unique_id, None)
        self._cancel_idle_tick()
        restored = self._restore_pending(viewer, session=session)
        if restored:
            viewer.send_message(message or "Spectating ended.")
        elif restored is False:
            pending = self._pending_message(viewer.unique_id)
            if message is not None:
                viewer.send_message(f"{message} {pending}")
            elif pending != _CAMERA_FINISHING:
                viewer.send_message(pending)
        else:
            viewer.send_message("You are not spectating anyone.")

    def _pending_message(self, viewer_id: UUID) -> str:
        recovery = self._camera_recoveries.get(viewer_id)
        return _CAMERA_FINISHING if recovery is not None and recovery.clear_scheduled else _RESTORE_PENDING

    def _cancel_idle_tick(self) -> None:
        if not self._sessions and self._tick_task is not None:
            self._tick_task.cancel()
            self._tick_task = None

    def _restore_online(
        self, sessions: Mapping[UUID, _Session] | None = None, *, defer: bool = True
    ) -> None:
        for viewer in self.server.online_players:
            viewer_id = viewer.unique_id
            try:
                self._restore_pending(
                    viewer,
                    session=sessions.get(viewer_id) if sessions is not None else None,
                    defer=defer,
                )
            except Exception as exc:
                self.logger.warning(f"Could not recover spectator {viewer_id}: {exc}")

    def _restore_pending(
        self,
        viewer: Player,
        *,
        session: _Session | None = None,
        defer: bool = True,
        fresh_connection: bool = False,
    ) -> bool | None:
        viewer_id = viewer.unique_id
        camera = self._camera_recoveries.get(viewer_id)
        if session is not None and session.camera.applied:
            camera = self._camera_recoveries[viewer_id] = _CameraRecovery(viewer.runtime_id)
        if camera is not None:
            if camera.runtime_id != viewer.runtime_id:
                if self._forget_camera_recovery(viewer_id):
                    return None
                camera = None
            elif defer and camera.clear_scheduled:
                return False

        previous = self._dimension_recoveries.pop(viewer_id, None)

        read_failed = False
        try:
            snapshot = self._recovery.load(viewer_id)
        except Exception as exc:
            self.logger.warning(f"Could not read spectator recovery for {viewer_id}: {exc}")
            read_failed = True
            snapshot = None

        if snapshot is not None and snapshot.camera_retry is not None and camera is None:
            retry = snapshot.camera_retry
            if (
                not fresh_connection
                and retry.runtime_id == viewer.runtime_id
                and retry.server_start_time == self.server.start_time.isoformat()
            ):
                camera = self._camera_recoveries[viewer_id] = _CameraRecovery(
                    retry.runtime_id, body_restored=retry.body_restored, needs_clear=retry.needs_clear
                )
            elif retry.body_restored:
                return self._complete_recovery(viewer, None, remove_snapshot=True)
            elif fresh_connection:
                try:
                    self._recovery.record_camera_retry(viewer_id, None)
                except OSError as exc:
                    self.logger.warning(f"Could not retire old spectator camera recovery for {viewer_id}: {exc}")

        if snapshot is None and session is None and camera is None:
            return False if read_failed else None

        model_restored = True
        if self._model_mask is not None:
            try:
                self._model_mask.release(viewer)
            except Exception as exc:
                self.logger.warning(f"Could not restore spectator model visibility for {viewer_id}: {exc}")
                model_restored = False

        if snapshot is None and not read_failed:
            self.logger.warning(f"Missing spectator recovery for {viewer_id}")

        try:
            if snapshot is not None and (camera is None or not camera.body_restored):
                if not self._restore_body(viewer, snapshot, session, previous, defer=defer):
                    if not defer:
                        self._complete_recovery(viewer, camera, remove_snapshot=False)
                    return False
                if camera is not None:
                    camera.body_restored = True

            remove_snapshot = snapshot is not None and model_restored
            if camera is not None and camera.needs_clear and defer:
                task = self.server.scheduler.run_task(
                    self,
                    lambda: self._finish_camera_recovery(viewer_id, camera, remove_snapshot),
                    delay=_CAMERA_CLEAR_DELAY_TICKS,
                    period=0,
                )
                if task is None:
                    raise RuntimeError("The server rejected the camera recovery task")
                camera.clear_scheduled = True
                return False
            return self._complete_recovery(viewer, camera, remove_snapshot)
        except Exception as exc:
            self.logger.warning(f"Could not finish spectator recovery for {viewer_id}: {exc}")
            if not defer:
                self._complete_recovery(viewer, camera, remove_snapshot=False)
            return False

    def _restore_body(
        self,
        viewer: Player,
        snapshot: RecoverySnapshot,
        session: _Session | None,
        previous: _DimensionRecovery | None,
        *,
        defer: bool,
    ) -> bool:
        viewer_id = viewer.unique_id
        mode = viewer.game_mode
        preserve_game_mode = (
            previous is not None and previous.preserve_game_mode
        ) or (
            session is not None and mode != GameMode.SPECTATOR
        )
        outward = session.camera.pending_dimension(viewer) if session is not None else None
        if previous is not None and previous.awaiting_outward_transfer:
            outward = previous.dimension
        if outward is not None and viewer.location.dimension.name != outward:
            if defer:
                pending = _DimensionRecovery(
                    outward,
                    awaiting_outward_transfer=True,
                    preserve_game_mode=preserve_game_mode,
                )
                if previous is not None and pending == previous:
                    self._dimension_recoveries[viewer_id] = previous
                else:
                    self._dimension_recoveries[viewer_id] = pending
                    self.server.scheduler.run_task(
                        self,
                        lambda: self._finish_dimension_recovery(viewer_id, pending, expired=True),
                        delay=_TRANSFER_TIMEOUT_TICKS,
                        period=0,
                    )
            return False

        if preserve_game_mode:
            # Another actor can take over game mode while the camera is active.
            snapshot = replace(snapshot, game_mode=mode.name)
        if restore_body(viewer, snapshot):
            return True
        if defer and viewer.location.dimension.name != snapshot.dimension:
            self._dimension_recoveries[viewer_id] = _DimensionRecovery(
                snapshot.dimension, preserve_game_mode=preserve_game_mode
            )
        self.logger.warning(f"Spectator body restoration is pending for {viewer_id}")
        return False

    def _finish_camera_recovery(
        self, viewer_id: UUID, camera: _CameraRecovery, remove_snapshot: bool
    ) -> None:
        if self._camera_recoveries.get(viewer_id) is not camera or viewer_id in self._sessions:
            return
        viewer = self.server.get_player(viewer_id)
        if viewer is None or viewer.runtime_id != camera.runtime_id:
            self._forget_camera_recovery(viewer_id)
            return
        camera.clear_scheduled = False
        restored = self._complete_recovery(viewer, camera, remove_snapshot)
        viewer.send_message("Spectator state restored." if restored else _RESTORE_PENDING)

    def _complete_recovery(self, viewer: Player, camera: _CameraRecovery | None, remove_snapshot: bool) -> bool:
        viewer_id = viewer.unique_id
        try:
            if camera is not None and camera.needs_clear:
                clear_camera(viewer)
                camera.needs_clear = False
            if not remove_snapshot:
                return False
            self._recovery.remove(viewer_id)
            self._camera_recoveries.pop(viewer_id, None)
            return True
        except Exception as exc:
            self.logger.warning(f"Could not finish spectator recovery for {viewer_id}: {exc}")
            return False
