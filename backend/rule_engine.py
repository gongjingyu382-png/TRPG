from copy import deepcopy
from dataclasses import dataclass, field, replace
import operator
from uuid import uuid4

from kp_config import DiceCheck
from player_manager import AttributeChange, ItemChange, PlayerState
from rule_schema import (
    AllCondition, AnyCondition, AttributeDefinition, AttributeValue, Calculation, Condition, ConstantValue,
    DiceAggregate, DiceValue, Effect, EventRule, ExecutableRule, Expression, HistoryValue, ItemDefinition,
    ItemEffect, NotCondition, Predicate, RollValue, StateEffect, StateValue,
)
from rule_runtime import EvaluationContext, RuleState


ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul, "//": operator.floordiv, "%": operator.mod, "max": max, "min": min}
COMPARISONS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt, "==": operator.eq, "!=": operator.ne}


def walk_expression(expression: Expression):
    yield expression
    if isinstance(expression, Calculation):
        yield from walk_expression(expression.left)
        yield from walk_expression(expression.right)


def walk_predicate(predicate: Predicate):
    if isinstance(predicate, Condition):
        yield from walk_expression(predicate.left)
        yield from walk_expression(predicate.right)
    elif isinstance(predicate, NotCondition):
        yield from walk_predicate(predicate.condition)
    else:
        for condition in predicate.conditions:
            yield from walk_predicate(condition)


def validate_expressions(values, definitions: dict[str, AttributeDefinition], *, allow_roll: bool = True) -> None:
    for value in values:
        if isinstance(value, (RollValue, DiceValue, DiceAggregate)) and not allow_roll:
            raise ValueError("无需检定的行动效果不能引用骰点。")
        if isinstance(value, AttributeValue) and value.attribute_id not in definitions:
            raise ValueError(f"规则引用了未定义的属性 {value.attribute_id}。")
        if isinstance(value, Calculation) and value.operator in ("//", "%") and isinstance(value.right, ConstantValue) and value.right.value == 0:
            raise ValueError("规则包含除以零的表达式。")


def validate_effects(effects: list[Effect], definitions: dict[str, AttributeDefinition], items: dict[str, ItemDefinition], *, allow_roll: bool = True) -> None:
    for effect in effects:
        if isinstance(effect, ItemEffect):
            if effect.item_id not in items:
                raise ValueError(f"规则修改了未定义的物品 {effect.item_id}。")
        elif isinstance(effect, StateEffect):
            validate_expressions(walk_expression(effect.value), definitions, allow_roll=allow_roll)
        else:
            if effect.attribute_id not in definitions:
                raise ValueError(f"规则修改了未定义的属性 {effect.attribute_id}。")
            validate_expressions(walk_expression(effect.value), definitions, allow_roll=allow_roll)


def validate_rule_attributes(rule: ExecutableRule, definitions: dict[str, AttributeDefinition], items: dict[str, ItemDefinition] | None = None) -> None:
    predicates = [branch.when for branch in rule.branches if branch.when is not None] if rule.branches else [rule.condition]
    condition_values = [value for predicate in predicates for value in walk_predicate(predicate)]
    prepare_values = [value for effect in rule.prepare for value in walk_expression(effect.value)]
    if not any(isinstance(value, (RollValue, DiceValue, DiceAggregate)) for value in [*condition_values, *prepare_values]):
        raise ValueError(f"规则 {rule.id} 的检定条件没有使用骰点。")
    validate_expressions(condition_values, definitions)
    effects = [effect for branch in rule.branches for effect in branch.effects] if rule.branches else [*rule.on_success, *rule.on_failure]
    validate_effects([*rule.prepare, *effects], definitions, items or {})
    expressions = [*condition_values, *prepare_values, *(value for effect in effects if not isinstance(effect, ItemEffect) for value in walk_expression(effect.value))]
    if (len(rule.dice_slots) != 1 or rule.roll_target == "all") and any(isinstance(value, RollValue) for value in expressions):
        raise ValueError(f"规则 {rule.id} 的多骰检定应使用 diceAggregate 或 die，明确如何读取骰点。")
    for value in expressions:
        if isinstance(value, (DiceValue, DiceAggregate)) and rule.roll_target != "all" and value.scope not in ("all", rule.roll_target):
            raise ValueError(f"规则 {rule.id} 读取了未参与投骰的 {value.scope} 骰点。")
        if isinstance(value, DiceValue) and (value.scope != "all" or rule.roll_target != "all") and value.index > len(rule.dice_slots):
            raise ValueError(f"规则 {rule.id} 的骰子序号超过单个玩家的骰子数量。")
    for requirement in rule.requires_items:
        if requirement.item_id not in (items or {}):
            raise ValueError(f"规则要求持有未定义的物品 {requirement.item_id}。")
    for requirement in rule.requires_attributes:
        if requirement.attribute_id not in definitions:
            raise ValueError(f"规则要求未定义的属性 {requirement.attribute_id}。")


def validate_event_rule(rule: EventRule, definitions: dict[str, AttributeDefinition], items: dict[str, ItemDefinition]) -> None:
    allow_roll = rule.event in ("check_resolved", "consecutive_failure")
    if rule.when is not None:
        validate_expressions(walk_predicate(rule.when), definitions, allow_roll=allow_roll)
    validate_effects(rule.effects, definitions, items, allow_roll=allow_roll)


def evaluate(expression: Expression, roll: int | None, attributes: dict[str, int], target_attributes: dict[str, int] | None = None,
             context: EvaluationContext | None = None) -> int:
    if isinstance(expression, RollValue):
        if roll is None:
            raise ValueError("当前行动没有骰点。")
        return roll
    if isinstance(expression, ConstantValue):
        return expression.value
    if isinstance(expression, AttributeValue):
        values = attributes if expression.target == "actor" or target_attributes is None else target_attributes
        if expression.attribute_id not in values:
            raise ValueError(f"当前角色缺少属性 {expression.attribute_id}。")
        return values[expression.attribute_id]

    if isinstance(expression, (DiceAggregate, DiceValue, StateValue, HistoryValue)):
        if context is None:
            raise ValueError("该表达式需要游戏规则上下文。")
        if isinstance(expression, StateValue):
            return context.state_values(expression.store, expression.scope).get(expression.key, 0)
        if isinstance(expression, HistoryValue):
            return context.history_count(expression)
        dice = context.dice(expression.scope)
        if isinstance(expression, DiceValue):
            if expression.index > len(dice):
                raise ValueError("指定骰子序号超出本次实际骰点范围。")
            return dice[expression.index - 1]
        if not dice:
            raise ValueError("所选玩家没有本次检定的骰点。")
        return {"sum": sum, "min": min, "max": max, "count": len}[expression.operation](dice)

    left = evaluate(expression.left, roll, attributes, target_attributes, context)
    right = evaluate(expression.right, roll, attributes, target_attributes, context)
    if expression.operator in ("//", "%") and right == 0:
        raise ValueError("规则计算发生除以零，检定尚未结算。")
    return ARITHMETIC[expression.operator](left, right)


def evaluate_predicate(predicate: Predicate, roll: int | None, attributes: dict[str, int], target_attributes: dict[str, int],
                       context: EvaluationContext) -> bool:
    if isinstance(predicate, Condition):
        return COMPARISONS[predicate.operator](evaluate(predicate.left, roll, attributes, target_attributes, context),
                                               evaluate(predicate.right, roll, attributes, target_attributes, context))
    if isinstance(predicate, NotCondition):
        return not evaluate_predicate(predicate.condition, roll, attributes, target_attributes, context)
    values = (evaluate_predicate(child, roll, attributes, target_attributes, context) for child in predicate.conditions)
    return all(values) if isinstance(predicate, AllCondition) else any(values)


def format_expression(expression: Expression, definitions: dict[str, AttributeDefinition]) -> str:
    if isinstance(expression, RollValue):
        return "骰点"
    if isinstance(expression, ConstantValue):
        return str(expression.value)
    if isinstance(expression, AttributeValue):
        definition = definitions.get(expression.attribute_id)
        label = definition.name if definition else expression.attribute_id
        return f"目标的{label}" if expression.target == "target" else label
    if isinstance(expression, (DiceAggregate, DiceValue)):
        scope = {"all": "本次全部骰子", "actor": "行动者骰子", "target": "目标骰子"}[expression.scope]
        if isinstance(expression, DiceValue):
            return f"{scope}第 {expression.index} 个"
        return f"{scope}的{ {'sum':'总和','max':'最大值','min':'最小值','count':'数量'}[expression.operation]}"
    if isinstance(expression, StateValue):
        return f"{expression.scope}.{expression.store}.{expression.key}"
    if isinstance(expression, HistoryValue):
        return f"历史{expression.event}次数"
    return f"({format_expression(expression.left, definitions)} {expression.operator} {format_expression(expression.right, definitions)})"


def format_predicate(condition: Predicate, definitions: dict[str, AttributeDefinition]) -> str:
    if isinstance(condition, Condition):
        return f"{format_expression(condition.left, definitions)} {condition.operator} {format_expression(condition.right, definitions)}"
    if isinstance(condition, NotCondition):
        return f"非({format_predicate(condition.condition, definitions)})"
    separator = " 且 " if isinstance(condition, AllCondition) else " 或 "
    return "(" + separator.join(format_predicate(child, definitions) for child in condition.conditions) + ")"


def format_condition(rule: ExecutableRule, definitions: dict[str, AttributeDefinition]) -> str:
    if rule.branches:
        return "；".join(f"{branch.label}：{format_predicate(branch.when, definitions) if branch.when is not None else '其他情况'}" for branch in rule.branches)
    return format_predicate(rule.condition, definitions)


def format_dice(rule: ExecutableRule) -> str:
    if rule.dice_sides is not None:
        return f"{rule.dice_count}D{rule.dice_sides}"
    return " + ".join(f"D{sides}" for sides in rule.dice_slots)


def valid_rolls(values: tuple[int, ...], slots: tuple[int, ...]) -> bool:
    return len(values) == len(slots) and all(type(value) is int and 1 <= value <= sides
                                            for value, sides in zip(values, slots))


def legacy_rule(rule: DiceCheck) -> ExecutableRule:
    return ExecutableRule(
        id="legacy_check", name=rule.name, diceSides=rule.dice_sides, diceSpec=rule.dice_spec,
        condition=Condition(left=RollValue(kind="roll") if rule.dice_spec is None else DiceAggregate(kind="diceAggregate", operation="sum"), operator=">=", right=ConstantValue(kind="constant", value=rule.difficulty)),
        onSuccess=[], onFailure=[],
    )


@dataclass(frozen=True)
class PendingCheck:
    id: str
    node_id: str
    action_id: str
    actor: str
    name: str
    dice_sides: int | None
    difficulty: int | None
    condition_text: str
    rule: ExecutableRule
    actor_id: str | None = None
    target_id: str | None = None
    roll_actor_ids: tuple[str, ...] = ()
    rolls: dict[str, tuple[int, ...]] = field(default_factory=dict)
    queue_entry_id: str | None = None

    @property
    def dice_label(self) -> str:
        return format_dice(self.rule)

    @property
    def participants(self) -> tuple[str, ...]:
        return self.roll_actor_ids or (self.actor_id or "__actor",)

    @property
    def next_roller(self) -> str | None:
        return next((player_id for player_id in self.participants if player_id not in self.rolls), None)


@dataclass(frozen=True)
class CheckOutcome:
    check: PendingCheck
    dice_result: int
    success: bool
    left_value: int | None
    right_value: int | None
    changes: tuple[AttributeChange, ...] = ()
    item_changes: tuple[ItemChange, ...] = ()
    branch_id: str = "success"
    branch_label: str = "成功"
    context: EvaluationContext | None = None


def plan_effects(effects: list[Effect], roll: int | None, actor: PlayerState, target: PlayerState,
                 definitions: dict[str, AttributeDefinition], items: dict[str, ItemDefinition], *,
                 all_players: dict[str, PlayerState] | None = None, context: EvaluationContext | None = None) -> tuple[tuple[AttributeChange, ...], tuple[ItemChange, ...]]:
    # 先在独立副本中计算整批效果，全部合法后交由游戏状态提交。
    validate_effects(effects, definitions, items, allow_roll=roll is not None or bool(context and context.rolls))
    players = all_players or {actor.id: actor, target.id: target}
    attributes = {key: player.attributes.copy() for key, player in players.items()}
    inventories = {key: player.inventory.copy() for key, player in players.items()}
    item_deltas: dict[tuple[str, str], list[int]] = {}
    working_context = deepcopy(context) if context is not None else None
    for effect in effects:
        if isinstance(effect, StateEffect):
            if working_context is None:
                raise ValueError("状态效果需要规则执行上下文。")
            if effect.scope == "all" and all_players is None:
                raise ValueError("全体玩家状态效果需要完整玩家列表。")
            recipients = list(players.values()) if effect.scope == "all" else [target]
            read_context = deepcopy(working_context) if effect.scope == "all" else working_context
            for recipient in recipients:
                effect_context = working_context.with_target(recipient.id)
                values = effect_context.state_values(effect.store, "target" if effect.scope == "all" else effect.scope)
                value = evaluate(effect.value, roll, attributes[actor.id], attributes[recipient.id], read_context.with_target(recipient.id))
                before = values.get(effect.key, 0)
                values[effect.key] = before + value if effect.operation == "add" else before * value if effect.operation == "multiply" else value
            continue

        if effect.target == "all" and all_players is None:
            raise ValueError("全体玩家效果需要完整玩家列表。")
        recipients = list(players.values()) if effect.target == "all" else [actor if effect.target == "actor" else target]
        read_attributes = {key: values.copy() for key, values in attributes.items()} if effect.target == "all" else attributes
        for recipient in recipients:
            if isinstance(effect, ItemEffect):
                inventory = inventories[recipient.id]
                before = inventory.get(effect.item_id, 0)
                after = before + effect.quantity if effect.operation == "gain" else before - effect.quantity
                if after < 0:
                    raise ValueError(f"{recipient.role}的{items[effect.item_id].name}数量不足。")
                inventory[effect.item_id] = after
                item_deltas.setdefault((recipient.id, effect.item_id), []).append(after - before)
                continue

            values = attributes[recipient.id]
            if effect.attribute_id not in values:
                raise ValueError(f"{recipient.role}缺少可修改的属性 {effect.attribute_id}。")
            evaluation_target = recipient if effect.target == "all" else target
            effect_context = working_context.with_target(evaluation_target.id) if working_context else None
            value = evaluate(effect.value, roll, read_attributes[actor.id], read_attributes[evaluation_target.id], effect_context)
            before = values[effect.attribute_id]
            if effect.operation == "add":
                value += before
            elif effect.operation == "multiply":
                value *= before
            definition = definitions[effect.attribute_id]
            values[effect.attribute_id] = max(definition.minimum, min(definition.maximum, value))

    attribute_changes = tuple(
        AttributeChange(attribute_id, before, attributes[player.id][attribute_id], player.id)
        for player in players.values() for attribute_id, before in player.attributes.items()
        if before != attributes[player.id][attribute_id]
    )
    item_changes = tuple(
        ItemChange(item_id, player.inventory.get(item_id, 0), count, player.id,
                   tuple(item_deltas.get((player.id, item_id), ())))
        for player in players.values() for item_id, count in inventories[player.id].items()
        if (player.id, item_id) in item_deltas
    )
    if context is not None and working_context is not None:
        context.state.counters = working_context.state.counters
        context.variables = working_context.variables
    return attribute_changes, item_changes


class RuleEngine:
    """管理待结算的检定，并根据本局规则验证和结算骰点。"""

    def __init__(self) -> None:
        self.pending_check: PendingCheck | None = None
        self.state = RuleState()

    def context(self, actor_id: str, target_id: str) -> EvaluationContext:
        return EvaluationContext(deepcopy(self.state), actor_id, target_id)

    def request_check(
        self, node_id: str, action_id: str, actor: str, rule: DiceCheck | ExecutableRule,
        definitions: dict[str, AttributeDefinition] | None = None,
        *, items: dict[str, ItemDefinition] | None = None, actor_id: str | None = None, target_id: str | None = None,
        all_player_ids: tuple[str, ...] = (),
    ) -> PendingCheck:
        if self.pending_check is not None:
            raise ValueError("已有检定正在等待骰点，请先完成该检定。")

        difficulty = rule.difficulty if isinstance(rule, DiceCheck) else None
        executable = legacy_rule(rule) if isinstance(rule, DiceCheck) else rule
        validate_rule_attributes(executable, definitions or {}, items)
        if executable.roll_target == "all":
            if not all_player_ids:
                raise ValueError("全员检定需要完整玩家列表。")
            participants = all_player_ids
        elif executable.roll_target == "target":
            participants = (target_id or actor_id or "__actor",)
        else:
            participants = (actor_id or "__actor",)

        check = PendingCheck(
            id=f"check_{uuid4().hex}",
            node_id=node_id,
            action_id=action_id,
            actor=actor,
            name=executable.name,
            dice_sides=executable.dice_sides,
            difficulty=difficulty,
            condition_text=format_condition(executable, definitions or {}),
            rule=executable,
            actor_id=actor_id,
            target_id=target_id,
            roll_actor_ids=participants,
        )
        self.pending_check = check
        return check

    def resolve_check(
        self, check_id: str, dice_result: int | list[int] | tuple[int, ...],
        attributes: dict[str, int] | None = None,
        definitions: dict[str, AttributeDefinition] | None = None,
        *, actor_state: PlayerState | None = None, target_state: PlayerState | None = None,
        items: dict[str, ItemDefinition] | None = None, success_effects: list[Effect] | None = None,
        actor_effective: dict[str, int] | None = None, target_effective: dict[str, int] | None = None,
        roller_id: str | None = None, all_players: dict[str, PlayerState] | None = None,
        all_effective: dict[str, dict[str, int]] | None = None,
    ) -> CheckOutcome | PendingCheck:
        check = self.pending_check
        if check is None:
            raise ValueError("没有待结算的检定，该检定可能已经结算。")
        if check.id != check_id:
            raise ValueError("检定编号不匹配，请提交当前检定的骰点。")
        results = (dice_result,) if type(dice_result) is int else tuple(dice_result) if isinstance(dice_result, (list, tuple)) else ()
        if not valid_rolls(results, check.rule.dice_slots):
            raise ValueError(f"请按 {check.dice_label} 的顺序提交每颗骰子的有效整数点数。")
        roller = roller_id or check.next_roller
        if roller not in check.participants or roller in check.rolls:
            raise ValueError("该玩家不属于本次待投骰人员，或已经提交过骰点。")

        actor = actor_state or PlayerState("__actor", check.actor, attributes or {})
        target = target_state or actor
        if check.actor_id is not None and check.actor_id != actor.id:
            raise ValueError("检定行动者与当前角色不匹配。")
        if check.target_id is not None and check.target_id != target.id:
            raise ValueError("检定目标与当前角色不匹配。")
        submitted = {**check.rolls, roller: results}
        check = replace(check, rolls={player_id: submitted[player_id] for player_id in check.participants if player_id in submitted})
        if check.next_roller is not None:
            self.pending_check = check
            return check
        definitions = definitions or {}
        rule = check.rule
        actor_values = actor.attributes if actor_effective is None else actor_effective
        target_values = target.attributes if target_effective is None else target_effective
        context = self.context(actor.id, target.id)
        context.rolls = check.rolls
        flat_rolls = context.dice("all")
        roll = flat_rolls[0] if len(flat_rolls) == 1 else None
        if rule.prepare:
            players = all_players or {actor.id: actor, target.id: target}
            effective = {**(all_effective or {}), actor.id: actor_values, target.id: target_values}
            prepared_players = {key: replace(player, attributes=effective.get(key, player.attributes)) for key, player in players.items()}
            plan_effects(rule.prepare, roll, prepared_players[actor.id], prepared_players[target.id], definitions, items or {},
                         all_players=prepared_players, context=context)
        left = right = None
        if rule.branches:
            branch = next(branch for branch in rule.branches if branch.when is None or evaluate_predicate(branch.when, roll, actor_values, target_values, context))
            branch_id, label, success = branch.id, branch.label, branch.success
            effects = [*branch.effects, *((success_effects or []) if success else [])]
        else:
            success = evaluate_predicate(rule.condition, roll, actor_values, target_values, context)
            branch_id, label = ("success", "成功") if success else ("failure", "失败")
            if isinstance(rule.condition, Condition):
                left = evaluate(rule.condition.left, roll, actor_values, target_values, context)
                right = evaluate(rule.condition.right, roll, actor_values, target_values, context)
            effects = [*rule.on_success, *(success_effects or [])] if success else rule.on_failure
        changes, item_changes = plan_effects(effects, roll, actor, target, definitions, items or {}, all_players=all_players, context=context)
        outcome = CheckOutcome(check, sum(flat_rolls), success, left, right, changes, item_changes, branch_id, label, context)
        self.pending_check = None
        return outcome
