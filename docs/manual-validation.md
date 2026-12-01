# Manual validation

Use a disposable Endstone server and two vanilla Bedrock clients for the viewer and target. Install the wheel, enable camera commands, and check that `plugins` lists `spectator`. Give the viewer `spectator.command.use` and leave the target at ordinary player permissions. A third client can check visibility or join as a second viewer.

## Client checks

1. Record the viewer's position, dimension, orientation, and game mode. Verify that an ordinary player cannot start a session. As the viewer, follow an online target by full name, including a name with spaces. Try your own name and an offline name to check rejection.
2. Have the target stand still, turn left and right, and look straight up and down. Compare landmarks and the horizon on both screens. Repeat while climbing stairs, sneaking, swimming, and standing against a wall. Check eye height, motion, and any model or armor obstruction.
3. Teleport the target far away and then to another dimension. Confirm that the viewer sees the new terrain and that the target retains control of their own view. Check what the target and a third client see of the viewer's model, player list entry, and locator bar marker.
4. Give the target an enchanted item, armor, and an offhand item. Run `/spectate inventory`, move the enchanted item, change the selected hotbar slot, and run it again. Compare the two snapshots with the target's inventory. Check that the target receives no snapshot and that both players' inventories remain intact.
5. With model hiding enabled, use vanilla clients for the viewer and a third player. Before starting a new session, have both confirm that the target's model and overhead nametag are visible. Start spectating and check that both disappear for the viewer while the third player still sees both. If the server supports custom nametags, change the target's nametag during the session and check that the nametag stays hidden for the viewer and displays the new name for the third player. Switch targets and confirm that the previous target's model and latest nametag reappear when in view.
6. Run `/spectate stop` once and wait for recovery. Confirm that the last target's model and latest nametag are visible when in view. Verify the saved dimension, position, orientation, and mode. Move and turn to confirm the camera follows the viewer again. Repeat after the viewer's body has followed a distant target.
7. Repeat with two viewers, a target disconnect, a viewer reconnect, a plugin reload, and a normal server shutdown followed by restart. Use the same viewer account when reconnecting. Confirm each viewer recovers independently.

For repeatable turns, short steps, and sneaking, an Endpilot client with NetherNet support can replace the target. The demo script uses protocol 2225. Substitute the address of a NetherNet server that accepts that protocol. Join as the viewer and run `/spectate start "SP Demo"` from survival mode to trigger one pass. Use a vanilla client as the viewer when checking the actual image. [Demo script](../verification/demo_target.py)

```sh
python verification/demo_target.py --address "http://HOST:PORT"
```

## Observed results

### v0.1.0 protocol 2193 packet checks

Three Endpilot clients connected over loopback NetherNet on Windows with Endstone 0.11.14 and Bedrock Dedicated Server 1.26.52.3 (protocol 2193). Across two `/spectate start` and `/spectate stop` cycles, only the viewer received camera set and clear commands.

While spectating, the viewer received a target nametag of `U+200B` (zero-width space), scale `0`, and always-show value `0`. When the Bedrock Script API changed the target's nametag to `UpdatedCustomTag`, the target and a third player received the new name while the viewer continued to receive the masked name. On stop, the viewer received `UpdatedCustomTag`, scale `1`, and always-show value `1`. A vanilla-client rendering check for the nametag is pending.

### Earlier protocol 2225 checks

Earlier 0.1.0 builds were checked on Windows with Endstone 0.11.16 and Bedrock Dedicated Server 1.26.65.1 (protocol 2225) over NetherNet. Network clients recorded packet and server behavior. A vanilla Bedrock client was used for the model-obstruction check.

| Check | Observation |
| --- | --- |
| Camera following | The two viewers received matching free-camera updates as the target turned, sneaked, and climbed stairs. Standing and swimming samples matched the server's eye anchor, and distant and cross-dimension moves delivered new terrain. The target received no camera commands. |
| Inventory and recovery | Chat snapshots went to the requesting viewer and reflected a moved enchanted item and a new hotbar selection. Network checks confirmed independent viewer recovery after switching targets, target disconnect, viewer reconnect, plugin reload, and normal shutdown followed by restart. |
| Target model | Packet checks confirmed zero scaling for the active viewer and restoration of the recipient's prior scale on switch or stop. A vanilla client confirmed that the dotted model obstruction disappeared with model hiding enabled. Armor and special skins still need separate visual checks. |
| Camera exit | The earlier 0.1.0 release build sent a single camera clear after restoring the viewer's body and game mode in both near and distant cases. The rendered view after a single `/spectate stop` still needs confirmation in a vanilla client on this build. |

The eye-position and rotation checks establish the values delivered to the client. Use the side-by-side screen checks above to assess the rendered framing, motion smoothness, HUD, and interactions.
