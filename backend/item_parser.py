import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

from item_schema import BuffGrant, ParsedLifecycle
from kp_config import ModuleConfig
from rule_engine import validate_effects, walk_expression
from rule_schema import StateValue, HistoryValue
from clue_manager import ClueManager


CACHE_DIR = Path(__file__).parent / "data" / "generated_items"


def source_data(module: ModuleConfig) -> dict:
    return {
        "formatVersion": 1,
        "moduleId": module.id,
        "attributes": [attribute.model_dump(by_alias=True) for attribute in module.attributes],
        "items": [item.model_dump(by_alias=True) for item in module.items if item.rule_text is not None],
        "buffDefinitions": [buff.model_dump(exclude_defaults=True, by_alias=True) for buff in module.buff_definitions],
        "checkRules": [{"id": rule.id, "name": rule.name} for rule in module.rule_definitions],
    }


def build_messages(module: ModuleConfig) -> list[dict[str, str]]:
    instruction = """你是跑团物品和 Buff 规则解析器。只返回一个 JSON 对象：{"items":[],"buffs":[],"unsupported":[]}。
忠实解析输入的 ruleText 和 buffDefinitions.text，保留各自 id/name，不添加未声明效果或随意改变数值。
1. 物品字段：id、name、trigger、charges（正整数或 null 表示不限次数）、removeWhenExhausted（布尔值）、target（self/other/any）、effects（数组）。
trigger 只能是 manual（主动使用）、on_gain（取得时立即触发，必须 charges=1 且耗尽移除）、after_check（持有者完成检定）、after_action（持有者完成行动）、before_damage（属性受伤害前）、on_damage（属性实际降低后）、passive（持有时持续属性加成）。自动触发物品 target 必须为 self，只有 manual 可选择 other 或 any。有限次数每次触发减 1，耗尽时按 removeWhenExhausted 处理。
after_check 可配置 checkRuleId（输入中的规则 ID，可省略表示任意检定）、checkOutcome（any/success/failure，默认 any）。
before_damage 与 on_damage 必须配置 damageAttributeId（受伤害的属性 ID）；before_damage 仅支持 preventDamage（正整数减伤或字符串 all 免疫）且 effects=[]。on_damage 可配置属性或 Buff 效果；对已经发生的数值减少触发。
passive 必须 charges=null、effects=[]、modifiers=[{"attributeId":"属性ID","amount":整数}]，表示持有每件时的临时加减值。
2. 普通 effects 数组中的元素只能是属性效果，如 {"attributeId":"hp","operation":"add","value":{"kind":"constant","value":3},"target":"target"}，或授予 Buff，如 {"buffId":"已定义Buff ID","target":"target"}。target 可为 actor（持有者）或 target（所选目标）。属性效果仅支持 add/set/multiply、整数常量与已定义属性表达式；计算可用 +、-、*、//（明确要求向下取整时），生命周期效果不得引用骰点。
3. Buff 的字段：id、name、duration（{"unit":"checks"或"actions","count":正整数}，或 {"unit":"permanent","count":null}）、stacking（refresh 刷新持续时间、stack 独立叠加、ignore 不重复）、maxStacks（正整数，非 stack 必须是1）、modifiers（数组，如 {"attributeId":"strength","amount":2}，仅影响检定读取的有效属性）、tickEffects（每次对应计时事件结束时对持有者执行属性效果的数组，永久 Buff 只能是持续属性修正）。新获得的 Buff 从下一次对应事件开始计时。
4. 不认识、缺数值或超出以上支持范围的规则写入 unsupported，例如 {"id":"原ID","reason":"无法实现的原因"}。不得自行发明规则类型、代码、属性ID、物品ID、Buff ID 或检定ID。
示例：一次性立即恢复 2 点生命值的物品为 {"id":"example","name":"示例","trigger":"on_gain","charges":1,"removeWhenExhausted":true,"target":"self","effects":[{"attributeId":"hp","operation":"add","value":{"kind":"constant","value":2},"target":"actor"}]}。此示例不是输入中的正式物品，不得照抄 id。"""
    return [{"role": "system", "content": instruction}, {"role": "user", "content": json.dumps(source_data(module), ensure_ascii=False)}]


def validate_lifecycle_effects(effects, attributes):
    validate_effects(effects, attributes, {}, allow_roll=False)
    for effect in effects:
        if any(isinstance(value, (StateValue, HistoryValue)) for value in walk_expression(effect.value)):
            raise ValueError("物品和 Buff 生命周期效果目前只允许常量及属性表达式。")


def validate_lifecycle(module: ModuleConfig, parsed: ParsedLifecycle) -> None:
    if parsed.unsupported:
        details = "；".join(f"{entry.id}：{entry.reason}" for entry in parsed.unsupported)
        raise ValueError(f"存在无法自动解析的物品或 Buff：{details}")
    expected_items = {item.id: item.name for item in module.items if item.rule_text is not None}
    expected_buffs = {buff.id: buff.name for buff in module.buff_definitions}
    items = {item.id: item for item in parsed.items}
    buffs = {buff.id: buff for buff in parsed.buffs}
    if len(items) != len(parsed.items) or set(items) != set(expected_items):
        raise ValueError("生成物品 ID 重复或与剧本定义不一致。")
    if len(buffs) != len(parsed.buffs) or set(buffs) != set(expected_buffs):
        raise ValueError("生成 Buff ID 重复或与剧本定义不一致。")

    attributes = {attribute.id: attribute for attribute in module.attributes}
    check_ids = {rule.id for rule in module.rule_definitions} | {"legacy_check"}
    for item in items.values():
        if item.name != expected_items[item.id]:
            raise ValueError(f"物品 {item.id} 名称发生改变。")
        if item.check_rule_id is not None and item.check_rule_id not in check_ids:
            raise ValueError(f"物品 {item.id} 引用未知检定规则。")
        if item.damage_attribute_id is not None and item.damage_attribute_id not in attributes:
            raise ValueError(f"物品 {item.id} 引用未知伤害属性。")
        if any(modifier.attribute_id not in attributes for modifier in item.modifiers):
            raise ValueError(f"物品 {item.id} 引用未知属性。")
        for effect in item.effects:
            if isinstance(effect, BuffGrant):
                if effect.buff_id not in buffs:
                    raise ValueError(f"物品 {item.id} 引用了未知 Buff {effect.buff_id}。")
            else:
                validate_lifecycle_effects([effect], attributes)
    for buff in buffs.values():
        if buff.name != expected_buffs[buff.id] or any(modifier.attribute_id not in attributes for modifier in buff.modifiers):
            raise ValueError(f"Buff {buff.id} 的名称或属性配置不合法。")
        validate_lifecycle_effects(buff.tick_effects, attributes)


def load_or_compile_items(module: ModuleConfig, module_path: Path,
                          request_json: Callable[[list[dict[str, str]]], str | None] | None = None,
                          *, refresh: bool = False) -> tuple[ParsedLifecycle, Path | None]:
    source = source_data(module)
    if not source["items"] and not source["buffDefinitions"]:
        return ParsedLifecycle(items=[], buffs=[], unsupported=[]), None
    fingerprint = hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    path = CACHE_DIR / f"{module_path.stem}-{fingerprint[:16]}.json"
    if path.exists() and not refresh:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.pop("sourceFingerprint", None) != fingerprint:
                raise ValueError("物品缓存与剧本不匹配。")
            parsed = ParsedLifecycle.model_validate(cached)
            validate_lifecycle(module, parsed)
            return parsed, path
        except (OSError, ValueError, TypeError, AttributeError):
            if request_json is None:
                raise ValueError("物品规则缓存无效，请先联网重新解析。") from None
    if request_json is None:
        raise ValueError("当前剧本没有 AI 物品/Buff 规则缓存，请先联网运行 --compile-rules。")
    if ClueManager(module.hidden_clues).contains_locked(json.dumps(source, ensure_ascii=False)):
        raise ValueError("物品/Buff 解析资料包含受保护的线索内容，请将秘密保存在隐藏线索配置中后再解析。")

    print(f"正在解析《{module.title}》的物品与 Buff 规则……", flush=True)
    messages = build_messages(module)
    for attempt in range(3):
        response = request_json(messages)
        if response is None:
            raise ValueError("AI 未返回物品规则，暂时无法开团。")
        try:
            if ClueManager(module.hidden_clues).contains_locked(response):
                raise ValueError("生成结果包含受保护的线索。")
            parsed = ParsedLifecycle.model_validate_json(response)
            validate_lifecycle(module, parsed)
            review = request_json([
                {"role": "system", "content": '审核物品/Buff 规则是否忠实于自然语言原文，检查触发时机、数值、目标和次数，返回 JSON {"valid":true,"issues":[]} 或 valid=false 和具体错误。'},
                {"role": "user", "content": json.dumps({"source": source, "compiled": parsed.model_dump(by_alias=True)}, ensure_ascii=False)},
            ])
            verdict = json.loads(review) if review else None
            if not isinstance(verdict, dict) or verdict.get("valid") is not True or verdict.get("issues") != []:
                raise ValueError("物品规则语义复核未通过：" + str(verdict))
            break
        except (ValueError, TypeError) as error:
            detail = str(error)
            messages = [*build_messages(module), {"role": "assistant", "content": response},
                        {"role": "user", "content": "修复校验错误后返回完整 JSON：" + detail[:4000]}]
    else:
        raise ValueError("物品/Buff 规则三次生成仍未通过验证：" + detail)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=CACHE_DIR, suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump({"sourceFingerprint": fingerprint, **parsed.model_dump(by_alias=True)}, file, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return parsed, path
