from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import sqlite3
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from api_contract import OperationResult
from item_schema import ParsedLifecycle
from kp_config import Difficulty, ModuleConfig
from memory_manager import MemoryEvent, MemoryTurn
from player_manager import PlayerState
from rule_engine import PendingCheck, legacy_rule, valid_rolls
from rule_schema import CompiledRule, ExecutableRule, ItemEffect
from rule_runtime import RuleState
from story_manager import QueuedCheck, StoryManager


SAVE_DB = Path(__file__).parent / "data" / "saves" / "games.sqlite3"


class NarrationJob(BaseModel):
    text: str
    fallback: str
    result_message: str | None = None
    npc_id: str | None = None
    turn_index: int = Field(ge=0, strict=True)
    player_id: str | None = None
    node_id: str | None = None
    timestamp: str | None = None


class IntentJob(BaseModel):
    player_id: str
    text: str
    target_id: str | None = None
    node_id: str


class GameSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    module: ModuleConfig
    difficulty: Difficulty
    compiled_rules: dict[str, CompiledRule]
    lifecycle: ParsedLifecycle
    current_node_id: str
    flag_facts: dict[str, str]
    completed_once: set[tuple[str, str]]
    reward_claims: set[tuple[str, str, int]] = Field(default_factory=set)
    visited_nodes: set[str]
    revealed_clues: set[str]
    players: list[PlayerState]
    selected_roles: list[str] | None = None
    memory_turns: list[MemoryTurn]
    memory_events: list[MemoryEvent]
    pending_check: PendingCheck | None = None
    away_players: set[str] = Field(default_factory=set)
    check_queue: list[QueuedCheck] = Field(default_factory=list)
    pending_narration: NarrationJob | None = None
    pending_intent: IntentJob | None = None
    retry_narration: NarrationJob | None = None
    rule_state: RuleState = Field(default_factory=RuleState)
    ai_paused: bool = False
    operation_results: list[OperationResult] = Field(default_factory=list)

    @classmethod
    def capture(cls, story: StoryManager, difficulty: Difficulty, pending: NarrationJob | None = None,
                retry: NarrationJob | None = None, ai_paused: bool = False, intent: IntentJob | None = None, operations: list[OperationResult] | None = None) -> "GameSnapshot":
        return cls(
            module=story.module, difficulty=difficulty, compiled_rules=story.compiled_rules,
            lifecycle=story.lifecycle, current_node_id=story.current_node_id,
            flag_facts=story.flag_facts, completed_once=story.completed_once, reward_claims=story.reward_claims,
            visited_nodes=story.clues.visited_nodes, revealed_clues=story.clues.revealed_ids,
            players=list(story.players.players.values()), selected_roles=story.selected_roles, memory_turns=story.memory.turns,
            memory_events=story.memory.events, pending_check=story.pending_check,
            away_players=story.away_players, check_queue=story.check_queue,
            pending_narration=pending, retry_narration=retry, pending_intent=intent,
            rule_state=story.rules.state, ai_paused=ai_paused, operation_results=operations or [],
        )

    def restore(self) -> StoryManager:
        story = StoryManager(self.module, self.compiled_rules, self.lifecycle, initialize=False, selected_roles=self.selected_roles)
        if self.current_node_id not in story.nodes or self.current_node_id not in self.visited_nodes:
            raise ValueError("存档的当前剧情节点无效。")
        if self.visited_nodes - set(story.nodes):
            raise ValueError("存档包含不存在的已访问节点。")
        start_node = self.module.start_node or "opening"
        if start_node not in self.visited_nodes:
            raise ValueError("存档缺少起始节点的访问记录。")

        expected_once = {(node.id, action.id) for node in story.nodes.values() for action in [*node.actions, *story.free_actions(node)] if action.once}
        if not self.completed_once.issubset(expected_once):
            raise ValueError("存档包含未知的一次性行动。")
        expected_flags = set()
        for node in story.nodes.values():
            for action in node.actions:
                expected_flags.update(action.set_flags)
                expected_flags.update(action.failure_set_flags)
                for route in action.outcomes.values():
                    expected_flags.update(route.set_flags)
                if action.check is not None:
                    expected_flags.update(action.check.failure_set_flags)
        if set(self.flag_facts) - expected_flags:
            raise ValueError("存档包含未知剧情标记。")
        expected_clues = {
            clue.id for clue in self.module.hidden_clues
            if set(clue.requires_flags).issubset(self.flag_facts)
            and set(clue.requires_visited_nodes).issubset(self.visited_nodes)
        }
        automatic = {clue.id for clue in self.module.hidden_clues if clue.reveal_by_npc is None}
        if not expected_clues.intersection(automatic).issubset(self.revealed_clues) or not self.revealed_clues.issubset(expected_clues):
            raise ValueError("存档的隐藏线索状态与剧情条件不一致。")

        self._validate_players(story)
        story.players.players = {player.id: deepcopy(player) for player in self.players}
        story.current_node_id = self.current_node_id
        story.flag_facts = dict(self.flag_facts)
        story.completed_once = set(self.completed_once)
        story.clues.visited_nodes = set(self.visited_nodes)
        story.clues.revealed_ids = set(self.revealed_clues)
        story.memory.turns = list(self.memory_turns)
        story.memory.events = list(self.memory_events)
        self._validate_pending_check(story)
        story.rules.pending_check = self.pending_check
        if self.away_players - story.players.players.keys():
            raise ValueError("存档包含未知的离席角色。")
        queued_players = {entry.player_id for entry in self.check_queue}
        if (len(queued_players) != len(self.check_queue)
                or len({entry.id for entry in self.check_queue}) != len(self.check_queue)
                or queued_players - story.players.players.keys()
                or queued_players & self.away_players
                or any(entry.node_id not in story.nodes or (entry.target_id is not None
                       and entry.target_id not in story.players.players) for entry in self.check_queue)):
            raise ValueError("存档中的检定队列无效。")
        story.away_players = set(self.away_players)
        story.check_queue = list(self.check_queue)
        story.rules.state = deepcopy(self.rule_state)
        story.reward_claims = set(self.reward_claims)
        if "reward_claims" not in self.model_fields_set:
            # Older saves can recover successful item-reward claims from action records.
            for player in story.players.players.values():
                for record in player.actions:
                    node = story.nodes[record.node_id]
                    action = next((a for a in [*node.actions, *story.free_actions(node)] if a.id == record.action_id), None)
                    if action is None:
                        continue
                    awarded = record.success is not False
                    if not awarded:
                        rule = story.compiled_rules.get(action.rule_id)
                        if isinstance(rule, ExecutableRule):
                            branch = next((branch for branch in rule.branches if branch.id == record.branch_id), None)
                            effects = branch.effects if branch else rule.on_failure
                            awarded = any(isinstance(effect, ItemEffect) and effect.operation == "gain" for effect in effects)
                    if awarded:
                        key = story.reward_key(action, player.id, node_id=node.id)
                        if key is not None:
                            story.reward_claims.add(key)
        allowed_claims = set()
        for node in story.nodes.values():
            for action in [*node.actions, *story.free_actions(node)]:
                for player_id in story.players.players:
                    key = story.reward_key(action, player_id, node_id=node.id)
                    if key is not None:
                        allowed_claims.add((key[0], key[1], key[2] >= 0))
        if any((reward, owner, round_number >= 0) not in allowed_claims or round_number < -1
               or round_number > story.rules.state.round_number for reward, owner, round_number in story.reward_claims):
            raise ValueError("存档中的奖励领取范围无效。")
        if self.pending_intent and (self.pending_intent.node_id != story.current_node_id
                or self.pending_intent.player_id not in story.players.players
                or (self.pending_intent.target_id is not None and self.pending_intent.target_id not in story.players.players)
                or self.pending_check or self.pending_narration or self.retry_narration):
            raise ValueError("存档中的待识别行动无效。")
        if story.rules.state.round_number < 0 or any(owner not in ("global", *story.players.players) for owner in story.rules.state.counters):
            raise ValueError("存档中的规则计数器或回合状态无效。")
        if any(event.actor_id not in story.players.players or event.target_id not in story.players.players or event.node_id not in story.nodes for event in story.rules.state.history):
            raise ValueError("存档包含无效的规则事件。")

        if self.pending_narration and self.retry_narration:
            raise ValueError("存档包含互相冲突的待处理叙事。")
        if self.pending_narration and self.pending_narration.turn_index != len(self.memory_turns):
            raise ValueError("存档的待回复叙事与记忆进度不一致。")
        if self.retry_narration and self.retry_narration.turn_index != len(self.memory_turns) - 1:
            raise ValueError("存档的可重试叙事与记忆进度不一致。")
        if any(result.sequence != index for index, result in enumerate(self.operation_results, start=1)):
            raise ValueError("存档中的操作事件编号不连续。")
        return story

    def _validate_players(self, story: StoryManager) -> None:
        players = {player.id: player for player in self.players}
        if len(players) != len(self.players) or set(players) != set(story.players.players):
            raise ValueError("存档的玩家列表与剧本不一致。")
        instance_ids: set[str] = set()
        check_ids: set[str] = set()
        for player in players.values():
            if player.role != story.players.players[player.id].role or set(player.attributes) != set(story.attribute_definitions):
                raise ValueError("存档中的角色或属性定义不匹配。")
            for key, value in player.attributes.items():
                definition = story.attribute_definitions[key]
                if type(value) is not int or not definition.minimum <= value <= definition.maximum:
                    raise ValueError("存档中的角色属性超出范围。")
            if any(key not in story.item_definitions or type(value) is not int or value <= 0 for key, value in player.inventory.items()):
                raise ValueError("存档中的背包物品或数量无效。")

            counts: dict[str, int] = {}
            for instance in player.item_instances:
                definition = story.item_engine.definitions.get(instance.item_id)
                if instance.id in instance_ids or definition is None:
                    raise ValueError("存档中的物品实例重复或未定义。")
                instance_ids.add(instance.id)
                if definition.charges is None:
                    if instance.remaining is not None:
                        raise ValueError("不限次数物品的剩余次数无效。")
                elif (type(instance.remaining) is not int or not 0 <= instance.remaining <= definition.charges
                      or (instance.remaining == 0 and definition.remove_when_exhausted)):
                    raise ValueError("存档中的物品剩余次数无效。")
                counts[instance.item_id] = counts.get(instance.item_id, 0) + 1
            expected = {key: value for key, value in player.inventory.items() if key in story.item_engine.definitions}
            if counts != expected:
                raise ValueError("存档的物品实例数量与背包不一致。")

            stacks: dict[str, int] = {}
            for buff in player.buffs:
                definition = story.item_engine.buffs.definitions.get(buff.buff_id)
                if buff.id in instance_ids or definition is None:
                    raise ValueError("存档中的 Buff 实例重复或未定义。")
                instance_ids.add(buff.id)
                duration = definition.duration.count
                if duration is None:
                    if buff.remaining is not None:
                        raise ValueError("永久 Buff 的持续时间无效。")
                elif type(buff.remaining) is not int or not 1 <= buff.remaining <= duration:
                    raise ValueError("存档中的 Buff 剩余时间无效。")
                stacks[buff.buff_id] = stacks.get(buff.buff_id, 0) + 1
                if stacks[buff.buff_id] > definition.max_stacks:
                    raise ValueError("存档中的 Buff 叠加层数超出范围。")

            for action in player.actions:
                if action.node_id not in story.nodes or action.target_id not in players:
                    raise ValueError("存档包含无效的玩家行动记录。")
                if action.check_id:
                    if action.check_id in check_ids:
                        raise ValueError("存档包含重复结算的检定记录。")
                    check_ids.add(action.check_id)
        if self.pending_check and self.pending_check.id in check_ids:
            raise ValueError("待处理检定已结算，不能再次提交骰点。")

    def _validate_pending_check(self, story: StoryManager) -> None:
        check = self.pending_check
        if check is None:
            return
        if check.node_id != story.current_node_id or check.actor_id not in story.players.players or check.target_id not in story.players.players:
            raise ValueError("存档中的待检定节点或玩家无效。")
        action = story.lookup_action(check.action_id)
        if action is None or (action.check is None and action.rule_id is None):
            raise ValueError("存档中的待检定行动无效。")
        expected = legacy_rule(action.check) if action.check is not None else story.compiled_rules[action.rule_id]
        if check.rule != expected or check.dice_sides != expected.dice_sides or check.actor != story.players.players[check.actor_id].role:
            raise ValueError("存档中的待检定规则与剧本不一致。")
        participants = tuple(story.players.players) if expected.roll_target == "all" else ((check.target_id,) if expected.roll_target == "target" else (check.actor_id,))
        if check.participants != participants or set(check.rolls) - set(participants) or check.next_roller is None:
            raise ValueError("存档中的待投骰玩家状态无效。")
        if any(not valid_rolls(values, expected.dice_slots) for values in check.rolls.values()):
            raise ValueError("存档包含超出范围的已提交骰点。")
        if (check.node_id, check.action_id) in story.completed_once:
            raise ValueError("存档的待检定行动已完成。")


class SaveStore:
    """SQLite 原子存档，多槽位及版本校验防止旧进度覆盖新进度。"""

    def __init__(self, path: Path = SAVE_DB):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as database, database:
            database.execute("CREATE TABLE IF NOT EXISTS saves (slot TEXT PRIMARY KEY, revision INTEGER NOT NULL, updated_at TEXT NOT NULL, payload TEXT NOT NULL)")

    @staticmethod
    def validate_slot(slot: str) -> str:
        if not 1 <= len(slot) <= 64 or not all(character.isalnum() or character in "_-" for character in slot):
            raise ValueError("存档名请使用 1 至 64 个字母、数字、下划线或连字符。")
        return slot

    def write(self, slot: str, snapshot: GameSnapshot, revision: int | None) -> int:
        self.validate_slot(slot)
        data = snapshot.model_dump_json(by_alias=True)
        updated = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(sqlite3.connect(self.path)) as database, database:
            if revision is None:
                try:
                    database.execute("INSERT INTO saves VALUES (?, 1, ?, ?)", (slot, updated, data))
                except sqlite3.IntegrityError as error:
                    raise ValueError(f"存档 {slot} 已存在，请使用其他名称或读档。") from error
                return 1
            cursor = database.execute("UPDATE saves SET revision=revision+1, updated_at=?, payload=? WHERE slot=? AND revision=?",
                                      (updated, data, slot, revision))
            if cursor.rowcount != 1:
                raise ValueError("该存档已经被其他会话更新，请重新读档或使用新存档名。")
            return revision + 1

    def read(self, slot: str) -> tuple[GameSnapshot, int]:
        self.validate_slot(slot)
        with closing(sqlite3.connect(self.path)) as database:
            row = database.execute("SELECT payload, revision FROM saves WHERE slot=?", (slot,)).fetchone()
        if row is None:
            raise ValueError(f"存档 {slot} 不存在。")
        try:
            return GameSnapshot.model_validate_json(row[0]), row[1]
        except ValidationError as error:
            raise ValueError("存档格式无效或版本不受支持。") from error

    def list(self) -> list[tuple[str, str, int]]:
        with closing(sqlite3.connect(self.path)) as database:
            return database.execute("SELECT slot, updated_at, revision FROM saves ORDER BY updated_at DESC, slot").fetchall()


class SaveSession:
    def __init__(self, story: StoryManager, difficulty: Difficulty, store: SaveStore, slot: str | None = None):
        self.story = story
        self.difficulty = difficulty
        self.store = store
        self.slot = store.validate_slot(slot or f"game_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}")
        self.revision: int | None = None
        self.pending_narration: NarrationJob | None = None
        self.pending_intent: IntentJob | None = None
        self.retry_narration: NarrationJob | None = None
        self.ai_paused = False
        self.operation_results: list[OperationResult] = []

    @classmethod
    def load(cls, store: SaveStore, slot: str) -> "SaveSession":
        snapshot, revision = store.read(slot)
        session = cls(snapshot.restore(), snapshot.difficulty, store, slot)
        session.revision = revision
        session.pending_narration = snapshot.pending_narration
        session.pending_intent = snapshot.pending_intent
        session.retry_narration = snapshot.retry_narration
        session.ai_paused = snapshot.ai_paused
        session.operation_results = list(snapshot.operation_results)
        return session

    def save(self, copy_slot: str | None = None) -> None:
        snapshot = GameSnapshot.capture(self.story, self.difficulty, self.pending_narration, self.retry_narration, self.ai_paused, self.pending_intent, self.operation_results)
        if copy_slot is not None and copy_slot != self.slot:
            self.store.write(copy_slot, snapshot, None)
        else:
            self.revision = self.store.write(self.slot, snapshot, self.revision)

    def begin_narration(self, text: str, fallback: str, result_message: str | None, *, npc_id: str | None = None, player_id: str | None = None) -> NarrationJob:
        if self.pending_narration is not None:
            raise ValueError("上一轮叙事尚未处理完成。")
        self.retry_narration = None
        self.pending_intent = None
        self.pending_narration = NarrationJob(text=text, fallback=fallback, result_message=result_message,
                                             turn_index=len(self.story.memory.turns), npc_id=npc_id, player_id=player_id,
                                             node_id=self.story.current_node_id, timestamp=datetime.now(timezone.utc).isoformat())
        self.save()
        return self.pending_narration

    def finish_narration(self, narration: str, *, retryable: bool) -> None:
        job = self.pending_narration
        if job is None or job.turn_index != len(self.story.memory.turns):
            raise ValueError("没有可以完成的待处理叙事。")
        self.story.memory.record_turn(job.text, narration, player_id=job.player_id, npc_id=job.npc_id,
                                      node_id=job.node_id, result=job.result_message, timestamp=job.timestamp)
        self.pending_narration = None
        self.retry_narration = job if retryable else None
        self.save()

    def replace_fallback(self, narration: str) -> None:
        job = self.retry_narration
        if job is None or job.turn_index != len(self.story.memory.turns) - 1:
            raise ValueError("没有可重新生成的当前叙事。")
        self.story.memory.turns.pop()
        self.story.memory.record_turn(job.text, narration, player_id=job.player_id, npc_id=job.npc_id,
                                      node_id=job.node_id, result=job.result_message, timestamp=job.timestamp)
        self.retry_narration = None
        self.save()
