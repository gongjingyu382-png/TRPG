"""Bounded dry runs of compiled checks using the real rule engine."""
from itertools import product
from math import prod

from player_manager import PlayerManager
from rule_engine import RuleEngine, COMPARISONS
from rule_schema import ExecutableRule, ItemEffect


def roll_cases(slots: tuple[int, ...]):
    if prod(slots) <= 144:
        yield from product(*(range(1, sides + 1) for sides in slots))
        return
    yield from dict.fromkeys((
        (1,) * len(slots), tuple((sides + 1) // 2 for sides in slots), slots,
        tuple(1 if i % 2 else sides for i, sides in enumerate(slots)),
        tuple(sides if i % 2 else 1 for i, sides in enumerate(slots)),
    ))


def verify_check(module, rule: ExecutableRule) -> None:
    players = PlayerManager(module)
    # Use spare inventory to test all result paths without unrelated shortages.
    effects = [effect for branch in rule.branches for effect in branch.effects] if rule.branches else [*rule.on_success, *rule.on_failure]
    for player in players.players.values():
        for item_id in players.item_definitions:
            needed = sum(effect.quantity for effect in effects if isinstance(effect, ItemEffect) and effect.item_id == item_id)
            needed += sum(requirement.quantity for requirement in rule.requires_items if requirement.item_id == item_id)
            player.inventory[item_id] = max(player.inventory.get(item_id, 0), needed)
    ids = tuple(players.players)
    target_modes = {action.target_mode for node in module.nodes for action in node.actions if action.rule_id == rule.id}
    if any(rule.id in node.free_rule_ids for node in module.nodes):
        target_modes.add("player")
    if not target_modes:
        target_modes.add("self")
    pairs = {(ids[0], ids[0])} if "self" in target_modes else set()
    if "player" in target_modes:
        pairs.update((ids[0], target_id) for target_id in ids)
    defaults = {p.id: p.attributes.copy() for p in players.players.values()}
    for actor_id, target_id in sorted(pairs):
        actor, target = players.players[actor_id], players.players[target_id]
        # Boundary values and configured defaults; honour the rule's preconditions.
        for variant in ("default", "minimum", "maximum"):
            for player in players.players.values():
                player.attributes = {key: defaults[player.id][key] if variant == "default" else getattr(definition, variant)
                                     for key, definition in players.attribute_definitions.items()}
            if any(not COMPARISONS[r.operator]((actor if r.target == "actor" else target).attributes[r.attribute_id], r.value)
                   for r in rule.requires_attributes):
                continue
            participants = ids if rule.roll_target == "all" else (target_id if rule.roll_target == "target" else actor_id,)
            for flat in roll_cases(rule.dice_slots * len(participants)):
                engine = RuleEngine()
                check = engine.request_check("preview", "preview", actor.role, rule, players.attribute_definitions,
                                             items=players.item_definitions, actor_id=actor_id, target_id=target_id, all_player_ids=ids)
                try:
                    for index, roller in enumerate(participants):
                        start = index * len(rule.dice_slots)
                        engine.resolve_check(check.id, flat[start:start + len(rule.dice_slots)], definitions=players.attribute_definitions,
                                             actor_state=actor, target_state=target, items=players.item_definitions,
                                             roller_id=roller, all_players=players.players)
                except ValueError as error:
                    raise ValueError(f"规则 {rule.id} 模拟结算失败（骰点 {flat}，属性 {variant}）：{error}") from error


def verify_examples(module, rule: ExecutableRule) -> None:
    definition = next(item for item in module.rule_definitions if item.id == rule.id)
    for index, example in enumerate(definition.examples, 1):
        players = PlayerManager(module)
        actor = players.find(example.actor)
        target = players.find(example.target) if example.target else actor
        if actor is None or target is None:
            raise ValueError(f"规则 {rule.id} 样例 {index} 引用未知玩家。")
        engine = RuleEngine()
        check = engine.request_check("example", "example", actor.role, rule, players.attribute_definitions,
                                     items=players.item_definitions, actor_id=actor.id, target_id=target.id,
                                     all_player_ids=tuple(players.players))
        outcome = None
        for role, rolls in example.rolls.items():
            roller = players.find(role)
            if roller is None:
                raise ValueError(f"规则 {rule.id} 样例 {index} 投骰者不存在。")
            outcome = engine.resolve_check(check.id, rolls, definitions=players.attribute_definitions,
                                           actor_state=actor, target_state=target, items=players.item_definitions,
                                           roller_id=roller.id, all_players=players.players)
        if engine.pending_check is not None or outcome is None or outcome.branch_id != example.expected_branch:
            raise ValueError(f"规则 {rule.id} 样例 {index} 期望分支 {example.expected_branch}，结算结果不同。")
        for change in outcome.changes:
            players.players[change.player_id].attributes[change.attribute_id] = change.after
        for role, values in example.expected_attributes.items():
            player = players.find(role)
            if player is None or any(player.attributes.get(key) != value for key, value in values.items()):
                raise ValueError(f"规则 {rule.id} 样例 {index} 的属性结算不符合预期。")
