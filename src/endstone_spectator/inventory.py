from __future__ import annotations

from textwrap import TextWrapper
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from endstone import Player
    from endstone.inventory import ItemStack


_HOTBAR_SIZE = 9
_LINES_PER_MESSAGE = 5


def _describe_item(item: ItemStack | None) -> str:
    if item is None:
        return "Empty"

    amount = item.amount
    if amount <= 0:
        return "Empty"

    item_id = item.type.id
    if item_id == "minecraft:air":
        return "Empty"

    description = f"{item_id.removeprefix('minecraft:')} ×{amount}"
    meta = item.item_meta
    if meta is None:
        return description

    enchants = sorted(
        (enchantment.id.removeprefix("minecraft:"), level)
        for enchantment, level in meta.enchants.items()
    )
    if enchants:
        description += " [" + ", ".join(f"{name} {level}" for name, level in enchants) + "]"
    return description


def send_inventory(viewer: Player, target: Player) -> None:
    """Send the viewer a private, read-only snapshot of the target's current inventory."""
    inventory = target.inventory
    selected = inventory.held_item_slot + 1
    contents = [_describe_item(item) for item in inventory.contents]
    lines = [
        f"{target.name} — read-only inventory snapshot",
        f"Main hand (hotbar {selected}) — {_describe_item(inventory.item_in_main_hand)}",
        f"Off hand — {_describe_item(inventory.item_in_off_hand)}",
        "Armor",
        f"  Head — {_describe_item(inventory.helmet)}",
        f"  Chest — {_describe_item(inventory.chestplate)}",
        f"  Legs — {_describe_item(inventory.leggings)}",
        f"  Feet — {_describe_item(inventory.boots)}",
        "Hotbar (01–09)",
    ]
    for slot, item in enumerate(contents, start=1):
        if slot == _HOTBAR_SIZE + 1:
            lines.append(f"Backpack ({slot:02d}–{len(contents):02d})")
        selected_label = " (selected)" if slot == selected else ""
        lines.append(f"  {slot:02d}{selected_label} — {item}")

    wrapper = TextWrapper(width=96, subsequent_indent="    ", break_on_hyphens=False)
    wrapped = [part for line in lines for part in wrapper.wrap(line)]
    for offset in range(0, len(wrapped), _LINES_PER_MESSAGE):
        viewer.send_message("\n".join(wrapped[offset : offset + _LINES_PER_MESSAGE]))
