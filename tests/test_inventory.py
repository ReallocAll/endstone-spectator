import unittest
from types import SimpleNamespace
from typing import NamedTuple

from endstone_spectator.inventory import send_inventory


class Enchantment(NamedTuple):
    id: str


class InventoryTest(unittest.TestCase):
    def test_empty_offhand_and_missing_metadata_keep_the_snapshot_readable(self):
        sword = SimpleNamespace(
            type=SimpleNamespace(id="minecraft:diamond_sword"),
            amount=1,
            item_meta=SimpleNamespace(enchants={Enchantment("minecraft:sharpness"): 5}),
        )
        apples = SimpleNamespace(
            type=SimpleNamespace(id="minecraft:apple"),
            amount=12,
            item_meta=None,
        )
        contents = [sword] + [None] * 34 + [apples]
        inventory = SimpleNamespace(
            held_item_slot=0,
            contents=contents,
            item_in_main_hand=sword,
            helmet=None,
            chestplate=None,
            leggings=None,
            boots=None,
        )
        target = SimpleNamespace(name="Target", inventory=inventory)

        empty_offhands = (
            None,
            SimpleNamespace(amount=0),
            SimpleNamespace(amount=1, type=SimpleNamespace(id="minecraft:air")),
        )
        for offhand in empty_offhands:
            with self.subTest(offhand=offhand):
                inventory.item_in_off_hand = offhand
                messages = []
                viewer = SimpleNamespace(send_message=messages.append)

                send_inventory(viewer, target)

                lines = "\n".join(messages).splitlines()
                self.assertIn("Off hand — Empty", lines)
                self.assertIn("Main hand (hotbar 1) — diamond_sword ×1 [sharpness 5]", lines)
                self.assertIn("  01 (selected) — diamond_sword ×1 [sharpness 5]", lines)
                self.assertIn("  36 — apple ×12", lines)
