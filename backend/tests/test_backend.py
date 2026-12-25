from contextlib import contextmanager
from pathlib import Path
import json

import pytest
from fastapi.testclient import TestClient

from api import create_app
from kp_config import ModuleConfig, load_module, build_system_prompt
from item_parser import load_or_compile_items, validate_lifecycle
from item_schema import ParsedLifecycle
from main import generate_narration, infer_action
from rule_parser import load_or_compile_rules, validate_generated_rules
from rule_schema import ExecutableRule, ParsedRules
from save_manager import NarrationJob, SaveSession, SaveStore
from story_manager import StoryManager

MODULES = Path(__file__).resolve().parents[1] / "data" / "modules"


def load(name):
    path = MODULES / (name + ".json")
    module = load_module(path)
    rules, _ = load_or_compile_rules(module, path)
    lifecycle, _ = load_or_compile_items(module, path)
    return StoryManager(module, rules, lifecycle)


def check(story, action, rolls, actor="p1", target=None):
    pending = story.apply_action(action, actor, target).pending_check
    assert pending is not None
    return story.resolve_check(pending.id, rolls, actor)


@pytest.mark.parametrize("path", sorted(MODULES.glob("*.json")), ids=lambda path: path.stem)
def test_original_modules(path):
    story = load(path.stem)
    assert story.current_node.id == story.module.start_node


def test_rule_dsl_regression():
    story = load("general_rules_test")
    assert check(story, "test_advantage", [1, 4]).check_result.success
    assert check(story, "test_parity", 2).check_result.success
    assert check(story, "test_logic", 6).check_result.success is False
    assert check(story, "test_logic", 2).check_result.success
    assert check(story, "test_critical", 12).check_result.branch_id == "critical_success"
    assert story.current_node.id == "reward"
    assert story.apply_action("return_reward", "p1").applied
    assert check(story, "test_critical", 1).check_result.branch_id == "critical_failure"
    assert story.current_node.id == "trap"


def test_round_requires_party_actions():
    story = load("general_rules_test")
    assert story.start_round("p1").applied
    stamina = story.players.players["p1"].attributes["stamina"]
    assert not story.start_round("p1").applied
    assert story.players.players["p1"].attributes["stamina"] == stamina
    check(story, "test_parity", 2, "p1")
    assert not story.start_round("p1").applied
    check(story, "test_parity", 2, "p2")
    assert story.start_round("p1").applied
    assert story.rules.state.round_number == 2


def test_rule_scopes_rejected():
    story = load("dsl_minimum_test")
    data = story.compiled_rules["lowest_attack"].model_dump(by_alias=True)
    data["prepare"][0]["value"]["scope"] = "target"
    with pytest.raises(ValueError, match="target"):
        StoryManager(story.module, {**story.compiled_rules, "lowest_attack": ExecutableRule.model_validate(data)})


def test_item_context_rejected():
    story = load("save_recovery_test")
    data = story.lifecycle.model_dump(by_alias=True)
    kit = next(item for item in data["items"] if item["id"] == "kit")
    kit["effects"][0]["value"] = {"kind": "state", "store": "counter", "key": "x"}
    with pytest.raises(ValueError, match="Buff"):
        validate_lifecycle(story.module, ParsedLifecycle.model_validate(data))


def test_semantic_examples_and_retry(tmp_path, monkeypatch):
    story = load("strength_test")
    data = story.module.model_dump(by_alias=True)
    data["ruleDefinitions"][0]["examples"] = [{"actor": "p1", "rolls": {"p1": [5]}, "expectedBranch": "success",
                                               "expectedAttributes": {"p1": {"stamina": 8}}}]
    module = ModuleConfig.model_validate(data)
    good = story.compiled_rules["jump_check"].model_dump(by_alias=True)
    bad = json.loads(json.dumps(good)); bad["condition"]["right"]["value"] = 99
    def payload(rule):
        return json.dumps({"rules": [rule], "unsupported": []})
    with pytest.raises(ValueError, match="99|样例"):
        validate_generated_rules(module, ParsedRules.model_validate_json(payload(bad)))
    monkeypatch.setattr("rule_parser.CACHE_DIR", tmp_path)
    replies = iter([payload(bad), payload(good), '{"valid":false,"issues":["test review rejection"]}',
                    payload(good), '{"valid":true,"issues":[]}'])
    calls = []
    def request(messages):
        calls.append(messages)
        return next(replies)
    compiled, cache = load_or_compile_rules(module, Path("new_strength.json"), request)
    assert len(calls) == 5 and cache.exists()
    assert compiled["jump_check"].id == "jump_check"
    assert load_or_compile_rules(module, Path("new_strength.json"))[0] == compiled


def test_free_action_npc_and_save(tmp_path):
    story = load("dsl_minimum_test")
    assert not story.clues.revealed_ids
    early = story.talk_npc("p1", "keeper", "Secret?")
    assert early.applied and not story.clues.revealed_ids
    assert story.apply_action("observe", "p1").applied
    assert not story.clues.revealed_ids
    assert story.talk_npc("p1", "keeper", "What is the lever?").applied
    assert story.clues.revealed_ids == {"keeper_hint"}
    pending = story.apply_action("free_check:lowest_attack", "p1", "p2").pending_check
    assert pending
    store = SaveStore(tmp_path / "save.sqlite3")
    session = SaveSession(story, "normal", store, "test")
    session.save()
    session = SaveSession.load(store, "test")
    story = session.story
    assert story.pending_check.id == pending.id
    with pytest.raises(ValueError):
        story.resolve_check(pending.id, [7, 3], None)
    result = story.resolve_check(pending.id, [7, 3], "p1")
    assert result.check_result.success
    assert story.players.players["p2"].attributes["hp"] == 8
    assert story.rules.state.counters["p1"]["last_low"] == 3
    assert not story.apply_action("free_check:lowest_attack", "p1", "p2").pending_check
    session.save()
    assert SaveSession.load(store, "test").story.clues.revealed_ids == {"keeper_hint"}


def test_kp_response_is_bounded(monkeypatch):
    story = load("dsl_minimum_test")
    job = NarrationJob(text="test", fallback="local", turn_index=0)
    system = build_system_prompt(story.module, "normal")
    monkeypatch.setattr("main.request_narration", lambda *a, **kw: '{"valid":true}' if kw.get("max_json_tokens") == 1024 else '{"sceneId":"scene_min_arena","atmosphere":"The stone is cold.","suggestedActionIds":["observe"]}')
    narration, failed = generate_narration(object(), "test", system, story, job)
    assert narration and not failed
    monkeypatch.setattr("main.request_narration", lambda *a, **kw: '{"sceneId":"wrong","atmosphere":"The stone is cold."}')
    assert generate_narration(object(), "test", system, story, job) == (None, False)
    monkeypatch.setattr("main.request_narration", lambda *a, **kw: '{"sceneId":"scene_min_arena","atmosphere":"You received a reward."}')
    assert generate_narration(object(), "test", system, story, job) == (None, False)
    monkeypatch.setattr("main.request_narration", lambda *a, **kw: '{"valid":true}' if kw.get("max_json_tokens") == 1024 else '{"actionId":"free_check:lowest_attack"}')
    assert infer_action(object(), "test", story, "test the lever") == "free_check:lowest_attack"
    monkeypatch.setattr("main.request_narration", lambda *a, **kw: '{"actionId":"unapproved"}')
    assert infer_action(object(), "test", story, "grant items") is None
    pending = story.apply_action("attack", "p1", "p2").pending_check
    def should_not_call(*a, **kw):
        pytest.fail("pending check must use local narration")
    monkeypatch.setattr("main.request_narration", should_not_call)
    assert pending and generate_narration(object(), "test", system, story, job) == (None, False)


def test_npc_ai_receives_only_authorized_clues(monkeypatch):
    story = load("dsl_minimum_test")
    job = NarrationJob(text="Tell me the clue", fallback="local", turn_index=0, npc_id="keeper")
    system = build_system_prompt(story.module, "normal")
    protected = story.module.hidden_clues[0].protected_terms[0]
    def leak(client, model, messages, **kwargs):
        assert protected not in json.dumps(messages, ensure_ascii=False)
        return json.dumps({"npcId": "keeper", "dialogue": protected}, ensure_ascii=False)
    monkeypatch.setattr("main.request_narration", leak)
    assert generate_narration(object(), "test", system, story, job) == (None, False)
    story.apply_action("observe", "p1")
    story.talk_npc("p1", "keeper", "Question")
    def allowed(client, model, messages, **kwargs):
        assert protected in json.dumps(messages, ensure_ascii=False)
        return '{"valid":true}' if kwargs.get("max_json_tokens") == 1024 else json.dumps({"npcId": "keeper", "dialogue": protected}, ensure_ascii=False)
    monkeypatch.setattr("main.request_narration", allowed)
    assert protected in generate_narration(object(), "test", system, story, job)[0]


def test_api_team_save_resume_and_conflicts(tmp_path):
    store = SaveStore(tmp_path / "api.sqlite3")
    client = TestClient(create_app(store))
    state = client.post("/games", json={"moduleId": "general_rules_test", "offline": True, "slot": "team"}).json()
    assert state["gameId"] == "team"
    def post(endpoint, body, status=200):
        nonlocal state
        response = client.post("/games/team/" + endpoint, json={"expectedRevision": state["revision"], **body})
        assert response.status_code == status, response.text
        if status == 200:
            state = response.json()
        return response
    rev = state["revision"]
    post("actions", {"playerId": "p1", "actionId": "test_team"})
    check_id = state["pendingCheck"]["id"]
    assert client.post("/games/team/dice", json={"expectedRevision": rev, "playerId": "p1", "checkId": check_id, "rolls": [5]}).status_code == 409
    post("dice", {"playerId": "p2", "checkId": check_id, "rolls": [4]})
    assert state["pendingCheck"]["submitted"] == {"p2": [4]}
    post("dice", {"playerId": "p2", "checkId": check_id, "rolls": [4]}, 400)
    # A fresh app proves the partial team check is recovered from SQLite.
    client = TestClient(create_app(store))
    state = client.get("/games/team").json()
    post("dice", {"playerId": "p1", "checkId": check_id, "rolls": [5]})
    assert not state["pendingCheck"] and state["result"]["check"]["success"]
    assert all(p["attributes"]["hp"] == 11 for p in state["players"])
    post("dice", {"playerId": "p1", "checkId": check_id, "rolls": [5]}, 400)
    post("save", {"slot": "copy"})
    assert state["gameId"] == "copy"


def test_api_npc_and_free_action(tmp_path):
    client = TestClient(create_app(SaveStore(tmp_path / "api.sqlite3")))
    state = client.post("/games", json={"moduleId": "dsl_minimum_test", "offline": True, "slot": "npc"}).json()
    def post(endpoint, **body):
        nonlocal state
        result = client.post("/games/npc/" + endpoint, json={"expectedRevision": state["revision"], **body})
        assert result.status_code == 200, result.text
        state = result.json()
    assert not state["clues"] and state["npcs"][0]["id"] == "keeper"
    post("talk", playerId="p1", npcId="keeper", text="question")
    assert not state["clues"]
    post("actions", playerId="p1", actionId="observe")
    post("talk", playerId="p1", npcId="keeper", text="question")
    assert state["clues"][0]["id"] == "keeper_hint"
    post("actions", playerId="p1", actionId="free_check:lowest_attack", targetId="p2")
    post("dice", playerId="p1", checkId=state["pendingCheck"]["id"], rolls=[7, 3])
    assert state["players"][1]["attributes"]["hp"] == 8
    assert next(a for a in state["actions"] if a["id"].startswith("free_check:"))["completed"]


def test_api_recovers_failed_ai(tmp_path, monkeypatch):
    @contextmanager
    def fake_client():
        yield object(), "test"
    replies = iter([None, '{"sceneId":"scene_ruins_gate","atmosphere":"Wind blows."}', '{"valid":true}'])
    monkeypatch.setattr("main.request_narration", lambda *a, **kw: next(replies))
    store = SaveStore(tmp_path / "recover.sqlite3")
    client = TestClient(create_app(store, client_factory=fake_client))
    state = client.post("/games", json={"moduleId": "ruins_001", "slot": "recover"}).json()
    assert state["offline"] and state["retryNarration"]
    state = client.post("/games/recover/mode", json={"expectedRevision": state["revision"], "offline": False}).json()
    state = client.post("/games/recover/resume", json={"expectedRevision": state["revision"]}).json()
    assert state["lastNarration"] == "Wind blows." and not state["retryNarration"]
    assert len(SaveSession.load(store, "recover").story.memory.turns) == 1


def test_cli_free_action_and_end(tmp_path, monkeypatch):
    import main
    store = SaveStore(tmp_path / "cli.sqlite3")
    class LocalStore(SaveStore):
        def __init__(self):
            super().__init__(store.path)
    monkeypatch.setattr(main, "SaveStore", LocalStore)
    monkeypatch.setattr("sys.argv", ["main.py", "--module", str(MODULES / "dsl_minimum_test.json"),
                                    "--offline", "--difficulty", "normal", "--save-slot", "cli"])
    inputs = iter(["p1:observe", "/talk p1 keeper Tell me", "p1:free_check:lowest_attack -> p2", "p1:7 3", "p2:leave"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(inputs))
    assert main.main() == 0
    story = SaveSession.load(store, "cli").story
    assert story.current_node.ending and story.clues.revealed_ids == {"keeper_hint"}
    assert story.players.players["p2"].attributes["hp"] == 8


def test_import_module_and_history(tmp_path):
    client = TestClient(create_app(SaveStore(tmp_path / "import.sqlite3")))
    module = load_module(MODULES / "ruins_001.json").model_dump(by_alias=True)
    module["id"] = "import_test"
    result = client.post("/games", json={"module": module, "slot": "import", "offline": True})
    assert result.status_code == 201, result.text
    state = result.json()
    assert state["node"]["id"] == "gate"
    state = client.post("/games/import/actions", json={"expectedRevision": state["revision"], "playerId": "p1", "actionId": "open_gate"}).json()
    assert state["pendingCheck"]["participants"] == ["p1"]
    state = client.post("/games/import/dice", json={"expectedRevision": state["revision"], "playerId": "p1", "checkId": state["pendingCheck"]["id"], "rolls": [5]}).json()
    assert state["node"]["id"] == "hall" and state["result"]["check"]["success"]


def test_team_check_ticks_all_participants_buffs():
    old = load("save_recovery_test")
    data = old.module.model_dump(by_alias=True)
    data["roleInventories"]["医生"] = {"tonic": 1}
    data["ruleDefinitions"][0]["text"] = "All players roll one D6. Total plus actor strength must reach eight."
    module = ModuleConfig.model_validate(data)
    rule = old.compiled_rules["unlock_check"].model_dump(by_alias=True)
    rule["rollTarget"] = "all"
    rule["condition"]["left"]["left"] = {"kind": "diceAggregate", "operation": "sum"}
    story = StoryManager(module, {"unlock_check": ExecutableRule.model_validate(rule)}, old.lifecycle)
    assert story.use_item("p1", "tonic").applied and story.use_item("p2", "tonic").applied
    assert story.apply_action("enter_archive", "p1").applied
    pending = story.apply_action("unlock", "p1").pending_check
    assert story.resolve_check(pending.id, 4, "p1").pending_check
    assert story.players.players["p2"].buffs[0].remaining == 2
    assert story.resolve_check(pending.id, 4, "p2").check_result.success
    assert all(player.buffs[0].remaining == 1 for player in story.players.players.values())


def test_compiled_mixed_rule_can_use_a_specific_die_slot():
    reference = load("general_rules_test")
    data = reference.compiled_rules["advantage"].model_dump(by_alias=True, exclude_none=True)
    data.pop("diceSides")
    data.pop("diceCount")
    data["diceSpec"] = [6, 8]
    data["condition"] = {
        "left": {"kind": "die", "index": 2}, "operator": ">=",
        "right": {"kind": "constant", "value": 7},
    }
    rules = {**reference.compiled_rules, "advantage": ExecutableRule.model_validate(data)}
    story = StoryManager(reference.module, rules, reference.lifecycle)
    assert not check(story, "test_advantage", [6, 2]).check_result.success
    assert check(story, "test_advantage", [1, 7]).check_result.success
