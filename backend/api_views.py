"""Public game views and structured changes for the tabletop client."""
from api_contract import CheckResult, GameEvent, ModuleSummary, OperationResult, RoleSummary
from clue_manager import ClueManager
from kp_config import ModuleConfig
from save_manager import SaveSession
from story_manager import ActionResult


def module_summary(module: ModuleConfig) -> ModuleSummary:
    public = ClueManager(module.hidden_clues).redact
    minimum, maximum = module.player_bounds
    base_attributes = {attribute.id: attribute.default for attribute in module.attributes}
    starting_items = {item_id for inventory in module.role_inventories.values() for item_id, count in inventory.items() if count}
    return ModuleSummary(id=module.id, title=public(module.title), moduleVersion=module.module_version,
                         minPlayers=minimum, maxPlayers=maximum,
                         roles=[RoleSummary(id=f"p{index}", name=public(role),
                                            description=public(module.role_descriptions.get(role, "")),
                                            resourceId=public(module.resources.roles.get(role, role)),
                                            attributes={public(key): value for key, value in {**base_attributes, **module.role_attributes.get(role, {})}.items()},
                                            inventory={public(key): value for key, value in module.role_inventories.get(role, {}).items() if value})
                                for index, role in enumerate(module.roles, start=1)],
                         defaultDifficulty=module.default_difficulty,
                         difficulties={name: public(getattr(module.difficulty_profiles, name).label)
                                       for name in ("easy", "normal", "hard")},
                         attributeDefinitions=[{"id": public(a.id), "name": public(a.name), "min": a.minimum,
                                               "max": a.maximum, "default": a.default} for a in module.attributes],
                         itemDefinitions=[{"id": public(i.id), "name": public(i.name), "description": public(i.description),
                                           "resourceId": public(module.resources.items.get(i.id, i.id))}
                                          for i in module.items if i.id in starting_items])


def latest_check(session: SaveSession) -> CheckResult | None:
    story = session.story
    public = story.public_text
    recorded = next((result.check for result in reversed(session.operation_results) if result.check), None)
    latest = next((event for event in reversed(story.rules.state.history) if event.event == "check_resolved"), None)
    if latest is None:
        return recorded
    record = next((record for record in reversed(story.players.players[latest.actor_id].actions)
                   if record.check_id and record.node_id == latest.node_id and record.action_id == latest.action_id), None)
    if record is None or (recorded is not None and recorded.id == record.check_id):
        return recorded
    node = story.nodes[latest.node_id]
    action = next((a for a in [*node.actions, *story.free_actions(node)] if a.id == record.action_id), None)
    rule = action.check or story.compiled_rules.get(action.rule_id) if action else None
    return CheckResult(id=record.check_id, branchId=public(record.branch_id or ("success" if record.success else "failure")),
                       success=bool(record.success), rolls=record.rolls, actorId=latest.actor_id,
                       targetId=record.target_id, actionId=public(record.action_id), diceSides=rule.dice_sides if rule else None, diceSpec=list(rule.dice_slots) if rule else [])


def game_state(session: SaveSession) -> dict:
    story = session.story
    public = story.public_text
    check, node, module = story.pending_check, story.current_node, story.module
    resources = module.resources
    player_ids = list(story.players.players)
    phase = ("waiting_for_ai" if session.pending_intent else "narrating" if session.pending_narration else
             "ended" if node.ending else "awaiting_dice" if check else "ready")
    busy_reason = {"waiting_for_ai": "等待识别行动。", "narrating": "等待 KP 回复。", "ended": "游戏已结束。"}.get(phase)
    acted, waiting = story.round_participation() if story.rules.state.round_number else (set(), set(player_ids) - story.away_players)
    active = ([session.pending_intent.player_id] if session.pending_intent else
              [p for p in check.participants if p not in check.rolls and p not in story.away_players] if check else
              [session.pending_narration.player_id] if session.pending_narration and session.pending_narration.player_id else [])
    owned_items = {item_id for player in story.players.players.values() for item_id in player.inventory}
    active_buffs = {buff.buff_id for player in story.players.players.values() for buff in player.buffs}
    compiled_items = story.item_engine.definitions
    compiled_buffs = story.item_engine.buffs.definitions
    players = []
    for seat, player in enumerate(story.players.players.values()):
        items = []
        for instance in player.item_instances:
            definition = compiled_items[instance.item_id]
            targets = [other for other in player_ids if definition.target == "any" or
                       (definition.target == "self" and player.id == other) or
                       (definition.target == "other" and player.id != other)]
            usable = player.id not in story.away_players and phase == "ready" and definition.trigger == "manual" and instance.remaining != 0 and bool(targets)
            items.append({"id": instance.id, "itemId": public(instance.item_id), "remaining": instance.remaining,
                          "usable": usable, "targetIds": targets if usable else []})
        players.append({"id": player.id, "role": public(player.role), "seatIndex": seat,
                        "presence": "away" if player.id in story.away_players else "present",
                        "description": public(module.role_descriptions.get(player.role, "")),
                        "resourceId": public(resources.roles.get(player.role, player.role)),
                        "attributes": {public(key): value for key, value in player.attributes.items()},
                        "effectiveAttributes": {public(key): value for key, value in story.item_engine.effective_attributes(player).items()},
                        "inventory": {public(key): value for key, value in player.inventory.items()},
                        "items": items, "buffs": [{"id": b.id, "buffId": public(b.buff_id), "remaining": b.remaining}
                                                  for b in player.buffs]})
    actions = []
    queued_players = {entry.player_id for entry in story.check_queue}

    def availability_for(reasons):
        allowed = [target for target, reason in reasons.items() if reason is None]
        return {"enabled": bool(allowed), "targetIds": allowed,
                "reason": None if allowed else public(next(iter(reasons.values())) or "当前不可用。")}

    for action in [*story.current_actions, *story.free_actions()]:
        availability = {}
        queue_availability = {}
        requires_dice = action.check is not None or action.rule_id is not None
        for actor_id in player_ids:
            targets = [actor_id] if action.target_mode == "self" else player_ids
            reasons = {target: busy_reason or story.action_block_reason(action, actor_id, target)
                       for target in targets}
            availability[actor_id] = availability_for(reasons)
            if requires_dice:
                if actor_id in queued_players:
                    queue_availability[actor_id] = {"enabled": False, "targetIds": [], "reason": "该玩家已有排队中的申请。"}
                elif check and not busy_reason:
                    queue_availability[actor_id] = availability_for({
                        target: story.action_block_reason(action, actor_id, target, ignore_pending_check=True)
                        for target in targets})
                else:
                    queue_availability[actor_id] = availability[actor_id]
        actions.append({"id": public(action.id), "name": public(action.name), "targetMode": action.target_mode,
                        "completed": (node.id, action.id) in story.completed_once,
                        "rewardClaimedBy": [p for p in player_ids if story.reward_claimed(action, p)],
                        "availability": availability, "queueAvailability": queue_availability, "requiresDice": requires_dice})
    last_result = session.operation_results[-1] if session.operation_results else None
    last_check = latest_check(session)
    return {
        "gameId": session.slot, "revision": session.revision, "moduleId": module.id,
        "moduleVersion": module.module_version, "moduleTitle": public(module.title),
        "difficulty": session.difficulty, "offline": session.ai_paused, "phase": phase, "busy": False, "activePlayerIds": active,
        "node": {"id": public(node.id), "title": public(node.title), "sceneId": public(node.scene_id),
                 "resourceId": public(resources.scenes.get(node.scene_id, node.scene_id)),
                 "description": public(node.description), "ending": node.ending},
        "players": players, "actions": actions,
        "attributeDefinitions": [{"id": public(a.id), "name": public(a.name), "min": a.minimum,
                                  "max": a.maximum, "default": a.default} for a in module.attributes],
        "itemDefinitions": [{"id": public(item.id), "name": public(item.name), "description": public(item.description),
                             "resourceId": public(resources.items.get(item.id, item.id)),
                             "trigger": compiled_items[item.id].trigger if item.id in compiled_items else None,
                             "target": compiled_items[item.id].target if item.id in compiled_items else None,
                             "charges": compiled_items[item.id].charges if item.id in compiled_items else None}
                            for item in module.items if item.id in owned_items],
        "buffDefinitions": [{"id": public(buff.id), "name": public(buff.name),
                             "resourceId": public(resources.buffs.get(buff.id, buff.id)),
                             "durationUnit": buff.duration.unit, "durationCount": buff.duration.count}
                            for key, buff in compiled_buffs.items() if key in active_buffs],
        "npcs": [{"id": public(npc.id), "name": public(npc.name), "personality": public(npc.personality),
                  "trust": story.npc_trust(npc), "resourceId": public(resources.npcs.get(npc.id, npc.id))}
                 for npc in story.current_npcs()],
        "clues": [{"id": public(clue.id), "title": public(clue.title), "content": public(clue.content)}
                  for clue in story.clues.clues.values() if clue.id in story.clues.revealed_ids],
        "checkQueue": [{"id": entry.id, "playerId": entry.player_id, "actionId": public(entry.action_id),
                        "targetId": entry.target_id, "nodeId": public(entry.node_id)} for entry in story.check_queue],
        "pendingCheck": None if check is None else {
            "id": check.id, "queueEntryId": check.queue_entry_id, "actionId": public(check.action_id), "name": public(check.name),
            "actorId": check.actor_id, "targetId": check.target_id,
            "diceSides": check.dice_sides, "diceCount": len(check.rule.dice_slots), "diceSpec": list(check.rule.dice_slots),
            "condition": public(check.condition_text), "participants": list(check.participants),
            "submitted": {key: list(values) for key, values in check.rolls.items()},
            "waiting": [p for p in check.participants if p not in check.rolls]},
        "lastCheck": last_check, "round": story.rules.state.round_number, "counters": public(story.rule_status()),
        "roundState": {"policy": module.round_policy, "acted": [p for p in player_ids if p in acted],
                       "waiting": [p for p in player_ids if p in waiting],
                       "canStart": phase == "ready" and bool(set(player_ids) - story.away_players) and (module.round_policy == "manual" or not story.rules.state.round_number or not waiting)},
        "lastNarration": public(story.memory.turns[-1].narration) if story.memory.turns else None,
        "pendingNarration": session.pending_narration is not None, "retryNarration": session.retry_narration is not None,
        "pendingIntent": None if session.pending_intent is None else {
            "playerId": session.pending_intent.player_id, "text": public(session.pending_intent.text),
            "targetId": session.pending_intent.target_id},
        "historyCount": len(story.memory.turns), "operationCount": len(session.operation_results),
        "lastResult": last_result,
    }


def game_events(before: dict, after: dict, check: CheckResult | None) -> list[GameEvent]:
    events = []
    for key, kind in (("id", "node_changed"), ("sceneId", "scene_changed")):
        old, new = before["node"][key], after["node"][key]
        if old != new:
            events.append(GameEvent(kind=kind, entityId=new, before=old, after=new))
    old_players = {p["id"]: p for p in before["players"]}
    for player in after["players"]:
        old = old_players[player["id"]]
        if old["presence"] != player["presence"]:
            events.append(GameEvent(kind="presence_changed", entityId=player["id"], playerId=player["id"],
                                    before=old["presence"], after=player["presence"]))
        for field, kind in (("attributes", "attribute_changed"), ("effectiveAttributes", "effective_attribute_changed"),
                            ("inventory", "inventory_changed")):
            for key in sorted(set(old[field]) | set(player[field])):
                previous, current = old[field].get(key, 0), player[field].get(key, 0)
                if previous != current:
                    events.append(GameEvent(kind=kind, entityId=key, playerId=player["id"], before=previous, after=current))
        for field, kind, definition in (("items", "item_changed", "itemId"), ("buffs", "buff_changed", "buffId")):
            previous = {value["id"]: value for value in old[field]}
            current = {value["id"]: value for value in player[field]}
            for key in sorted(set(previous) | set(current)):
                # Presence is explicit even for unlimited/permanent instances whose remaining count is null.
                old_value, new_value = previous.get(key), current.get(key)
                if old_value is not None and new_value is not None and old_value["remaining"] == new_value["remaining"]:
                    continue
                value = new_value or old_value
                events.append(GameEvent(kind=kind, entityId=key, definitionId=value[definition], playerId=player["id"],
                                        before=None if old_value is None else old_value["remaining"] if old_value["remaining"] is not None else "unlimited",
                                        after=None if new_value is None else new_value["remaining"] if new_value["remaining"] is not None else "unlimited"))
    old_clues = {clue["id"] for clue in before["clues"]}
    events.extend(GameEvent(kind="clue_revealed", entityId=clue["id"], label=clue["title"])
                  for clue in after["clues"] if clue["id"] not in old_clues)
    if after["round"] != before["round"]:
        events.append(GameEvent(kind="round_started", entityId=str(after["round"]), before=before["round"], after=after["round"]))
    old_queue = {entry["id"]: entry for entry in before["checkQueue"]}
    new_queue = {entry["id"]: entry for entry in after["checkQueue"]}
    for entry in new_queue.values():
        if entry["id"] not in old_queue:
            events.append(GameEvent(kind="check_queued", entityId=entry["id"], playerId=entry["playerId"]))
    for entry in old_queue.values():
        if entry["id"] not in new_queue:
            events.append(GameEvent(kind="check_queue_removed", entityId=entry["id"], playerId=entry["playerId"]))
    old_check, new_check = before["pendingCheck"], after["pendingCheck"]
    if new_check and (not old_check or new_check["id"] != old_check["id"]):
        events.append(GameEvent(kind="check_requested", entityId=new_check["id"], playerId=new_check["actorId"]))
    rolls = check.rolls if check else new_check["submitted"] if new_check else {}
    check_id = check.id if check else new_check["id"] if new_check else None
    previous_rolls = old_check["submitted"] if old_check and old_check["id"] == check_id else {}
    events.extend(GameEvent(kind="dice_submitted", entityId=check_id, playerId=player, rolls=values)
                  for player, values in rolls.items() if player not in previous_rolls)
    if check:
        events.append(GameEvent(kind="check_resolved", entityId=check.id, playerId=check.actorId, after=check.success))
    elif old_check and not new_check:
        events.append(GameEvent(kind="check_cancelled", entityId=old_check["id"], playerId=old_check["actorId"]))
    if after["node"]["ending"] and not before["node"]["ending"]:
        events.append(GameEvent(kind="game_ended", entityId=after["node"]["id"]))
    return events


def record_operation(session: SaveSession, before: dict, result: ActionResult, *, operation: str,
                     player_id: str | None, waiting_for_ai: bool = False, action_id: str | None = None,
                     item_id: str | None = None, npc_id: str | None = None, target_id: str | None = None, queue_entry_id: str | None = None) -> OperationResult:
    public = session.story.public_text
    check = None
    if result.check_result:
        outcome = result.check_result
        check = CheckResult(id=outcome.check.id, branchId=public(outcome.branch_id), success=outcome.success,
                            rolls=outcome.check.rolls, actorId=outcome.check.actor_id,
                            targetId=outcome.check.target_id, actionId=public(outcome.check.action_id), diceSides=outcome.check.dice_sides, diceSpec=list(outcome.check.rule.dice_slots))
    after = game_state(session)
    status = ("queued" if operation == "queue_check" else "waiting_for_ai" if waiting_for_ai else "check_resolved" if check else
              "dice_recorded" if operation == "dice" and result.pending_check and after["pendingCheck"] else
              "awaiting_dice" if result.pending_check and not before["pendingCheck"] else
              "applied" if result.applied else "blocked")
    events = game_events(before, after, check)
    effects = session.story.module.resources.effects
    for event in events:
        if event.kind == "check_queue_removed":
            event.label = public(result.message)
        key = f"check_resolved:{'success' if check.success else 'failure'}" if event.kind == "check_resolved" and check else event.kind
        resource = effects.get(key, effects.get(event.kind))
        if resource:
            event.effectResourceId = public(resource)
    pending = result.pending_check
    actual_action = check.actionId if check else public(pending.action_id) if pending else public(action_id) if action_id else None
    actual_target = check.targetId if check else pending.target_id if pending else target_id
    recorded = OperationResult(sequence=len(session.operation_results) + 1, operation=operation, queueEntryId=queue_entry_id,
                               playerId=player_id, status=status, applied=result.applied, message=public(result.message),
                               actionId=actual_action, targetId=actual_target, itemId=public(item_id) if item_id else None,
                               npcId=public(result.npc_id or npc_id) if result.npc_id or npc_id else None,
                               check=check, events=events, intentPending=waiting_for_ai)
    session.operation_results.append(recorded)
    return recorded
