from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Integer = Annotated[int, Field(strict=True)]
DiceSides = Annotated[int, Field(strict=True, ge=2, le=100)]
EventType = Literal["round_start", "action_end", "scene_enter", "check_resolved", "consecutive_failure"]


class RuleModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AttributeDefinition(RuleModel):
    id: Text
    name: Text
    default: Integer
    minimum: Integer = Field(alias="min")
    maximum: Integer = Field(alias="max")

    @model_validator(mode="after")
    def validate_bounds(self) -> AttributeDefinition:
        if not self.minimum <= self.default <= self.maximum:
            raise ValueError("属性默认值必须位于 min 和 max 之间。")
        return self


class ItemDefinition(RuleModel):
    id: Text
    name: Text
    description: str = ""
    rule_text: Text | None = Field(alias="ruleText", default=None)


class ItemRequirement(RuleModel):
    item_id: Text = Field(alias="itemId")
    quantity: int = Field(default=1, gt=0, strict=True)
    target: Literal["actor", "target"] = "actor"


class AttributeRequirement(RuleModel):
    attribute_id: Text = Field(alias="attributeId")
    operator: Literal[">=", "<=", ">", "<", "==", "!="]
    value: Integer
    target: Literal["actor", "target"] = "actor"


class RuleExample(RuleModel):
    actor: Text
    target: Text | None = None
    rolls: dict[Text, list[Integer]]
    expected_branch: Text = Field(alias="expectedBranch")
    expected_attributes: dict[Text, dict[Text, Integer]] = Field(alias="expectedAttributes", default_factory=dict)


class NaturalRule(RuleModel):
    id: Text
    name: Text
    text: Text
    examples: list[RuleExample] = Field(default_factory=list)


class RollValue(RuleModel):
    kind: Literal["roll"]


class ConstantValue(RuleModel):
    kind: Literal["constant"]
    value: Integer


class AttributeValue(RuleModel):
    kind: Literal["attribute"]
    attribute_id: Text = Field(alias="attributeId")
    target: Literal["actor", "target"] = "actor"


class DiceAggregate(RuleModel):
    kind: Literal["diceAggregate"]
    scope: Literal["all", "actor", "target"] = "all"
    operation: Literal["sum", "max", "min", "count"]


class DiceValue(RuleModel):
    kind: Literal["die"]
    scope: Literal["all", "actor", "target"] = "all"
    index: int = Field(ge=1, strict=True)


class StateValue(RuleModel):
    kind: Literal["state"]
    store: Literal["counter", "variable"]
    scope: Literal["global", "actor", "target"] = "global"
    key: Text


class HistoryValue(RuleModel):
    kind: Literal["historyCount"]
    event: EventType
    scope: Literal["all", "actor", "target"] = "all"
    success: bool | None = None
    branch_id: Text | None = Field(alias="branchId", default=None)
    action_id: Text | None = Field(alias="actionId", default=None)
    node_id: Text | None = Field(alias="nodeId", default=None)
    consecutive: bool = False


class Calculation(RuleModel):
    kind: Literal["calculation"]
    operator: Literal["+", "-", "*", "//", "%", "max", "min"]
    left: Expression
    right: Expression


Expression = Annotated[RollValue | ConstantValue | AttributeValue | DiceAggregate | DiceValue | StateValue | HistoryValue | Calculation, Field(discriminator="kind")]
Calculation.model_rebuild()


class Condition(RuleModel):
    kind: Literal["compare"] = "compare"
    left: Expression
    operator: Literal[">=", "<=", ">", "<", "==", "!="]
    right: Expression


class AllCondition(RuleModel):
    kind: Literal["and"]
    conditions: list[Predicate] = Field(min_length=1)


class AnyCondition(RuleModel):
    kind: Literal["or"]
    conditions: list[Predicate] = Field(min_length=1)


class NotCondition(RuleModel):
    kind: Literal["not"]
    condition: Predicate


Predicate = Condition | AllCondition | AnyCondition | NotCondition
AllCondition.model_rebuild()
AnyCondition.model_rebuild()
NotCondition.model_rebuild()


class AttributeEffect(RuleModel):
    attribute_id: Text = Field(alias="attributeId")
    operation: Literal["add", "set", "multiply"]
    value: Expression
    target: Literal["actor", "target", "all"] = "actor"


class ItemEffect(RuleModel):
    item_id: Text = Field(alias="itemId")
    operation: Literal["gain", "consume"]
    quantity: int = Field(gt=0, strict=True)
    target: Literal["actor", "target", "all"] = "actor"


class StateEffect(RuleModel):
    kind: Literal["state"]
    store: Literal["counter", "variable"]
    key: Text
    scope: Literal["global", "actor", "target", "all"] = "global"
    operation: Literal["add", "set", "multiply"]
    value: Expression


Effect = AttributeEffect | ItemEffect | StateEffect


class RuleBranch(RuleModel):
    id: Text
    label: Text
    success: bool
    when: Predicate | None = None
    effects: list[Effect] = Field(default_factory=list)


class ExecutableRule(RuleModel):
    id: Text
    name: Text
    dice_sides: DiceSides | None = Field(alias="diceSides", default=None)
    dice_spec: tuple[DiceSides, ...] | None = Field(alias="diceSpec", default=None, min_length=1, max_length=20)
    dice_count: int = Field(alias="diceCount", default=1, ge=1, le=20, strict=True)
    roll_target: Literal["actor", "target", "all"] = Field(alias="rollTarget", default="actor")
    prepare: list[StateEffect] = Field(default_factory=list)
    condition: Predicate | None = None
    on_success: list[Effect] = Field(alias="onSuccess", default_factory=list)
    on_failure: list[Effect] = Field(alias="onFailure", default_factory=list)
    branches: list[RuleBranch] = Field(default_factory=list)
    requires_items: list[ItemRequirement] = Field(alias="requiresItems", default_factory=list)
    requires_attributes: list[AttributeRequirement] = Field(alias="requiresAttributes", default_factory=list)

    @property
    def dice_slots(self) -> tuple[int, ...]:
        return self.dice_spec if self.dice_spec is not None else (self.dice_sides,) * self.dice_count

    @model_validator(mode="after")
    def validate_branches(self):
        if (self.dice_sides is None) == (self.dice_spec is None):
            raise ValueError("请指定 diceSides 或 diceSpec，二选一。")
        if self.dice_spec is not None and self.dice_count != 1:
            raise ValueError("使用 diceSpec 时，骰子数量由列表决定。")
        if any(effect.store != "variable" for effect in self.prepare):
            raise ValueError("检定 prepare 阶段仅允许设置本次行动的临时变量。")
        if self.branches:
            if self.condition is not None or self.on_success or self.on_failure:
                raise ValueError("多结果分支与传统 condition/onSuccess/onFailure 不可同时定义。")
            if len({branch.id for branch in self.branches}) != len(self.branches):
                raise ValueError("检定分支 ID 重复。")
            if self.branches[-1].when is not None or any(branch.when is None for branch in self.branches[:-1]):
                raise ValueError("多结果分支必须按优先级排列，且仅最后一个分支可以无条件兜底。")
        elif self.condition is None:
            raise ValueError("检定必须定义条件或多结果分支。")
        return self


class EventRule(RuleModel):
    kind: Literal["event"] = "event"
    id: Text
    name: Text
    event: EventType
    when: Predicate | None = None
    effects: list[Effect] = Field(min_length=1)


CompiledRule = ExecutableRule | EventRule


class UnsupportedRule(RuleModel):
    id: Text
    reason: Text


class ParsedRules(RuleModel):
    rules: list[ExecutableRule]
    event_rules: list[EventRule] = Field(alias="eventRules", default_factory=list)
    unsupported: list[UnsupportedRule]
