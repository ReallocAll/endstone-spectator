# Changelog

## 0.1.0

Initial release.

- Follow an online player's eye position and viewing direction from a vanilla Bedrock client, with independent sessions for multiple viewers.
- Inspect the target's inventory through private, read-only chat snapshots with item counts and enchantments.
- Return to the state saved before spectating, with recovery on reconnect when needed.
- Hide the target model for the active viewer on protocol 2225 when the compatible codec is available.
