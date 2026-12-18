# Endstone Spectator

Endstone Spectator gives server operators a first-person view of an online player in a vanilla Minecraft Bedrock client. The camera follows the player's eye position and viewing direction. Operators can also request a private, read-only inventory snapshot in chat.

[简体中文](docs/usage.zh-CN.md)

## Installation

Requires Endstone 0.11 and a server that allows the vanilla `/camera` command.

1. Download `endstone_spectator-*.whl` from [GitHub Releases](https://github.com/ReallocAll/endstone-spectator/releases/latest).
2. Stop Endstone, remove any older Spectator wheel from `bedrock_server/plugins/`, and place the downloaded wheel in that directory.
3. Start Endstone and run `plugins` in the server console to check that `spectator` loaded.

Model hiding applies to the target's model and overhead nametag for the active viewer only. Switching targets or stopping restores the previous target's model and latest server-provided nametag for that viewer. This feature uses the packet layout selected for your server from `bedrock-protocol` 0.5.0 or newer. Endstone installs the dependency on CPython 3.12 or later on x86-64 Windows and Linux. Camera following and inventory snapshots also work with model hiding disabled.

Windows packet checks for this release covered camera following, model hiding, and nametag restoration on Endstone 0.11.14 with Bedrock Dedicated Server 1.26.52.3 (protocol 2193). Earlier checks used Endstone 0.11.16 with Bedrock Dedicated Server 1.26.65.1 (protocol 2225). Model hiding selects the exact codec when available, or the nearest lower protocol otherwise. Update the codec library for new server releases. [Manual validation](docs/manual-validation.md)

## Quick start

Run these commands in your Bedrock client. The `spectator.command.use` permission is granted to operators by default.

```text
/spectate start "Alex Smith"
/spectate inventory
/spectate stop
```

- `start` follows a player by their full online name. Use it again to switch targets.
- `inventory` sends you the current hotbar, hands, armor, and backpack, including item counts and enchantments. Run it again for a fresh snapshot.
- `stop` returns you to the dimension, position, orientation, and game mode saved before you started. If recovery is pending, try `/spectate stop` again or reconnect.

## Documentation

- [Manual validation](docs/manual-validation.md)
- [Contributing](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)

## License

Licensed under the [MIT License](LICENSE).
