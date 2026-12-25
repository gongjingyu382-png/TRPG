"""Typed public HTTP responses and persisted operation results."""
from typing import Literal

from pydantic import BaseModel, Field
from rule_schema import CompiledRule
from item_schema import ParsedLifecycle


class RoleSummary(BaseModel):
    id: str
    name: str
    description: str = ""
    resourceId: str | None = None
    attributes: dict[str, int] = Field(default_factory=dict)
    inventory: dict[str, int] = Field(default_factory=dict)


class ModuleSummary(BaseModel):
    id: str
    title: str
    moduleVersion: str
    minPlayers: int
    maxPlayers: int
    roles: list[RoleSummary]
    defaultDifficulty: str
    difficulties: dict[str, str]
    attributeDefinitions: list["AttributeInfo"] = Field(default_factory=list)
    itemDefinitions: list["ItemInfo"] = Field(default_factory=list)


class ModuleReport(BaseModel):
    valid: bool
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    module: ModuleSummary | None = None
    prepared: bool = False
    ruleCount: int = 0
    itemCount: int = 0
    buffCount: int = 0
    diceSides: list[int] = Field(default_factory=list)
    compiledRules: dict[str, CompiledRule] | None = None
    compiledLifecycle: ParsedLifecycle | None = None


class AttributeInfo(BaseModel):
    id: str
    name: str
    min: int
    max: int
    default: int


class ItemInfo(BaseModel):
    id: str
    name: str
    description: str = ""
    resourceId: str | None = None
    trigger: str | None = None
    target: str | None = None
    charges: int | None = None


class BuffInfo(BaseModel):
    id: str
    name: str
    resourceId: str | None = None
    durationUnit: str
    durationCount: int | None = None


class ItemState(BaseModel):
    id: str
    itemId: str
    remaining: int | None
    usable: bool
    targetIds: list[str]


class BuffState(BaseModel):
    id: str
    buffId: str
    remaining: int | None


class PlayerView(BaseModel):
    id: str
    role: str
    seatIndex: int
    presence: Literal["present", "away"] = "present"
    description: str = ""
    resourceId: str | None = None
    attributes: dict[str, int]
    effectiveAttributes: dict[str, int]
    inventory: dict[str, int]
    items: list[ItemState]
    buffs: list[BuffState]


class NodeView(BaseModel):
    id: str
    title: str
    sceneId: str
    resourceId: str | None = None
    description: str
    ending: bool


class Availability(BaseModel):
    enabled: bool
    reason: str | None = None
    targetIds: list[str] = Field(default_factory=list)


class ActionView(BaseModel):
    id: str
    name: str
    targetMode: str
    completed: bool
    rewardClaimedBy: list[str]
    availability: dict[str, Availability]
    queueAvailability: dict[str, Availability] = Field(default_factory=dict)
    requiresDice: bool


class NPCView(BaseModel):
    id: str
    name: str
    personality: str
    trust: int
    resourceId: str | None = None


class ClueView(BaseModel):
    id: str
    title: str
    content: str


class CheckView(BaseModel):
    id: str
    queueEntryId: str | None = None
    actionId: str
    name: str
    actorId: str | None
    targetId: str | None
    diceSides: int | None
    diceCount: int
    diceSpec: list[int]
    condition: str
    participants: list[str]
    submitted: dict[str, list[int]]
    waiting: list[str]


class CheckResult(BaseModel):
    id: str
    branchId: str
    success: bool
    rolls: dict[str, list[int]]
    actorId: str | None = None
    targetId: str | None = None
    actionId: str | None = None
    diceSides: int | None = None
    diceSpec: list[int] = Field(default_factory=list)


EventKind = Literal["node_changed", "scene_changed", "attribute_changed", "effective_attribute_changed",
                  "inventory_changed", "item_changed", "buff_changed", "clue_revealed", "round_started",
                  "check_requested", "dice_submitted", "check_resolved", "check_cancelled", "game_ended",
                  "check_queued", "check_queue_removed", "presence_changed"]


class GameEvent(BaseModel):
    kind: EventKind
    entityId: str
    playerId: str | None = None
    definitionId: str | None = None
    before: int | str | bool | None = None
    after: int | str | bool | None = None
    rolls: list[int] | None = None
    label: str | None = None
    effectResourceId: str | None = None


class OperationResult(BaseModel):
    sequence: int
    operation: str
    queueEntryId: str | None = None
    playerId: str | None = None
    actionId: str | None = None
    itemId: str | None = None
    npcId: str | None = None
    targetId: str | None = None
    status: Literal["applied", "blocked", "awaiting_dice", "dice_recorded", "check_resolved", "waiting_for_ai", "queued"]
    applied: bool
    message: str
    check: CheckResult | None = None
    events: list[GameEvent] = Field(default_factory=list)
    intentPending: bool = False


class PendingIntentView(BaseModel):
    playerId: str
    text: str
    targetId: str | None


class RoundView(BaseModel):
    policy: str
    acted: list[str]
    waiting: list[str]
    canStart: bool


class CheckQueueEntryView(BaseModel):
    id: str
    playerId: str
    actionId: str
    targetId: str | None = None
    nodeId: str


class GameStateResponse(BaseModel):
    gameId: str
    revision: int
    moduleId: str
    moduleVersion: str
    moduleTitle: str
    difficulty: str
    offline: bool
    phase: Literal["ready", "awaiting_dice", "waiting_for_ai", "narrating", "ended"]
    busy: bool = False
    activePlayerIds: list[str] = Field(default_factory=list)
    node: NodeView
    players: list[PlayerView]
    attributeDefinitions: list[AttributeInfo]
    itemDefinitions: list[ItemInfo]
    buffDefinitions: list[BuffInfo]
    actions: list[ActionView]
    npcs: list[NPCView]
    clues: list[ClueView]
    checkQueue: list[CheckQueueEntryView] = Field(default_factory=list)
    pendingCheck: CheckView | None
    lastCheck: CheckResult | None = None
    round: int
    roundState: RoundView
    counters: str
    lastNarration: str | None
    pendingNarration: bool
    retryNarration: bool
    pendingIntent: PendingIntentView | None
    historyCount: int
    operationCount: int
    lastResult: OperationResult | None = None
    result: OperationResult | None = None


class GameSummary(BaseModel):
    gameId: str
    revision: int
    updatedAt: str
    moduleId: str
    moduleVersion: str
    moduleTitle: str
    difficulty: str
    roleCount: int
    ended: bool


class HistoryTurn(BaseModel):
    index: int
    playerId: str | None
    npcId: str | None
    nodeId: str | None
    timestamp: str | None
    text: str
    narration: str
    result: str | None


class HistoryResponse(BaseModel):
    total: int
    offset: int
    turns: list[HistoryTurn]


class EventResponse(BaseModel):
    total: int
    afterSequence: int
    operations: list[OperationResult]


class ErrorResponse(BaseModel):
    code: str
    message: str
    detail: str | dict | list[dict]


ModuleSummary.model_rebuild()
ModuleReport.model_rebuild()
