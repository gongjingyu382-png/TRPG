from copy import deepcopy
from dataclasses import dataclass, replace
from functools import wraps
from uuid import uuid4

from kp_config import ModuleConfig, StoryAction, StoryNode
from player_manager import ActionRecord, AttributeChange, ItemChange, PlayerManager, PlayerState
from rule_engine import COMPARISONS, CheckOutcome, PendingCheck, RuleEngine, evaluate_predicate, plan_effects, validate_effects
from rule_parser import validate_generated_rules
from rule_schema import CompiledRule, EventRule, ExecutableRule, HistoryValue, ItemEffect, ParsedRules
from rule_runtime import EvaluationContext, RuleEvent
from item_engine import ItemEngine, LifecycleResult
from item_parser import validate_lifecycle
from item_schema import ParsedLifecycle
from clue_manager import ClueManager, HiddenClue
from memory_manager import MemoryManager


@dataclass(frozen=True)
class ActionResult:
    message: str
    applied: bool
    pending_check: PendingCheck | None = None
    check_result: CheckOutcome | None = None
    npc_id: str | None = None


@dataclass(frozen=True)
class QueuedCheck:
    id: str
    player_id: str
    action_id: str
    node_id: str
    target_id: str | None = None


def atomic_events(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        if not self.event_rules:
            return method(self, *args, **kwargs)
        snapshot = self._event_checkpoint()
        try:
            return method(self, *args, **kwargs)
        except Exception as error:
            self._restore_event_checkpoint(snapshot)
            if isinstance(error, ValueError) and method.__name__ != "resolve_check":
                return ActionResult(str(error), False)
            raise
    return wrapped


class StoryManager:
    """本局剧情进度的唯一修改入口。"""

    def __init__(self, module: ModuleConfig, compiled_rules: dict[str, CompiledRule] | None = None,
                 lifecycle: ParsedLifecycle | None = None, *, initialize: bool = True, selected_roles: list[str] | None = None):
        self.module = module
        self.compiled_rules = compiled_rules or {}
        if set(self.compiled_rules) != {rule.id for rule in (*module.rule_definitions, *module.event_definitions)}:
            raise ValueError("剧本的自然语言规则尚未完整解析。")
        if any(not isinstance(self.compiled_rules[rule.id], ExecutableRule) for rule in module.rule_definitions) or any(not isinstance(self.compiled_rules[rule.id], EventRule) for rule in module.event_definitions):
            raise ValueError("检定规则和事件规则的类型不匹配。")
        self.event_rules = [self.compiled_rules[rule.id] for rule in module.event_definitions]
        self.selected_roles = module.select_roles(selected_roles)
        self.players = PlayerManager(module, self.selected_roles)
        self.away_players: set[str] = set()
        self.check_queue: list[QueuedCheck] = []
        lifecycle = lifecycle or ParsedLifecycle(items=[], buffs=[], unsupported=[])
        self.lifecycle = lifecycle
        validate_lifecycle(module, lifecycle)
        self.item_engine = ItemEngine(self.players, lifecycle)
        self.initial_lifecycle = self.item_engine.initialize() if initialize else LifecycleResult()
        self.attribute_definitions = self.players.attribute_definitions
        self.item_definitions = self.players.item_definitions
        validate_generated_rules(module, ParsedRules(
            rules=[rule for rule in self.compiled_rules.values() if isinstance(rule, ExecutableRule)],
            eventRules=self.event_rules, unsupported=[],
        ))
        self.completed_once: set[tuple[str, str]] = set()
        self.reward_claims: set[tuple[str, str, int]] = set()
        for node in module.nodes:
            for action in node.actions:
                validate_effects(action.effects, self.attribute_definitions, self.item_definitions,
                                 allow_roll=action.check is not None or action.rule_id is not None)
        if module.start_node is None:
            # 旧格式剧本仍可运行自由对话模式。
            opening = StoryNode(
                id="opening",
                title="开场",
                sceneId="opening",
                description=module.opening_scene,
            )
            self.nodes = {opening.id: opening}
            self.current_node_id = opening.id
        else:
            self.nodes = {node.id: node for node in module.nodes}
            self.current_node_id = module.start_node

        self.flag_facts: dict[str, str] = {}
        self.rules = RuleEngine()
        self.clues = ClueManager(module.hidden_clues)
        self.memory = MemoryManager(module.memory.recent_turns, module.memory.recall_limit, module.memory.entry_chars)
        self.initial_clues = self.clues.update(self.current_node_id, self.flags) if initialize else ()
        if self.initial_clues:
            self.memory.record_event(self.public_text(self.current_node.title), self._reveal_message(self.initial_clues), node_id=self.current_node_id)
        self.initial_rule_message = ""
        if initialize:
            context = self.rules.context(self.players.first_id, self.players.first_id)
            self.initial_rule_message = self._emit_event("scene_enter", context)
            self.rules.state = context.state
            if self.initial_rule_message:
                self.memory.record_event(self.public_text(self.current_node.title), self.public_text(self.initial_rule_message), node_id=self.current_node_id)

    @property
    def pending_check(self) -> PendingCheck | None:
        return self.rules.pending_check

    @property
    def role_values(self) -> dict[str, dict[str, int]]:
        return {player.role: player.attributes for player in self.players.players.values()}

    @property
    def flags(self) -> set[str]:
        return set(self.flag_facts)

    @property
    def current_node(self) -> StoryNode:
        return self.nodes[self.current_node_id]

    @property
    def current_actions(self) -> list[StoryAction]:
        return [action for action in self.current_node.actions if set(action.visible_after_clues).issubset(self.clues.revealed_ids)]

    def free_actions(self, node: StoryNode | None = None) -> list[StoryAction]:
        node = node or self.current_node
        return [StoryAction(id=f"free_check:{rule_id}", name=self.compiled_rules[rule_id].name,
                            targetNode=node.id, result="自由行动检定成功。", failureNode=node.id,
                            failureResult="自由行动检定失败。", ruleId=rule_id, once=True,
                            targetMode="player") for rule_id in node.free_rule_ids]

    def lookup_action(self, action_id: str) -> StoryAction | None:
        return next((action for action in [*self.current_actions, *self.free_actions()] if action.id == action_id), None)

    def current_npcs(self):
        return [npc for npc in self.module.npcs if self.current_node_id in npc.node_ids]

    def npc_trust(self, npc) -> int:
        return len(self.flags.intersection(npc.trust_flags))

    def public_text(self, text: str) -> str:
        return self.clues.redact(text)

    def _reveal_message(self, clues: tuple[HiddenClue, ...]) -> str:
        if not clues:
            return ""
        return self.public_text(" " + " ".join(f"已公开线索【{clue.title}】：{clue.content}" for clue in clues))

    def split_actor(self, text: str) -> tuple[str, str]:
        normalized = text.replace("：", ":", 1).strip()
        if normalized.startswith("free_check:"):
            return "队伍", normalized
        role, separator, content = normalized.partition(":")
        if separator:
            player = self.players.find(role.strip())
            return player.id if player is not None else role.strip(), content.strip()
        return "队伍", text.strip()

    def match_action(self, text: str) -> StoryAction | None:
        # 允许玩家直接选择编号、行动名称、别名或行动 ID。
        _, action_text = self.split_actor(text)
        normalized = action_text.rstrip("。！？!?").strip().casefold()

        if normalized.isascii() and normalized.isdecimal():
            return next(
                (action for index, action in enumerate(self.current_actions, start=1) if str(index) == normalized),
                None,
            )

        for action in self.current_actions:
            tokens = (action.id, action.name, *action.aliases)
            if normalized in {token.casefold() for token in tokens}:
                return action

        return None

    def reward_key(self, action: StoryAction, actor_id: str, *, node_id: str | None = None) -> tuple[str, str, int] | None:
        policy = action.reward_policy
        if policy is None:
            effects = list(action.effects)
            rule = self.compiled_rules.get(action.rule_id)
            if isinstance(rule, ExecutableRule):
                effects.extend([*rule.on_success, *rule.on_failure, *(effect for branch in rule.branches for effect in branch.effects)])
            policy = "game" if any(isinstance(effect, ItemEffect) and effect.operation == "gain" for effect in effects) else "repeatable"
        if policy == "repeatable":
            return None
        reward = f"shared:{action.reward_id}" if action.reward_id else f"action:{node_id or self.current_node_id}:{action.id}"
        owner = actor_id if policy in ("player", "player_round") else "global"
        round_number = self.rules.state.round_number if policy in ("round", "player_round") else -1
        return reward, owner, round_number

    def reward_claimed(self, action: StoryAction, actor_id: str) -> bool:
        return self.reward_key(action, actor_id) in self.reward_claims

    def action_block_reason(self, action: StoryAction, actor: str, target: str | None = None,
                            *, ignore_pending_check: bool = False) -> str | None:
        if self.current_node.ending:
            return "游戏已结束。"
        if self.pending_check and not ignore_pending_check:
            return "请先完成当前检定。"
        if action.once and (self.current_node_id, action.id) in self.completed_once:
            return "该一次性行动已经完成，不能重复执行。"
        if not set(action.requires_flags).issubset(self.flags):
            return self.public_text(action.blocked_message)

        player = self.players.find(self.players.first_id if actor == "队伍" else actor)
        if player is None:
            return "该行动所指定的角色不存在。"
        if player.id in self.away_players:
            return "请先返回座位。"
        if self.reward_claimed(action, player.id):
            return "此奖励已领取，不能重复执行该奖励行动。"
        if action.target_mode == "player" and target is None:
            return "该行动需要指定目标玩家。"
        recipient = self.players.find(target) if target else player
        if recipient is None:
            return "目标角色不存在。"
        if action.target_mode == "self" and recipient.id != player.id:
            return "该行动只能对行动者自身执行。"

        rule = action.check if action.rule_id is None else self.compiled_rules[action.rule_id]
        if isinstance(rule, ExecutableRule):
            if rule.roll_target == "all" and self.away_players:
                return "全员检定需要所有角色在席。"
            if rule.roll_target == "target" and recipient.id in self.away_players:
                return "需要投骰的目标角色已暂离。"
        requirements = [*action.requires_items, *(rule.requires_items if isinstance(rule, ExecutableRule) else [])]
        for requirement in requirements:
            owner = player if requirement.target == "actor" else recipient
            if owner.inventory.get(requirement.item_id, 0) < requirement.quantity:
                return f"{owner.role}缺少所需物品：{self.item_definitions[requirement.item_id].name}×{requirement.quantity}。"
        attribute_requirements = [*action.requires_attributes, *(rule.requires_attributes if isinstance(rule, ExecutableRule) else [])]
        for requirement in attribute_requirements:
            owner = player if requirement.target == "actor" else recipient
            value = owner.attributes[requirement.attribute_id]
            if not COMPARISONS[requirement.operator](value, requirement.value):
                return f"{owner.role}的{self.attribute_definitions[requirement.attribute_id].name}未满足 {requirement.operator} {requirement.value}。"

        try:
            if isinstance(rule, ExecutableRule) and rule.branches:
                alternatives = [[*branch.effects, *(action.effects if branch.success else [])] for branch in rule.branches]
            else:
                alternatives = [[*rule.on_success, *action.effects], rule.on_failure] if isinstance(rule, ExecutableRule) else [action.effects]
            for effects in alternatives:
                plan_effects([effect for effect in effects if isinstance(effect, ItemEffect)], None, player, recipient,
                             self.attribute_definitions, self.item_definitions, all_players=self.players.players)
        except ValueError as error:
            return self.public_text(str(error))
        return None

    def enqueue_check(self, player_id: str, action_id: str, target_id: str | None) -> None:
        action = self.lookup_action(action_id)
        if action is None or (action.check is None and action.rule_id is None):
            raise ValueError("请选择当前场景中需要投骰的行动。")
        if player_id in self.away_players:
            raise ValueError("请先返回座位。")
        if target_id is not None and target_id not in self.players.players:
            raise ValueError("目标角色不存在。")
        if any(entry.player_id == player_id for entry in self.check_queue):
            raise ValueError("该玩家已有排队中的检定申请。")
        if target_id is None and action_id.startswith("free_check:"):
            target_id = player_id
        reason = self.action_block_reason(action, player_id, target_id, ignore_pending_check=True)
        if reason is not None:
            raise ValueError(reason)
        self.check_queue.append(QueuedCheck(uuid4().hex, player_id, action_id, self.current_node_id, target_id))

    def activate_queued_check(self, entry: QueuedCheck) -> ActionResult:
        if self.current_node.ending or entry.node_id != self.current_node_id:
            return ActionResult("场景已变化，排队申请失效。", False)
        result = self.apply_action(entry.action_id, entry.player_id, entry.target_id)
        if result.pending_check is None:
            return result
        check = replace(result.pending_check, queue_entry_id=entry.id)
        self.rules.pending_check = check
        return replace(result, pending_check=check)

    def set_presence(self, player_id: str, away: bool) -> ActionResult:
        if away:
            self.away_players.add(player_id)
            self.check_queue = [entry for entry in self.check_queue if entry.player_id != player_id]
            return ActionResult("玩家已暂离，座位保留，排队申请已移除。", True)
        self.away_players.discard(player_id)
        return ActionResult("玩家已返回原座位。", True)

    def round_participation(self) -> tuple[set[str], set[str]]:
        acted = set()
        for event in reversed(self.rules.state.history):
            if event.event == "round_start":
                break
            if event.event == "action_end":
                acted.update((event.actor_id, *event.rolls))
        return acted, set(self.players.players) - acted - self.away_players

    @atomic_events
    def apply_action(self, action_id: str, actor: str = "队伍", target: str | None = None) -> ActionResult:
        if self.pending_check is not None:
            return ActionResult("请先完成当前检定，暂时无法执行其他行动。", False, self.pending_check)

        action = self.lookup_action(action_id)
        if action is None:
            return ActionResult("当前节点没有这个行动。", False)

        reason = self.action_block_reason(action, actor, target)
        if reason is not None:
            return ActionResult(reason, False)
        player = self.players.find(self.players.first_id if actor == "队伍" else actor)
        recipient = self.players.find(target) if target else player
        rule = action.check if action.rule_id is None else self.compiled_rules[action.rule_id]

        try:
            if rule is not None:
                check = self.rules.request_check(self.current_node_id, action.id, player.role, rule, self.attribute_definitions,
                                                 items=self.item_definitions, actor_id=player.id, target_id=recipient.id,
                                                 all_player_ids=tuple(self.players.players))
                names = '、'.join(self.players.players[key].role for key in check.participants)
                message = f"{check.name}：{names}各投掷 {check.dice_label}，判定条件为 {check.condition_text}。"
                if recipient.id != player.id:
                    message += f" 行动目标：{recipient.role}。"
                return ActionResult(message, False, pending_check=check)

            context = self.rules.context(player.id, recipient.id)
            changes, item_changes = plan_effects(action.effects, None, player, recipient,
                                                 self.attribute_definitions, self.item_definitions, all_players=self.players.players, context=context)
            lifecycle_result = self.item_engine.apply(changes, item_changes, player.id, recipient.id, grants=action.grant_buffs)
        except ValueError as error:
            return ActionResult(str(error), False)

        source_node = self.current_node_id
        newly_revealed = self._transition(action.target_node, action.set_flags, action.result)
        event_message = self._finish_events(context, source_node, action.id)
        message = self.public_text(action.result + self._describe_lifecycle(lifecycle_result) + self._reveal_message(newly_revealed) + event_message)
        self._record_action(player, recipient, action, message, source_node=source_node)
        return ActionResult(message, True)

    def cancel_check(self, check_id: str, actor: str) -> ActionResult:
        check = self.pending_check
        if check is None or check.id != check_id:
            raise ValueError("该检定已结束或不是当前检定。")
        if check.actor_id != actor:
            raise ValueError("请由发起检定的角色取消。")
        self.rules.pending_check = None
        return ActionResult("已取消本次检定。此前提交的骰点已作废，可以重新选择行动。", True)

    @atomic_events
    def resolve_check(self, check_id: str, dice_result: int | list[int] | tuple[int, ...], actor: str | None = None) -> ActionResult:
        pending = self.pending_check
        if pending is None:
            raise ValueError("没有待结算的检定，该检定可能已经结算。")
        if pending.node_id != self.current_node_id:
            raise ValueError("当前剧情节点与待结算检定不一致。")
        player = self.players.players[pending.actor_id]
        recipient = self.players.players[pending.target_id]
        if actor is None and len(self.players.players) > 1:
            raise ValueError("多人游戏提交骰点时必须指定投骰玩家 ID。")
        submitting_player = self.players.find(actor) if actor is not None else self.players.players.get(pending.next_roller)
        if submitting_player is None or submitting_player.id not in pending.participants:
            raise ValueError("该玩家不属于本次检定，无法提交骰点。")

        if submitting_player.id in self.away_players:
            raise ValueError("请先返回座位再提交骰点。")

        action = self.lookup_action(pending.action_id)
        if action is None or (action.check is None and action.rule_id is None):
            raise ValueError("待结算检定对应的行动不存在。")

        outcome = self.rules.resolve_check(check_id, dice_result, definitions=self.attribute_definitions,
                                           actor_state=player, target_state=recipient, items=self.item_definitions,
                                           success_effects=action.effects,
                                           actor_effective=self.item_engine.effective_attributes(player),
                                           target_effective=self.item_engine.effective_attributes(recipient),
                                           roller_id=submitting_player.id, all_players=self.players.players,
                                           all_effective={key: self.item_engine.effective_attributes(value) for key, value in self.players.players.items()})
        if isinstance(outcome, PendingCheck):
            remaining = '、'.join(self.players.players[key].role for key in outcome.participants if key not in outcome.rolls)
            return ActionResult(f"已记录{submitting_player.role}的骰点，等待 {remaining} 投骰。", False, pending_check=outcome)
        route = action.outcomes.get(outcome.branch_id)
        try:
            lifecycle_result = self.item_engine.apply(
                outcome.changes, outcome.item_changes, player.id, recipient.id,
                check_rule_id=pending.rule.id, check_success=outcome.success, check_participants=outcome.check.participants,
                grants=route.grant_buffs if route else (action.grant_buffs if outcome.success else action.failure_grant_buffs),
            )
        except ValueError:
            self.rules.pending_check = pending
            raise
        outcome = replace(outcome, changes=lifecycle_result.attributes, item_changes=lifecycle_result.items)
        if route is not None:
            target_node, flags, description = route.target_node, route.set_flags, route.result
        elif outcome.success:
            target_node, flags = action.target_node, action.set_flags
            description = action.result
        else:
            if action.check is not None:
                target_node, flags = action.check.failure_node, action.check.failure_set_flags
                description = action.check.failure_result
            else:
                target_node, flags = action.failure_node, action.failure_set_flags
                description = action.failure_result

        rolls = '、'.join(f"{self.players.players[key].role}：{list(values)}" for key, values in outcome.check.rolls.items())
        comparison = f"，判定 {outcome.left_value} {pending.rule.condition.operator} {outcome.right_value}" if outcome.left_value is not None else ""
        message = f"{pending.name}{outcome.branch_label}（{pending.dice_label}：{rolls}{comparison}）。{description}"
        source_node = self.current_node_id
        newly_revealed = self._transition(target_node, flags, description)
        event_message = self._finish_events(outcome.context, source_node, action.id, outcome)
        message = self.public_text(message + self._describe_lifecycle(lifecycle_result) + self._reveal_message(newly_revealed) + event_message)
        self._record_action(player, recipient, action, message, outcome, source_node=source_node)
        return ActionResult(message, True, check_result=outcome)

    @atomic_events
    def use_item(self, actor: str, item_identifier: str, target: str | None = None) -> ActionResult:
        if self.pending_check is not None:
            return ActionResult("请先完成当前检定，再使用物品。", False, self.pending_check)
        if self.current_node.ending:
            return ActionResult("游戏已结束。", False)
        player = self.players.find(self.players.first_id if actor == "队伍" else actor)
        recipient = self.players.find(target) if target else player
        if player is None or recipient is None:
            return ActionResult("行动者或目标角色不存在。", False)
        if player.id in self.away_players:
            return ActionResult("请先返回座位。", False)
        try:
            result = self.item_engine.use(player.id, item_identifier, recipient.id)
        except ValueError as error:
            return ActionResult(str(error), False)
        event_message = self._finish_events(self.rules.context(player.id, recipient.id), self.current_node_id, f"use:{item_identifier}")
        message = self.public_text(f"{player.role}使用物品。" + self._describe_lifecycle(result) + event_message)
        player.actions.append(ActionRecord(f"use:{item_identifier}", self.current_node_id, recipient.id, message))
        self.memory.record_event(self.public_text(self.current_node.title), message, node_id=self.current_node_id, player_id=player.id)
        return ActionResult(message, True)

    def _event_checkpoint(self):
        return deepcopy((self.players.players, self.rules.state, self.rules.pending_check, self.current_node_id,
                         self.flag_facts, self.completed_once, self.reward_claims, self.clues.visited_nodes, self.clues.revealed_ids,
                         self.memory.turns, self.memory.events))

    def _restore_event_checkpoint(self, checkpoint) -> None:
        (players, self.rules.state, self.rules.pending_check, self.current_node_id, self.flag_facts,
         self.completed_once, self.reward_claims, self.clues.visited_nodes, self.clues.revealed_ids,
         self.memory.turns, self.memory.events) = checkpoint
        for key, saved in players.items():
            player = self.players.players[key]
            player.attributes.clear()
            player.attributes.update(saved.attributes)
            player.inventory.clear()
            player.inventory.update(saved.inventory)
            player.actions[:] = saved.actions
            player.item_instances[:] = saved.item_instances
            player.buffs[:] = saved.buffs

    def _emit_event(self, name: str, context: EvaluationContext, action_id: str | None = None,
                    outcome: CheckOutcome | None = None, node_id: str | None = None) -> str:
        event = RuleEvent(name, context.actor_id, context.target_id, node_id or self.current_node_id, action_id,
                          outcome.branch_id if outcome else None, outcome.success if outcome else None,
                          dict(context.rolls))
        context.state.history.append(event)
        actor = self.players.players[context.actor_id]
        target = self.players.players[context.target_id]
        dice = context.dice("all")
        roll = dice[0] if len(dice) == 1 else None
        messages = []
        for rule in self.event_rules:
            if rule.event != name:
                continue
            if rule.when is not None and not evaluate_predicate(rule.when, roll, actor.attributes, target.attributes, context):
                continue
            changes, items = plan_effects(rule.effects, roll, actor, target, self.attribute_definitions, self.item_definitions,
                                          all_players=self.players.players, context=context)
            result = self.item_engine.apply(changes, items, actor.id, target.id, complete_action=False)
            messages.append(f"事件规则「{rule.name}」触发。{self._describe_lifecycle(result)}")
        return (" " + " ".join(messages)) if messages else ""

    def _counter_changes(self, context: EvaluationContext) -> str:
        changes = []
        for owner, values in context.state.counters.items():
            for key, value in values.items():
                before = self.rules.state.counters.get(owner, {}).get(key, 0)
                if value != before:
                    changes.append(f"{owner}.{key} {before} → {value}")
        return f" 计数器：{'、'.join(changes)}。" if changes else ""

    def _finish_events(self, context: EvaluationContext, source_node: str, action_id: str,
                       outcome: CheckOutcome | None = None) -> str:
        messages = []
        if outcome is not None:
            messages.append(self._emit_event("check_resolved", context, action_id, outcome, source_node))
            consecutive = HistoryValue(kind="historyCount", event="check_resolved", scope="actor", success=False, consecutive=True)
            if not outcome.success and context.history_count(consecutive) >= 2:
                messages.append(self._emit_event("consecutive_failure", context, action_id, outcome, source_node))
        if self.nodes[source_node].scene_id != self.current_node.scene_id:
            messages.append(self._emit_event("scene_enter", context, action_id, outcome))
        messages.append(self._emit_event("action_end", context, action_id, outcome))
        messages.append(self._counter_changes(context))
        self.rules.state = context.state
        return "".join(messages)

    @atomic_events
    def talk_npc(self, actor: str, npc_id: str, text: str) -> ActionResult:
        if self.pending_check or self.current_node.ending:
            return ActionResult("当前无法进行 NPC 对话。", False)
        player = self.players.find(actor)
        npc = next((npc for npc in self.current_npcs() if npc.id == npc_id), None)
        if player is None or npc is None or not text.strip():
            return ActionResult("玩家、NPC 或对话内容无效。", False)
        if player.id in self.away_players:
            return ActionResult("请先返回座位。", False)
        trust = self.npc_trust(npc)
        revealed = self.clues.reveal_from_npc(npc.id, self.flags) if trust >= npc.min_trust else ()
        message = self.public_text(f"{npc.name}：{npc.dialogue}" + self._reveal_message(revealed))
        player.actions.append(ActionRecord(f"talk:{npc.id}", self.current_node_id, player.id, message))
        self.memory.record_event(self.public_text(self.current_node.title), message, node_id=self.current_node_id, player_id=player.id)
        return ActionResult(message, True, npc_id=npc.id)

    @atomic_events
    def start_round(self, actor: str = "队伍") -> ActionResult:
        if self.pending_check is not None:
            return ActionResult("当前有待完成的检定，无法开始新回合。", False)
        if self.current_node.ending:
            return ActionResult("游戏已结束。", False)
        player = self.players.find(self.players.first_id if actor == "队伍" else actor)
        if player is None:
            return ActionResult("回合行动者不存在。", False)
        if player.id in self.away_players:
            return ActionResult("请先返回座位。", False)
        if self.module.round_policy == "party_actions" and self.rules.state.round_number:
            _, missing = self.round_participation()
            if missing:
                return ActionResult("本回合尚有玩家未完成行动，无法开始下一回合。", False)
        context = self.rules.context(player.id, player.id)
        context.state.round_number += 1
        message = f"第 {context.state.round_number} 回合开始，行动者：{player.role}。"
        message += self._emit_event("round_start", context) + self._counter_changes(context)
        self.rules.state = context.state
        message = self.public_text(message)
        self.memory.record_event(self.public_text(self.current_node.title), message, node_id=self.current_node_id, player_id=player.id)
        return ActionResult(message, True)

    def rule_status(self) -> str:
        counters = '\n'.join(f"{owner}.{key} = {value}" for owner, values in self.rules.state.counters.items() for key, value in values.items()) or "暂无计数器。"
        return self.public_text(f"回合：{self.rules.state.round_number}；规则事件：{len(self.rules.state.history)} 条。\n{counters}")

    def event_history(self) -> str:
        events = self.rules.state.history
        lines = [f"{index}. {event.event} | {self.players.players[event.actor_id].role} | {self.nodes[event.node_id].title}"
                 + (f" | {event.branch_id} | {event.rolls}" if event.branch_id else "")
                 for index, event in enumerate(events[-20:], start=max(1, len(events) - 19))]
        return self.public_text("\n".join(lines) or "暂无规则事件。")

    def _describe_lifecycle(self, result: LifecycleResult) -> str:
        return (" " + " ".join(result.messages) if result.messages else "") + self._describe_changes(result.attributes, result.items)

    def _describe_changes(self, attributes: tuple[AttributeChange, ...], items: tuple[ItemChange, ...]) -> str:
        changes = [
            f"{self.players.players[change.player_id].role}的{self.attribute_definitions[change.attribute_id].name} {change.before} → {change.after}"
            for change in attributes
        ]
        changes.extend(
            f"{self.players.players[change.player_id].role}的{self.item_definitions[change.item_id].name} {change.before} → {change.after}"
            for change in items
        )
        return f" 状态变化：{'、'.join(changes)}。" if changes else ""

    def _record_action(self, actor: PlayerState, target: PlayerState, action: StoryAction, message: str,
                       outcome: CheckOutcome | None = None, *, source_node: str) -> None:
        success = outcome is None or outcome.success
        reward = self.reward_key(action, actor.id, node_id=source_node)
        rewarded = False
        if outcome is not None and not outcome.success:
            rule = outcome.check.rule
            branch = next((branch for branch in rule.branches if branch.id == outcome.branch_id), None)
            effects = branch.effects if branch else rule.on_failure
            route = action.outcomes.get(outcome.branch_id)
            rewarded = any(isinstance(effect, ItemEffect) and effect.operation == "gain" for effect in effects)
            if action.reward_policy not in (None, "repeatable"):
                rewarded = rewarded or any(change.after > change.before for change in outcome.changes)
                rewarded = rewarded or bool(route.grant_buffs if route else action.failure_grant_buffs)
        if action.once and (success or rewarded or action.once_on_failure):
            self.completed_once.add((source_node, action.id))
        if reward is not None and (success or rewarded):
            self.reward_claims.add(reward)
        actor.actions.append(ActionRecord(action.id, source_node, target.id, message,
                                          outcome.check.id if outcome else None,
                                          outcome.dice_result if outcome else None,
                                          outcome.success if outcome else None,
                                          outcome.branch_id if outcome else None,
                                          outcome.check.rolls if outcome else {}))
        location = f"{actor.role} · {self.nodes[source_node].title} → {self.current_node.title}"
        self.memory.record_event(self.public_text(location), self.public_text(message), node_id=source_node, player_id=actor.id)

    def _transition(self, target_node: str, flags: list[str], message: str) -> tuple[HiddenClue, ...]:
        for flag in flags:
            self.flag_facts.setdefault(flag, message)
        self.current_node_id = target_node
        return self.clues.update(target_node, self.flags)

    def attribute_status(self) -> str:
        status = self.players.status()
        lifecycle_status = self.item_engine.status()
        return self.public_text(f"{status}\n{lifecycle_status}" if lifecycle_status else status)

    def narration_context(self, result: ActionResult | None = None) -> str:
        """只将当前节点的公开内容和本轮处理结果发送给 KP。"""
        node = self.current_node
        actions = "、".join(action.name for action in self.current_actions) or "无"
        known_facts = "\n".join(dict.fromkeys(self.flag_facts.values())) or "暂无已记录线索。"
        context = (
            f"当前节点：{node.title}\n"
            f"当前场景：{node.description}\n"
            f"本节点预设行动：{actions}\n"
            f"本地已确认的线索：\n{known_facts}\n"
            f"已公开隐藏线索：\n{self.clues.public_clues()}\n"
            f"是否已达到结局：{'是' if node.ending else '否'}\n"
        )
        context += f"角色当前属性与背包：\n{self.attribute_status()}\n"
        if self.current_npcs():
            context += "当前 NPC：\n" + "\n".join(f"{npc.name}（{npc.personality}），公开台词：{npc.dialogue}" for npc in self.current_npcs()) + "\n"
        context += f"本地规则状态：\n{self.rule_status()}\n"
        if result is not None:
            context += f"本地程序本轮处理结果：{result.message}\n"
        if self.pending_check is not None:
            check = self.pending_check
            context += (
                f"正在等待{check.name}：每人 {check.dice_label}，"
                f"判定条件 {check.condition_text}。已提交：{check.rolls}；待提交玩家：{check.next_roller}，行动尚未结算。\n"
            )
            context += f"行动者 ID：{check.actor_id}，目标 ID：{check.target_id}。\n"
        else:
            context += "当前没有等待掷骰的检定。\n"
        return self.public_text(context)
