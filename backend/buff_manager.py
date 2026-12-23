from uuid import uuid4

from item_schema import BuffBehavior, BuffInstance
from player_manager import PlayerState


class BuffManager:
    def __init__(self, definitions: dict[str, BuffBehavior]):
        self.definitions = definitions

    def grant(self, player: PlayerState, buff_id: str) -> str:
        rule = self.definitions[buff_id]
        existing = [buff for buff in player.buffs if buff.buff_id == buff_id]
        if existing and rule.stacking == "ignore":
            return f"{player.role}已有{rule.name}，不重复叠加。"
        if rule.stacking == "stack" and len(existing) >= rule.max_stacks:
            return f"{player.role}的{rule.name}已达到 {rule.max_stacks} 层。"
        if existing and rule.stacking == "refresh":
            player.buffs[:] = [buff for buff in player.buffs if buff.buff_id != buff_id]

        player.buffs.append(BuffInstance(f"buff_{uuid4().hex}", buff_id, rule.duration.count))
        duration = "永久" if rule.duration.count is None else f"{rule.duration.count} 次{'检定' if rule.duration.unit == 'checks' else '行动'}"
        return f"{player.role}获得{rule.name}（{duration}）。"

    def modifiers(self, player: PlayerState) -> dict[str, int]:
        result: dict[str, int] = {}
        for instance in player.buffs:
            for modifier in self.definitions[instance.buff_id].modifiers:
                result[modifier.attribute_id] = result.get(modifier.attribute_id, 0) + modifier.amount
        return result

    def ticking(self, player: PlayerState, prior_ids: set[str], is_check: bool, *, is_action: bool = True) -> list[BuffInstance]:
        return [
            buff for buff in player.buffs
            if buff.id in prior_ids and (
                (is_action and self.definitions[buff.buff_id].duration.unit == "actions")
                or (is_check and self.definitions[buff.buff_id].duration.unit == "checks")
            )
        ]

    def tick(self, player: PlayerState, instance: BuffInstance) -> str:
        rule = self.definitions[instance.buff_id]
        instance.remaining -= 1
        if instance.remaining == 0:
            player.buffs.remove(instance)
            return f"{player.role}的{rule.name}持续时间结束，已移除。"
        return f"{player.role}的{rule.name}剩余 {instance.remaining} 次。"
