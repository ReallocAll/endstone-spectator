# Manual validation

Use a disposable Endstone server and two vanilla Bedrock clients for the viewer and target. Install the wheel, enable camera commands, and check that `plugins` lists `spectator`. Give the viewer `spectator.command.use` and leave the target at ordinary player permissions. A third client can check visibility or join as a second viewer.

## Client checks

1. Record the viewer's position, dimension, orientation, and game mode. Verify that an ordinary player cannot start a session. As the viewer, follow an online target by full name, including a name with spaces. Try your own name and an offline name to check rejection.
2. Have the target stand still, turn left and right, and look straight up and down. Compare landmarks and the horizon on both screens. Repeat while climbing stairs, sneaking, swimming, and standing against a wall. Check eye height, motion, and any model or armor obstruction.
3. Teleport the target far away and then to another dimension. Confirm that the viewer sees the new terrain and that the target retains control of their own view. Check what the target and a third client see of the viewer's model, player list entry, and locator bar marker.
4. Give the target an enchanted item, armor, and an offhand item. Run `/spectate inventory`, move the enchanted item, change the selected hotbar slot, and run it again. Compare the two snapshots with the target's inventory. Check that the target receives no snapshot and that both players' inventories remain intact.
5. With model hiding enabled, check that only the viewer loses sight of the target model. Switch targets and confirm the previous model reappears. Run `/spectate stop` once, wait for recovery, and verify the saved dimension, position, orientation, and mode. Move and turn to confirm the camera follows the viewer again. Repeat after the viewer's body has followed a distant target.
6. Repeat with two viewers, a target disconnect, a viewer reconnect, a plugin reload, and a normal server shutdown followed by restart. Use the same viewer account when reconnecting. Confirm each viewer recovers independently.

For repeatable turns, short steps, and sneaking, an Endpilot client with NetherNet support can replace the target. Run the demo on a protocol 2225 NetherNet server and substitute its address below. Join as the viewer and run `/spectate start "SP Demo"` from survival mode to trigger one pass. Use a vanilla client as the viewer when checking the actual image. [Demo script](../verification/demo_target.py)

```sh
python verification/demo_target.py --address "http://HOST:PORT"
```

## Observed results

Runtime checks used Windows, Endstone 0.11.16, Bedrock Dedicated Server 1.26.65.1, and protocol 2225 over NetherNet. Network clients recorded packet and server behavior. A vanilla Bedrock client was used for the model-obstruction check.

| Check | Observation |
| --- | --- |
| Camera following | The two viewers received matching free-camera updates as the target turned, sneaked, and climbed stairs. Standing and swimming samples matched the server's eye anchor, and distant and cross-dimension moves delivered new terrain. The target received no camera commands. |
| Inventory and recovery | Chat snapshots went to the requesting viewer and reflected a moved enchanted item and a new hotbar selection. Network checks confirmed independent viewer recovery after switching targets, target disconnect, viewer reconnect, plugin reload, and normal shutdown followed by restart. |
| Target model | Packet checks confirmed zero scaling for the active viewer and restoration of the recipient's prior scale on switch or stop. A vanilla client confirmed that the dotted model obstruction disappeared with model hiding enabled. Armor and special skins still need separate visual checks. |
| Camera exit | The 0.1.0 build sent a single camera clear after restoring the viewer's body and game mode in both near and distant cases. The rendered view after a single `/spectate stop` still needs confirmation in a vanilla client on this build. |

The eye-position and rotation checks establish the values delivered to the client. Use the side-by-side screen checks above to assess the rendered framing, motion smoothness, HUD, and interactions.
