from dataclasses import dataclass
from typing import Literal

from pydantic import Field, model_validator

from rule_schema import AttributeEffect, RuleModel, Text


class AttributeModifier(RuleModel):
    attribute_id: Text = Field(alias="attributeId")
    amount: int = Field(strict=True)


class BuffGrant(RuleModel):
    buff_id: Text = Field(alias="buffId")
    target: Literal["actor", "target"] = "actor"


LifecycleEffect = AttributeEffect | BuffGrant


class BuffDuration(RuleModel):
    unit: Literal["checks", "actions", "permanent"]
    count: int | None = Field(default=None, gt=0, strict=True)

    @model_validator(mode="after")
    def validate_count(self):
        if (self.unit == "permanent") != (self.count is None):
            raise ValueError("有限持续时间必须配置正整数次数，永久状态不需要次数。")
        return self


class BuffBehavior(RuleModel):
    id: Text
    name: Text
    duration: BuffDuration
    stacking: Literal["refresh", "stack", "ignore"] = "refresh"
    max_stacks: int = Field(alias="maxStacks", default=1, gt=0, strict=True)
    modifiers: list[AttributeModifier] = Field(default_factory=list)
    tick_effects: list[AttributeEffect] = Field(alias="tickEffects", default_factory=list)

    @model_validator(mode="after")
    def validate_buff(self):
        if self.stacking != "stack" and self.max_stacks != 1:
            raise ValueError("refresh/ignore 型 Buff 的 maxStacks 必须是 1。")
        if self.duration.unit == "permanent" and self.tick_effects:
            raise ValueError("当前永久 Buff 仅支持持续属性修正。")
        return self


class ItemBehavior(RuleModel):
    id: Text
    name: Text
    trigger: Literal["manual", "on_gain", "after_check", "after_action", "before_damage", "on_damage", "passive"]
    charges: int | None = Field(default=None, gt=0, strict=True)
    remove_when_exhausted: bool = Field(alias="removeWhenExhausted", default=True)
    target: Literal["self", "other", "any"] = "self"
    effects: list[LifecycleEffect] = Field(default_factory=list)
    modifiers: list[AttributeModifier] = Field(default_factory=list)
    check_rule_id: Text | None = Field(alias="checkRuleId", default=None)
    check_outcome: Literal["any", "success", "failure"] = Field(alias="checkOutcome", default="any")
    damage_attribute_id: Text | None = Field(alias="damageAttributeId", default=None)
    prevent_damage: int | Literal["all"] | None = Field(alias="preventDamage", default=None)

    @model_validator(mode="after")
    def validate_trigger(self):
        if self.trigger != "manual" and self.target != "self":
            raise ValueError("自动触发物品的作用目标必须为持有者。")
        if self.trigger == "on_gain" and (self.charges != 1 or not self.remove_when_exhausted):
            raise ValueError("获得即生效的物品必须为一次性且使用后移除。")
        if self.trigger == "passive":
            if self.charges is not None or self.effects or not self.modifiers:
                raise ValueError("被动物品应只包含持有期间的属性修正。")
        elif self.modifiers:
            raise ValueError("物品的直接属性修正仅支持 passive；临时效果可授予 Buff。")
        if self.trigger != "after_check" and (self.check_rule_id is not None or self.check_outcome != "any"):
            raise ValueError("检定筛选条件仅适用于 after_check。")
        if self.trigger in ("before_damage", "on_damage"):
            if self.damage_attribute_id is None:
                raise ValueError("伤害触发需要指定受影响的属性。")
        elif self.damage_attribute_id is not None:
            raise ValueError("伤害属性筛选仅适用于伤害触发物品。")
        if self.trigger == "before_damage":
            if self.prevent_damage != "all" and (type(self.prevent_damage) is not int or self.prevent_damage <= 0):
                raise ValueError("伤害防护必须配置正整数或 all。")
            if self.effects:
                raise ValueError("伤害前防护仅支持减少或免疫伤害，其他效果可配置为伤害后触发。")
        elif self.prevent_damage is not None:
            raise ValueError("preventDamage 仅适用于 before_damage。")
        elif self.trigger != "passive" and not self.effects:
            raise ValueError("触发型物品必须定义效果。")
        return self


class UnsupportedLifecycle(RuleModel):
    id: Text
    reason: Text


class ParsedLifecycle(RuleModel):
    items: list[ItemBehavior]
    buffs: list[BuffBehavior]
    unsupported: list[UnsupportedLifecycle]


@dataclass
class ItemInstance:
    id: str
    item_id: str
    remaining: int | None


@dataclass
class BuffInstance:
    id: str
    buff_id: str
    remaining: int | None
