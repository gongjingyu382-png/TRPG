"""Simulated B editor and C tabletop clients using the public API."""
from copy import deepcopy
from pathlib import Path

from fastapi.testclient import TestClient

from api import create_app
from kp_config import load_module
from save_manager import SaveStore


MODULES = Path(__file__).resolve().parents[1] / "data" / "modules"


def module_data(name):
    return load_module(MODULES / f"{name}.json").model_dump(mode="json", by_alias=True)


def post(client, state, endpoint, *, status=200, **body):
    response = client.post(f"/games/{state['gameId']}/{endpoint}",
                           json={"expectedRevision": state["revision"], **body})
    assert response.status_code == status, response.text
    return response.json()


def test_editor_schema_validation_prepare_and_module_versions(tmp_path):
    modules = tmp_path / "modules"
    store = SaveStore(tmp_path / "integration.sqlite3")
    c = TestClient(create_app(store, modules=modules))
    schema = c.get("/modules/schema").json()
    assert {"moduleVersion", "minPlayers", "maxPlayers", "resources"} <= schema["properties"].keys()
    data = module_data("ruins_001")
    data.update(id="editor_module", moduleVersion="1.0", minPlayers=2, maxPlayers=2,
                roleDescriptions={"医生": "擅长急救"}, resources={"scenes": {"scene_ruins_gate": "gate_prefab"}})
    data["resources"]["scenes"] = {data["nodes"][0]["sceneId"]: "gate_prefab"}
    report = c.post("/modules/validate", json={"module": data}).json()
    assert report["valid"] and not report["prepared"] and not list(modules.glob("*.json"))
    invalid = deepcopy(data)
    invalid["nodes"][0]["assetRef"] = "unexpected"
    report = c.post("/modules/validate", json={"module": invalid}).json()
    assert not report["valid"] and any("assetRef" in issue for issue in report["issues"])
    loop = deepcopy(data)
    loop.update(nodes=[{"id": "loop", "title": "Loop", "sceneId": "loop", "description": "Loop",
                        "actions": [{"id": "again", "name": "Again", "targetNode": "loop", "result": "Loop"}]}],
                startNode="loop", resources={}, hiddenClues=[], npcs=[])
    report = c.post("/modules/validate", json={"module": loop}).json()
    assert not report["valid"] and any("结局" in issue for issue in report["issues"])
    assert c.post("/games", json={"module": loop, "offline": True}).status_code == 400
    prepared = c.post("/modules/prepare", json={"module": data, "offline": True}).json()
    assert prepared["valid"] and prepared["prepared"] and prepared["compiledRules"] == {}
    assert prepared["diceSides"] == [6] and not store.list()
    # A known cached natural-language rule set can be prepared independently of the game.
    rules = c.post("/modules/prepare", json={"module": module_data("general_rules_test"), "offline": True}).json()
    assert rules["prepared"] and rules["ruleCount"] > 0 and rules["compiledRules"]
    published = c.post("/modules", json={"module": data})
    assert published.status_code == 201 and (modules / "editor_module.json").is_file()
    info = c.get("/modules/editor_module").json()
    assert info["moduleVersion"] == "1.0" and info["minPlayers"] == 2 and len(info["roles"]) == 3
    assert "nodes" not in info and "hiddenClues" not in info
    assert c.get("/modules").json()[0]["id"] == "editor_module"
    again = c.post("/modules", json={"module": data})
    assert again.status_code == 409 and again.json()["code"] == "module_version_conflict"
    state = c.post("/games", json={"moduleId": "editor_module", "moduleVersion": "1.0", "offline": True,
                                  "selectedRoleIds": ["p3", "p2"], "slot": "old"}).json()
    assert state["moduleVersion"] == "1.0" and state["node"]["resourceId"] == "gate_prefab"
    updated = deepcopy(data)
    updated["moduleVersion"] = "2.0"
    updated["title"] = "Updated"
    assert c.post("/modules", json={"module": updated, "expectedVersion": "1.0"}).status_code == 201
    assert c.get("/modules/editor_module").json()["moduleVersion"] == "2.0"
    assert c.get("/games/old").json()["moduleVersion"] == "1.0"
    stale = c.post("/games", json={"moduleId": "editor_module", "moduleVersion": "1.0", "offline": True})
    assert stale.status_code == 409 and stale.json()["code"] == "module_version_conflict"


def test_seating_action_and_dice_recovery_from_c(tmp_path):
    store = SaveStore(tmp_path / "game.sqlite3")
    c = TestClient(create_app(store))
    module = module_data("ruins_001")
    module.update(minPlayers=2, maxPlayers=2, resources={"scenes": {"scene_hall": "hall_prefab"}, "effects": {"check_resolved:success": "success_fx"}})
    bad = c.post("/games", json={"module": module, "selectedRoleIds": ["p3", "p3"], "offline": True})
    assert bad.status_code == 400
    s = c.post("/games", json={"module": module, "selectedRoleIds": ["p3", "p2"], "offline": True, "slot": "seats"}).json()
    assert [(p["id"], p["seatIndex"]) for p in s["players"]] == [("p3", 0), ("p2", 1)]
    assert s["phase"] == "ready" and s["roundState"]["waiting"] == ["p3", "p2"]
    bad = post(c, s, "actions", status=400, playerId="p1", actionId="open_gate")
    assert bad["code"] == "unknown_player"
    prior = s
    s = post(c, s, "actions", playerId="p3", actionId="open_gate")
    assert s["phase"] == "awaiting_dice" and s["activePlayerIds"] == ["p3"]
    assert s["result"]["status"] == "awaiting_dice" and not s["result"]["applied"]
    check_id = s["pendingCheck"]["id"]
    assert s["pendingCheck"]["actionId"] == "open_gate"
    assert s["result"]["events"][0]["kind"] == "check_requested"
    bad = post(c, prior, "dice", status=409, playerId="p3", checkId=check_id, rolls=[5])
    assert bad["code"] == "stale_revision"
    bad = post(c, s, "dice", status=400, playerId="p2", checkId=check_id, rolls=[5])
    assert bad["code"] == "invalid_dice"
    # Restart before submitting and again after settlement; both the check and result survive.
    c = TestClient(create_app(store))
    s = c.get("/games/seats").json()
    assert s["pendingCheck"]["id"] == check_id
    s = post(c, s, "dice", playerId="p3", checkId=check_id, rolls=[5])
    assert s["node"]["resourceId"] == "hall_prefab" and s["lastCheck"]["success"]
    assert s["result"]["status"] == "check_resolved"
    assert s["result"]["actionId"] == "open_gate" and s["result"]["targetId"] == "p3"
    assert next(e for e in s["result"]["events"] if e["kind"] == "check_resolved")["effectResourceId"] == "success_fx"
    assert {"dice_submitted", "check_resolved", "scene_changed", "node_changed"} <= {e["kind"] for e in s["result"]["events"]}
    c = TestClient(create_app(store))
    s = c.get("/games/seats").json()
    assert s["lastCheck"]["id"] == check_id and s["lastResult"]["sequence"] == 2
    log = c.get("/games/seats/events", params={"afterSequence": 1, "limit": 1}).json()
    assert log["total"] == 2 and log["operations"][0]["check"]["id"] == check_id
    s = post(c, s, "save", slot="seats_backup")
    assert s["gameId"] == "seats_backup" and s["lastCheck"]["id"] == check_id
    assert [p["id"] for p in s["players"]] == ["p3", "p2"]
    assert all(item["moduleId"] == "ruins_001" and item["roleCount"] == 2 for item in c.get("/games").json())


def test_action_availability_explains_missing_clue(tmp_path):
    c = TestClient(create_app(SaveStore(tmp_path / "available.sqlite3")))
    s = c.post("/games", json={"moduleId": "ruins_001", "offline": True}).json()
    s = post(c, s, "actions", playerId="p1", actionId="open_gate")
    s = post(c, s, "dice", playerId="p1", checkId=s["pendingCheck"]["id"], rolls=[5])
    s = post(c, s, "actions", playerId="p1", actionId="inspect_records")
    action = next(a for a in s["actions"] if a["id"] == "decode_records")
    assert all(not a["enabled"] and a["reason"] for a in action["availability"].values())
    s = post(c, s, "actions", playerId="p1", actionId="decode_records")
    assert s["result"]["status"] == "blocked" and s["result"]["events"] == []
    assert s["lastCheck"]["success"]


def test_team_check_partial_event_and_structured_changes(tmp_path):
    c = TestClient(create_app(SaveStore(tmp_path / "team.sqlite3")))
    s = c.post("/games", json={"moduleId": "general_rules_test", "offline": True}).json()
    hp = next(a for a in s["attributeDefinitions"] if a["id"] == "hp")
    assert hp["name"] and hp["min"] <= hp["default"] <= hp["max"]
    s = post(c, s, "round", playerId="p1")
    assert any(e["kind"] == "round_started" for e in s["result"]["events"])
    s = post(c, s, "actions", playerId="p1", actionId="test_team")
    check_id = s["pendingCheck"]["id"]
    s = post(c, s, "dice", playerId="p2", checkId=check_id, rolls=[4])
    assert s["result"]["status"] == "dice_recorded" and s["activePlayerIds"] == ["p1"]
    assert [e["kind"] for e in s["result"]["events"]] == ["dice_submitted"]
    s = post(c, s, "dice", playerId="p1", checkId=check_id, rolls=[5])
    assert s["lastCheck"]["success"] and s["roundState"]["canStart"]
    changed = [e for e in s["result"]["events"] if e["kind"] == "attribute_changed" and e["entityId"] == "hp"]
    assert len(changed) == 2 and all(e["after"] == e["before"] + 1 for e in changed)


def test_inventory_clue_events_and_public_data(tmp_path):
    c = TestClient(create_app(SaveStore(tmp_path / "items.sqlite3")))
    s = c.post("/games", json={"moduleId": "save_recovery_test", "offline": True}).json()
    assert s["itemDefinitions"] and all("name" in item and "resourceId" in item for item in s["itemDefinitions"])
    s = post(c, s, "actions", playerId="p1", actionId="pickup_kit")
    assert any(e["kind"] == "inventory_changed" for e in s["result"]["events"])
    s = post(c, s, "items", playerId="p1", itemId="tonic")
    assert any(e["kind"] == "buff_changed" for e in s["result"]["events"])
    assert s["buffDefinitions"]
    npc = c.post("/games", json={"moduleId": "dsl_minimum_test", "offline": True}).json()
    assert npc["clues"] == []
    npc = post(c, npc, "actions", playerId="p1", actionId="observe")
    npc = post(c, npc, "talk", playerId="p2", npcId="keeper", text="Question")
    assert npc["clues"] and any(e["kind"] == "clue_revealed" for e in npc["result"]["events"])


def test_openapi_has_typed_responses_and_error_codes(tmp_path):
    c = TestClient(create_app(SaveStore(tmp_path / "schema.sqlite3")))
    spec = c.get("/openapi.json").json()
    assert spec["paths"]["/games/{game_id}"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("GameStateResponse")
    assert spec["paths"]["/games/{game_id}/dice"]["post"]["responses"]["409"]["content"]["application/json"]["schema"]["$ref"].endswith("ErrorResponse")
    assert "ModuleConfig" in spec["components"]["schemas"]
    error = c.post("/games", json={"moduleId": "ruins_001", "offline": True, "selectedRoleIds": []})
    assert error.status_code == 422 and error.json()["code"] == "validation_error"


def test_partial_team_check_can_be_cancelled_and_restarted(tmp_path):
    store = SaveStore(tmp_path / "cancelled.sqlite3")
    c = TestClient(create_app(store))
    opening = c.post("/games", json={"moduleId": "general_rules_test", "offline": True}).json()
    state = post(c, opening, "actions", playerId="p1", actionId="test_team")
    check_id = state["pendingCheck"]["id"]
    state = post(c, state, "dice", playerId="p2", checkId=check_id, rolls=[4])
    c = TestClient(create_app(store))
    url = f"/games/{state['gameId']}"
    state = c.get(url).json()
    post(c, state, "checks/cancel", status=400, playerId="p2", checkId=check_id)
    post(c, state, "checks/cancel", status=400, playerId="p1", checkId="stale")
    state = post(c, state, "checks/cancel", playerId="p1", checkId=check_id)
    assert state["phase"] == "ready" and state["pendingCheck"] is None and state["lastCheck"] is None
    assert state["players"] == opening["players"] and state["node"] == opening["node"]
    event = state["result"]["events"][0]
    assert (event["kind"], event["entityId"]) == ("check_cancelled", check_id)
    assert c.get(f"{url}/events").json()["operations"][-1]["events"][0]["kind"] == "check_cancelled"
    state = c.get(url).json()
    assert state["pendingCheck"] is None
    state = post(c, state, "actions", playerId="p1", actionId="test_team")
    assert state["pendingCheck"]["id"] != check_id
    assert state["pendingCheck"]["submitted"] == {}
    post(c, state, "dice", status=400, playerId="p1", checkId=check_id, rolls=[5])


def test_mixed_dice_accepts_only_ordered_slots_after_reload(tmp_path):
    store = SaveStore(tmp_path / "mixed.sqlite3")
    client = TestClient(create_app(store))
    module = module_data("ruins_001")
    gate = next(node for node in module["nodes"] if node["id"] == "gate")
    check = next(action for action in gate["actions"] if action["id"] == "open_gate")["check"]
    check.pop("diceSides")
    check.update(diceSpec=[6, 8], difficulty=9)
    prepared = client.post("/modules/prepare", json={"module": module, "offline": True}).json()
    assert prepared["valid"] and prepared["diceSides"] == [6, 8]
    opening = client.post("/games", json={"module": module, "offline": True}).json()
    state = post(client, opening, "checks/request", playerId="p1", actionId="open_gate")
    pending = state["pendingCheck"]
    assert pending["diceSpec"] == [6, 8] and pending["diceCount"] == 2 and pending["diceSides"] is None
    assert pending["queueEntryId"] == state["result"]["queueEntryId"]
    client = TestClient(create_app(store))
    state = client.get(f"/games/{state['gameId']}").json()
    for rolls in ([7, 4], [4, 9], [4]):
        post(client, state, "dice", status=400, playerId="p1", checkId=pending["id"], rolls=rolls)
    state = post(client, state, "dice", playerId="p1", checkId=pending["id"], rolls=[4, 7])
    assert state["node"]["id"] == "hall"
    assert state["lastCheck"]["diceSpec"] == [6, 8]
    assert state["lastCheck"]["rolls"] == {"p1": [4, 7]}


def test_formal_checks_promote_fifo_after_reload_cancel_and_resolution(tmp_path):
    store = SaveStore(tmp_path / "fifo.sqlite3")
    client = TestClient(create_app(store))
    state = client.post("/games", json={"moduleId": "general_rules_test", "offline": True}).json()
    state = post(client, state, "checks/request", playerId="p1", actionId="test_team")
    first_check = state["pendingCheck"]["id"]
    state = post(client, state, "checks/request", playerId="p2", actionId="test_advantage")
    state = post(client, state, "checks/request", playerId="p1", actionId="test_parity")
    assert [entry["playerId"] for entry in state["checkQueue"]] == ["p2", "p1"]
    queue_ids = [entry["id"] for entry in state["checkQueue"]]
    post(client, state, "checks/request", status=400, playerId="p2", actionId="test_parity")
    client = TestClient(create_app(store))
    state = client.get(f"/games/{state['gameId']}").json()
    state = post(client, state, "checks/cancel", playerId="p1", checkId=first_check)
    pending = state["pendingCheck"]
    assert pending["actorId"] == "p2" and pending["queueEntryId"] == queue_ids[0]
    assert pending["diceSpec"] == [6, 6] and pending["diceSides"] == 6
    state = post(client, state, "dice", playerId="p2", checkId=pending["id"], rolls=[4, 5])
    assert state["result"]["check"]["id"] == pending["id"]
    assert state["pendingCheck"]["queueEntryId"] == queue_ids[1] and state["checkQueue"] == []


def test_queue_rejects_action_from_previous_scene(tmp_path):
    client = TestClient(create_app(SaveStore(tmp_path / "scene.sqlite3")))
    state = client.post("/games", json={"moduleId": "ruins_001", "offline": True}).json()
    state = post(client, state, "checks/request", playerId="p1", actionId="open_gate")
    state = post(client, state, "checks/request", playerId="p2", actionId="open_gate")
    entry_id = state["checkQueue"][0]["id"]
    state = post(client, state, "dice", playerId="p1", checkId=state["pendingCheck"]["id"], rolls=[5])
    assert state["node"]["id"] == "hall" and not state["checkQueue"] and state["pendingCheck"] is None
    rejected = state["lastResult"]
    assert rejected["status"] == "blocked" and rejected["queueEntryId"] == entry_id
    assert rejected["events"][0]["kind"] == "check_queue_removed"


def test_away_preserves_pending_check_and_seat_but_removes_queued_request(tmp_path):
    store = SaveStore(tmp_path / "away.sqlite3")
    client = TestClient(create_app(store))
    opening = client.post("/games", json={"moduleId": "general_rules_test", "offline": True}).json()
    state = post(client, opening, "checks/request", playerId="p1", actionId="test_team")
    check_id = state["pendingCheck"]["id"]
    state = post(client, state, "dice", playerId="p1", checkId=check_id, rolls=[4])
    state = post(client, state, "checks/request", playerId="p2", actionId="test_parity")
    state = post(client, state, "presence", playerId="p2", presence="away")
    client = TestClient(create_app(store))
    state = client.get(f"/games/{state['gameId']}").json()
    p2 = next(player for player in state["players"] if player["id"] == "p2")
    assert p2["presence"] == "away" and p2["seatIndex"] == opening["players"][1]["seatIndex"]
    assert not state["checkQueue"] and state["activePlayerIds"] == []
    pending = state["pendingCheck"]
    assert pending["id"] == check_id and pending["waiting"] == ["p2"] and pending["submitted"] == {"p1": [4]}
    post(client, state, "dice", status=400, playerId="p2", checkId=check_id, rolls=[4])
    post(client, state, "checks/request", status=409, playerId="p2", actionId="test_parity")
    state = post(client, state, "presence", playerId="p2", presence="present")
    assert state["activePlayerIds"] == ["p2"]
    state = post(client, state, "dice", playerId="p2", checkId=check_id, rolls=[4])
    assert state["lastCheck"]["success"]
    state = post(client, state, "presence", playerId="p2", presence="away")
    assert "p2" not in state["roundState"]["waiting"]
    post(client, state, "checks/request", status=400, playerId="p1", actionId="test_team")
    state = post(client, state, "checks/request", playerId="p1", actionId="test_parity")
    assert state["pendingCheck"]["participants"] == ["p1"]


def test_resume_promotes_queue_saved_before_activation(tmp_path):
    from save_manager import SaveSession

    store = SaveStore(tmp_path / "resume_queue.sqlite3")
    client = TestClient(create_app(store))
    state = client.post("/games", json={"moduleId": "general_rules_test", "offline": True}).json()
    session = SaveSession.load(store, state["gameId"])
    session.story.enqueue_check("p2", "test_parity", None)
    session.save()
    state = client.get(f"/games/{state['gameId']}").json()
    assert state["checkQueue"] and state["pendingCheck"] is None
    state = post(client, state, "resume")
    assert state["pendingCheck"]["actorId"] == "p2" and not state["checkQueue"]
