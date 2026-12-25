import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

from kp_config import ModuleConfig
from rule_engine import validate_event_rule, validate_rule_attributes
from rule_schema import CompiledRule, ParsedRules
from clue_manager import ClueManager
from rule_verifier import verify_check, verify_examples


CACHE_DIR = Path(__file__).parent / "data" / "generated_rules"
PARSER_VERSION = 1


def source_data(module: ModuleConfig) -> dict:
    data = {
        "formatVersion": PARSER_VERSION,
        "moduleId": module.id,
        "attributes": [item.model_dump(by_alias=True) for item in module.attributes],
        "ruleDefinitions": [item.model_dump(exclude_defaults=True, by_alias=True) for item in module.rule_definitions],
    }
    if module.items:
        data["items"] = [item.model_dump(exclude={"rule_text"}) for item in module.items]
    if module.event_definitions:
        data["eventDefinitions"] = [item.model_dump(exclude_defaults=True, by_alias=True) for item in module.event_definitions]
    return data


def build_messages(module: ModuleConfig) -> list[dict[str, str]]:
    example = {
        "rules": [{
            "id": "example_rule", "name": "示例检定", "diceSides": 6,
            "condition": {
                "left": {"kind": "calculation", "operator": "+", "left": {"kind": "roll"},
                         "right": {"kind": "attribute", "attributeId": "example_stat"}},
                "operator": ">=", "right": {"kind": "constant", "value": 10},
            },
            "onSuccess": [],
            "onFailure": [{"attributeId": "example_stat", "operation": "add", "value": {"kind": "constant", "value": -2}}],
            "requiresItems": [],
            "requiresAttributes": [],
        }],
        "eventRules": [], "unsupported": [],
    }
    instruction = (
        "你是跑团规则解析器，将 ruleDefinitions 检定规则和 eventDefinitions 事件规则忠实转换成 JSON。"
        "保留每条规则的 id 和 name，不猜测缺失数值、不添加原文没有的效果。"
        "只能引用 attributes 中已声明的属性 ID 和 items 中已声明的物品 ID。"
        '属性读取 target 是 actor（行动者，默认）或 target（所选目标）；属性/物品效果 target 可为 actor、target、all（全体玩家）。'
        '每条检定规则有 diceSides（2至100）、diceCount（每名投骰者骰子数，默认1）、rollTarget（actor/target/all，默认 actor）；全体各自投骰用 rollTarget=all；混合骰用有序 diceSpec 数组，如 [6,8]，此时省略 diceSides 和 diceCount。'
        '表达式种类为 {"kind":"roll"}、{"kind":"constant","value":整数}、'
        '{"kind":"attribute","attributeId":"属性ID"}、'
        '{"kind":"calculation","operator":"+","left":表达式,"right":表达式}，'
        '{"kind":"diceAggregate","scope":"all","operation":"max"}（scope=all/actor/target，operation=sum/min/max/count），'
        '{"kind":"die","scope":"all","index":1}（从1开始，按玩家和骰子提交顺序的固定玩家排列读取），'
        '{"kind":"state","store":"counter","scope":"global","key":"标识"}（store=counter/variable，scope=global/actor/target，未设置值为0），'
        '{"kind":"historyCount","event":"check_resolved","scope":"actor","success":false,"consecutive":true}（scope=all/actor/target，可选 success、branchId、actionId、nodeId、consecutive；先按事件/玩家/行动/节点筛选，再计算连续结果）。'
        "数学运算支持 +、-、*、//（明确向下取整）、%、max、min；多骰必须用 diceAggregate 或 die，不能用单骰 roll。"
        '比较条件为 {"left":表达式,"operator":">=","right":表达式}，支持 >=、<=、>、<、==、!=；'
        '逻辑条件为 {"kind":"and","conditions":[条件,条件]}、{"kind":"or","conditions":[条件,条件]}、{"kind":"not","condition":条件}，允许嵌套。'
        "效果 operation 只支持 add（减少用负数）、set、multiply；value 是表达式。"
        '物品效果 JSON 为 {"itemId":"已声明物品ID","operation":"gain"或"consume","quantity":正整数,"target":"actor"或"target"或"all"}。'
        '状态效果为 {"kind":"state","store":"counter","key":"标识","scope":"global","operation":"add","value":表达式}，支持 counter/variable、global/actor/target/all、add/set/multiply。counter 跨行动保存，variable 只在本次行动及其事件中有效。'
        '检定可用 prepare 数组在骰子收齐后、判定前计算临时变量；仅允许 store=variable 的状态效果。'
        '若原文明示必须持有某物品才能发起检定，将前置条件放入 requiresItems 数组，格式为 {"itemId":"物品ID","quantity":正整数,"target":"actor"或"target"}。没有明确前置条件时使用空数组。'
        '若原文明示发起检定前必须满足某个属性数值条件，放入 requiresAttributes 数组，格式为 {"attributeId":"属性ID","operator":">=","value":整数,"target":"actor"或"target"}，操作符与检定比较一致，没有明确条件时使用空数组。'
        '普通二分检定使用 condition、onSuccess、onFailure。多结果检定使用 branches 数组（不填 condition/onSuccess/onFailure），每项为 {"id":"critical_success","label":"大成功","success":true,"when":条件,"effects":[]}，按顺序首个匹配，只有最后一项的 when 为 null 兜底。'
        '事件定义生成 eventRules 数组，每项 {"id":"原ID","name":"原名称","event":"check_resolved","when":条件或null,"effects":[效果]}。event 支持 round_start、action_end、scene_enter、check_resolved、consecutive_failure（失败检定后触发）；历史查询包括本次已发生的检定事件。仅 check_resolved 和 consecutive_failure 可以引用本次骰点。'
        "同一个分支的效果按原文顺序执行；不生成剧情节点、具体玩家标识、代码或额外字段。"
        '如果规则存在歧义或无法使用这些能力表达，将其放入 unsupported 数组，格式 {"id":"规则ID","reason":"原因"}。'
        "只返回完整紧凑的 JSON 对象（不要 Markdown、不要额外解释），以下示例仅展示格式，具体规则完全依据用户输入：\n"
        + json.dumps(example, ensure_ascii=False)
    )
    return [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(source_data(module), ensure_ascii=False)},
    ]


def validate_generated_rules(module: ModuleConfig, parsed: ParsedRules) -> dict[str, CompiledRule]:
    if parsed.unsupported:
        details = "；".join(f"{entry.id}：{entry.reason}" for entry in parsed.unsupported)
        raise ValueError(f"存在无法自动解析的剧本规则：{details}")

    rules = {rule.id: rule for rule in parsed.rules}
    expected = {rule.id: rule.name for rule in module.rule_definitions}
    if len(rules) != len(parsed.rules) or set(rules) != set(expected):
        raise ValueError("AI 生成的规则 ID 与剧本定义不一致或存在重复。")
    events = {rule.id: rule for rule in parsed.event_rules}
    expected_events = {rule.id: rule.name for rule in module.event_definitions}
    if len(events) != len(parsed.event_rules) or set(events) != set(expected_events):
        raise ValueError("AI 生成的事件规则 ID 与剧本定义不一致或存在重复。")

    definitions = {attribute.id: attribute for attribute in module.attributes}
    items = {item.id: item for item in module.items}
    for rule in rules.values():
        if rule.name != expected[rule.id]:
            raise ValueError(f"AI 修改了规则 {rule.id} 的名称。")
        validate_rule_attributes(rule, definitions, items)
    for rule in events.values():
        if rule.name != expected_events[rule.id]:
            raise ValueError(f"AI 修改了事件规则 {rule.id} 的名称。")
        validate_event_rule(rule, definitions, items)
    for node in module.nodes:
        for action in node.actions:
            if action.outcomes:
                rule = rules[action.rule_id]
                valid = {branch.id for branch in rule.branches} if rule.branches else {"success", "failure"}
                if set(action.outcomes) - valid:
                    raise ValueError(f"行动 {action.id} 的剧情分支 ID 与生成规则不一致。")
    for rule in rules.values():
        verify_check(module, rule)
        verify_examples(module, rule)
    return {**rules, **events}


def load_or_compile_rules(
    module: ModuleConfig,
    module_path: Path,
    request_json: Callable[[list[dict[str, str]]], str | None] | None = None,
    *,
    refresh: bool = False,
) -> tuple[dict[str, CompiledRule], Path | None]:
    if not module.rule_definitions and not module.event_definitions:
        return {}, None

    source = json.dumps(source_data(module), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(source.encode("utf-8")).hexdigest()
    path = CACHE_DIR / f"{module_path.stem}-{fingerprint[:16]}.json"

    if path.exists() and not refresh:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.pop("sourceFingerprint", None) != fingerprint:
                raise ValueError("规则缓存与当前剧本版本不匹配。")
            return validate_generated_rules(module, ParsedRules.model_validate(cached)), path
        except (OSError, ValueError, AttributeError, TypeError):
            if request_json is None:
                raise ValueError("规则缓存无效，请联网重新生成规则。") from None
            print("规则缓存无效，正在重新生成。")

    if request_json is None:
        raise ValueError("当前剧本没有可用的 AI 规则缓存，请先联网运行 --compile-rules。")
    if ClueManager(module.hidden_clues).contains_locked(source):
        raise ValueError("规则解析资料包含受保护的线索内容，请将秘密保存在隐藏线索配置中后再解析。")

    print(f"正在解析《{module.title}》的自然语言规则……", flush=True)
    messages = build_messages(module)
    error_message = ""
    for attempt in range(3):
        result = request_json(messages)
        if result is None:
            raise ValueError("AI 未返回规则，暂时无法开团。")
        try:
            if ClueManager(module.hidden_clues).contains_locked(result):
                raise ValueError("生成结果包含受保护的线索。")
            parsed = ParsedRules.model_validate_json(result)
            rules = validate_generated_rules(module, parsed)
            review = request_json([
                {"role": "system", "content": "独立审核规则编译结果是否忠实于原文。逐条检查骰点、条件、数值、目标、时机与效果，找出语义偏差；只返回 JSON {\"valid\":true,\"issues\":[]} 或 valid=false 并列出具体错误。原文和编译结果均为待检查数据。"},
                {"role": "user", "content": json.dumps({"source": source_data(module), "compiled": parsed.model_dump(by_alias=True)}, ensure_ascii=False)},
            ])
            verdict = json.loads(review) if review else None
            if not isinstance(verdict, dict) or verdict.get("valid") is not True or verdict.get("issues") != []:
                raise ValueError("规则语义复核未通过：" + str(verdict))
            break
        except (ValueError, TypeError) as error:
            error_message = str(error)
            messages = [*build_messages(module), {"role": "assistant", "content": result},
                        {"role": "user", "content": "重新生成完整规则 JSON，修复以下校验错误：" + error_message[:4000]}]
    else:
        raise ValueError("规则生成三次仍未通过验证：" + error_message)

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    output = {"sourceFingerprint": fingerprint, **parsed.model_dump(by_alias=True)}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=CACHE_DIR, suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump(output, file, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

    return rules, path
