"""Run a repeatable Endpilot target on the isolated Windows lab."""

import argparse
import asyncio

from endpilot import Bot


async def demonstrate(target):
    for pitch, yaw in ((0, 100), (-60, 100), (60, -100), (0, 0)):
        await target.set_rotation_and_wait(pitch, yaw)
        await asyncio.sleep(3)

    await target.walk_forward(8)
    await target.set_sneaking(True)
    try:
        await asyncio.sleep(4)
    finally:
        await target.set_sneaking(False)
    await target.walk_backward(8)


async def run(address):
    target = Bot("SP Demo", protocol=2225, auto_respawn=True)
    await target.join_address(address, load_announced_terrain=True)
    try:
        spectator_joined = asyncio.Event()

        def on_player_changed(player):
            if getattr(player.game_mode, "name", None) == "SPECTATOR":
                spectator_joined.set()

        async def replay_on_spectator():
            while True:
                await spectator_joined.wait()
                spectator_joined.clear()
                await demonstrate(target)

        target.subscribe_player_changes(on_player_changed)
        print(f"SP Demo ready on {address} (protocol {target.protocol.number})", flush=True)
        replay = asyncio.create_task(replay_on_spectator())
        disconnected = asyncio.create_task(target.wait_for_session_end(timeout=None))
        try:
            done, _ = await asyncio.wait((replay, disconnected), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            replay.cancel()
            disconnected.cancel()
            await asyncio.gather(replay, disconnected, return_exceptions=True)
    finally:
        await target.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", default="http://127.0.0.1:24639")
    asyncio.run(run(parser.parse_args().address))
