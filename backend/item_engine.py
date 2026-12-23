from copy import deepcopy
from dataclasses import dataclass, replace
from uuid import uuid4

from buff_manager import BuffManager
from item_schema import BuffGrant, ItemBehavior, ItemInstance, ParsedLifecycle
from player_manager import AttributeChange, ItemChange, PlayerManager, PlayerState
from rule_engine import plan_effects


@dataclass(frozen=True)
class LifecycleResult:
    attributes: tuple[AttributeChange, ...] = ()
    items: tuple[ItemChange, ...] = ()
    messages: tuple[str, ...] = ()


class ItemEngine:
    """在同一批游戏状态中执行物品实例、自动事件及 Buff。"""

    def __init__(self, players: PlayerManager, lifecycle: ParsedLifecycle):
        self.players = players
        self.definitions = {item.id: item for item in lifecycle.items}
        self.buffs = BuffManager({buff.id: buff for buff in lifecycle.buffs})

    def initialize(self) -> LifecycleResult:
        staged = deepcopy(self.players)
        messages: list[str] = []
        for player in staged.players.values():
            for item_id, quantity in list(player.inventory.items()):
                if item_id in self.definitions:
                    self._create_instances(staged, player, item_id, quantity, messages)
        return self._commit(staged, messages)

    def effective_attributes(self, player: PlayerState) -> dict[str, int]:
        modifiers = self.buffs.modifiers(player)
        for instance in player.item_instances:
            for modifier in self.definitions[instance.item_id].modifiers:
                modifiers[modifier.attribute_id] = modifiers.get(modifier.attribute_id, 0) + modifier.amount
        return {
            key: max(self.players.attribute_definitions[key].minimum,
                     min(self.players.attribute_definitions[key].maximum, value + modifiers.get(key, 0)))
            for key, value in player.attributes.items()
        }

    def status(self) -> str:
        lines = []
        for player in self.players.players.values():
            for instance in player.item_instances:
                rule = self.definitions[instance.item_id]
                remaining = "不限次数" if instance.remaining is None else f"剩余 {instance.remaining}/{rule.charges} 次"
                lines.append(f"  {player.id} {player.role}：{rule.name} [{instance.id}]，{rule.trigger}，{remaining}")
            for instance in player.buffs:
                rule = self.buffs.definitions[instance.buff_id]
                remaining = "永久" if instance.remaining is None else f"剩余 {instance.remaining} 次{'检定' if rule.duration.unit == 'checks' else '行动'}"
                lines.append(f"  {player.id} {player.role}：Buff {rule.name}，{remaining}")
            effective = self.effective_attributes(player)
            differences = [f"{self.players.attribute_definitions[key].name} {value} → {effective[key]}" for key, value in player.attributes.items() if effective[key] != value]
            if differences:
                lines.append(f"  {player.id} 有效检定属性：{'、'.join(differences)}")
        return "\n".join(lines)

    def apply(self, attributes: tuple[AttributeChange, ...], items: tuple[ItemChange, ...], actor_id: str,
              target_id: str, *, check_rule_id: str | None = None, check_success: bool | None = None,
              grants: list[BuffGrant] | None = None, complete_action: bool = True,
              check_participants: tuple[str, ...] = ()) -> LifecycleResult:
        staged = deepcopy(self.players)
        messages: list[str] = []
        prior_items, prior_buffs = self._prior_ids(staged)
        actual = self._apply_attributes(staged, attributes, messages, prior_items)
        self._apply_inventory(staged, items, messages)
        actor, target = staged.players[actor_id], staged.players[target_id]
        for grant in grants or []:
            messages.append(self.buffs.grant(actor if grant.target == "actor" else target, grant.buff_id))
        self._finish_action(staged, actor, actual, prior_items, prior_buffs, messages, check_rule_id, check_success, complete_action, check_participants)
        return self._commit(staged, messages)

    def use(self, actor_id: str, item_identifier: str, target_id: str | None = None) -> LifecycleResult:
        staged = deepcopy(self.players)
        actor = staged.players[actor_id]
        target = staged.players[target_id] if target_id is not None else actor
        prior_items, prior_buffs = self._prior_ids(staged)
        messages: list[str] = []
        candidates = [instance for instance in actor.item_instances if item_identifier in (
            instance.id, instance.item_id, staged.item_definitions[instance.item_id].name)]
        instance = next((item for item in candidates if item.remaining != 0), None)
        if instance is None:
            raise ValueError(f"{actor.role}没有可使用的该物品，或使用次数已耗尽。")
        rule = self.definitions[instance.item_id]
        if rule.trigger != "manual":
            raise ValueError(f"{rule.name}由 {rule.trigger} 事件自动触发，不能主动使用。")
        if rule.target == "self" and actor.id != target.id:
            raise ValueError(f"{rule.name}只能对自己使用。")
        if rule.target == "other" and actor.id == target.id:
            raise ValueError(f"{rule.name}只能对其他玩家使用，请指定目标。")
        actual: list[AttributeChange] = []
        self._activate(staged, actor, target, instance, messages, actual, prior_items)
        self._finish_action(staged, actor, actual, prior_items, prior_buffs, messages, None, None)
        return self._commit(staged, messages)

    @staticmethod
    def _prior_ids(staged: PlayerManager) -> tuple[set[str], set[str]]:
        return ({instance.id for player in staged.players.values() for instance in player.item_instances},
                {buff.id for player in staged.players.values() for buff in player.buffs})

    def _create_instances(self, staged: PlayerManager, player: PlayerState, item_id: str, quantity: int, messages: list[str]) -> None:
        rule = self.definitions[item_id]
        for _ in range(quantity):
            instance = ItemInstance(f"item_{uuid4().hex[:12]}", item_id, rule.charges)
            player.item_instances.append(instance)
            if rule.trigger == "on_gain":
                self._activate(staged, player, player, instance, messages)

    def _consume_charge(self, player: PlayerState, instance: ItemInstance, messages: list[str]) -> None:
        if instance.remaining is None:
            return
        if instance.remaining == 0:
            raise ValueError("物品使用次数已耗尽。")
        instance.remaining -= 1
        rule = self.definitions[instance.item_id]
        if instance.remaining == 0 and rule.remove_when_exhausted:
            player.item_instances.remove(instance)
            quantity = player.inventory[instance.item_id] - 1
            if quantity:
                player.inventory[instance.item_id] = quantity
            else:
                player.inventory.pop(instance.item_id)
            messages.append(f"{player.role}的{rule.name}次数耗尽，物品已移除。")
        else:
            messages.append(f"{player.role}的{rule.name}剩余 {instance.remaining} 次。")

    def _activate(self, staged: PlayerManager, actor: PlayerState, target: PlayerState, instance: ItemInstance,
                  messages: list[str], damage_events: list[AttributeChange] | None = None,
                  prior_items: set[str] | None = None) -> None:
        rule = self.definitions[instance.item_id]
        if instance.remaining == 0:
            return
        messages.append(f"{actor.role}的{rule.name}触发，作用目标：{target.role}。")
        for effect in rule.effects:
            if isinstance(effect, BuffGrant):
                messages.append(self.buffs.grant(actor if effect.target == "actor" else target, effect.buff_id))
            else:
                changes, _ = plan_effects([effect], None, actor, target, staged.attribute_definitions, staged.item_definitions,
                                          all_players=staged.players)
                if damage_events is None:
                    staged.commit(changes, ())
                else:
                    damage_events.extend(self._apply_attributes(staged, changes, messages, prior_items or set()))
        self._consume_charge(actor, instance, messages)

    def _apply_attributes(self, staged: PlayerManager, attributes: tuple[AttributeChange, ...], messages: list[str],
                          prior_items: set[str]) -> list[AttributeChange]:
        actual = []
        for change in attributes:
            player = staged.players[change.player_id]
            damage = change.before - change.after
            if damage > 0:
                for instance in list(player.item_instances):
                    rule = self.definitions[instance.item_id]
                    if (damage > 0 and instance.id in prior_items and instance.remaining != 0
                            and rule.trigger == "before_damage" and rule.damage_attribute_id == change.attribute_id):
                        prevented = damage if rule.prevent_damage == "all" else min(damage, rule.prevent_damage)
                        damage -= prevented
                        messages.append(f"{player.role}的{rule.name}抵挡 {prevented} 点{staged.attribute_definitions[change.attribute_id].name}损失。")
                        self._consume_charge(player, instance, messages)
                change = replace(change, after=change.before - damage)
            actual.append(change)
        staged.commit(tuple(actual), ())
        return actual

    def _apply_inventory(self, staged: PlayerManager, items: tuple[ItemChange, ...], messages: list[str]) -> None:
        for change in items:
            player = staged.players[change.player_id]
            if player.inventory.get(change.item_id, 0) != change.before:
                raise ValueError("物品自动触发导致库存变化，请重新选择行动。")
            deltas = change.deltas or (change.after - change.before,)
            for delta in deltas:
                if not delta:
                    continue
                quantity = player.inventory.get(change.item_id, 0) + delta
                if quantity < 0:
                    raise ValueError(f"{player.role}的{staged.item_definitions[change.item_id].name}数量不足。")
                if quantity:
                    player.inventory[change.item_id] = quantity
                else:
                    player.inventory.pop(change.item_id, None)
                if change.item_id not in self.definitions:
                    continue
                if delta > 0:
                    self._create_instances(staged, player, change.item_id, delta, messages)
                else:
                    instances = [instance for instance in player.item_instances if instance.item_id == change.item_id]
                    if len(instances) < -delta:
                        raise ValueError("物品实例数量不足。")
                    for instance in instances[:-delta]:
                        player.item_instances.remove(instance)

    def _finish_action(self, staged: PlayerManager, actor: PlayerState, actual: list[AttributeChange],
                       prior_items: set[str], prior_buffs: set[str], messages: list[str],
                       check_rule_id: str | None, check_success: bool | None, complete_action: bool = True,
                       check_participants: tuple[str, ...] = ()) -> None:
        # 伤害事件来自本次主要行动；自动效果不会递归触发自己。
        damaged = {(change.player_id, change.attribute_id) for change in actual if change.after < change.before}
        for player_id, attribute_id in sorted(damaged):
            player = staged.players[player_id]
            for instance in list(player.item_instances):
                rule = self.definitions[instance.item_id]
                if instance.id in prior_items and rule.trigger == "on_damage" and rule.damage_attribute_id == attribute_id:
                    self._activate(staged, player, player, instance, messages)

        if not complete_action:
            return

        participants = set(check_participants) | {actor.id}
        for player in staged.players.values():
            is_actor = player.id == actor.id
            is_check = check_rule_id is not None and player.id in participants
            if not is_actor and not is_check:
                continue
            for instance in list(player.item_instances):
                if instance.id not in prior_items:
                    continue
                rule = self.definitions[instance.item_id]
                matches_check = (is_check and rule.trigger == "after_check"
                                 and rule.check_rule_id in (None, check_rule_id)
                                 and (rule.check_outcome == "any" or (rule.check_outcome == "success") == check_success))
                if (is_actor and rule.trigger == "after_action") or matches_check:
                    self._activate(staged, player, player, instance, messages)

            for instance in self.buffs.ticking(player, prior_buffs, is_check, is_action=is_actor):
                definition = self.buffs.definitions[instance.buff_id]
                changes, _ = plan_effects(definition.tick_effects, None, player, player, staged.attribute_definitions, staged.item_definitions,
                                          all_players=staged.players)
                staged.commit(changes, ())
                messages.append(self.buffs.tick(player, instance))

    def _commit(self, staged: PlayerManager, messages: list[str]) -> LifecycleResult:
        attributes: list[AttributeChange] = []
        items: list[ItemChange] = []
        for player_id, original in self.players.players.items():
            updated = staged.players[player_id]
            attributes.extend(AttributeChange(key, before, updated.attributes[key], player_id)
                              for key, before in original.attributes.items() if updated.attributes[key] != before)
            items.extend(ItemChange(key, original.inventory.get(key, 0), updated.inventory.get(key, 0), player_id)
                         for key in sorted(original.inventory.keys() | updated.inventory.keys())
                         if original.inventory.get(key, 0) != updated.inventory.get(key, 0))
            original.attributes.clear()
            original.attributes.update(updated.attributes)
            original.inventory.clear()
            original.inventory.update(updated.inventory)
            original.item_instances[:] = updated.item_instances
            original.buffs[:] = updated.buffs
        return LifecycleResult(tuple(attributes), tuple(items), tuple(messages))
