"""HTTP entry point for the local multiplayer tabletop client."""
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Lock
import os
from typing import Annotated

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kp_config import Difficulty, ModuleConfig, build_system_prompt, load_module
from main import ActionDecision, execute_intent, generate_narration, infer_decision, request_narration, suspicious_input
from item_parser import load_or_compile_items
from rule_parser import load_or_compile_rules
from save_manager import IntentJob, SaveSession, SaveStore
from story_manager import ActionResult, StoryManager

MODULES = Path(__file__).parent / "data" / "modules"


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateGame(RequestModel):
    module_id: str | None = Field(default=None, alias="moduleId")
    module: dict | None = None
    slot: str | None = None
    difficulty: Difficulty | None = None
    offline: bool = False

    @model_validator(mode="after")
    def one_source(self):
        if (self.module_id is None) == (self.module is None):
            raise ValueError("Provide either moduleId or module.")
        return self


class RevisionRequest(RequestModel):
    revision: int = Field(alias="expectedRevision", ge=1, strict=True)


class PlayerRequest(RevisionRequest):
    player_id: str = Field(alias="playerId", min_length=1)


class ActionRequest(PlayerRequest):
    action_id: str | None = Field(default=None, alias="actionId")
    text: str | None = Field(default=None, max_length=2000)
    target_id: str | None = Field(default=None, alias="targetId")

    @model_validator(mode="after")
    def one_action(self):
        if (self.action_id is None) == (self.text is None) or not (self.action_id or self.text or "").strip():
            raise ValueError("Provide either actionId or nonempty text.")
        return self


class DiceRequest(PlayerRequest):
    check_id: str = Field(alias="checkId")
    rolls: list[Annotated[int, Field(strict=True, ge=1, le=100)]] = Field(min_length=1, max_length=20)


class ItemRequest(PlayerRequest):
    item_id: str = Field(alias="itemId")
    target_id: str | None = Field(default=None, alias="targetId")


class TalkRequest(PlayerRequest):
    npc_id: str = Field(alias="npcId")
    text: str = Field(min_length=1, max_length=2000)


class ModeRequest(RevisionRequest):
    offline: bool


class CopyRequest(RevisionRequest):
    slot: str


@contextmanager
def open_client():
    load_dotenv(Path(__file__).with_name(".env"))
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-flash").strip() or "deepseek-flash"
    if not key:
        yield None, model
        return
    with OpenAI(api_key=key, base_url="https://api.deepseek.com", timeout=15.0, max_retries=0) as client:
        yield client, model


def game_state(session: SaveSession) -> dict:
    story = session.story
    public = story.public_text
    check = story.pending_check
    node = story.current_node
    return {
        "gameId": session.slot, "revision": session.revision, "moduleTitle": public(story.module.title),
        "difficulty": session.difficulty, "offline": session.ai_paused,
        "node": {"id": public(node.id), "title": public(node.title), "sceneId": public(node.scene_id),
                 "description": public(node.description), "ending": node.ending},
        "players": [{"id": p.id, "role": public(p.role),
                     "attributes": {public(key): value for key, value in p.attributes.items()},
                     "effectiveAttributes": {public(key): value for key, value in story.item_engine.effective_attributes(p).items()},
                     "inventory": {public(key): value for key, value in p.inventory.items()},
                     "items": [{"id": i.id, "itemId": public(i.item_id), "remaining": i.remaining} for i in p.item_instances],
                     "buffs": [{"id": b.id, "buffId": public(b.buff_id), "remaining": b.remaining} for b in p.buffs]}
                    for p in story.players.players.values()],
        "actions": [{"id": public(a.id), "name": public(a.name), "targetMode": a.target_mode,
                     "completed": (node.id, a.id) in story.completed_once,
                     "rewardClaimedBy": [p for p in story.players.players if story.reward_claimed(a, p)]}
                    for a in [*story.current_actions, *story.free_actions()]],
        "npcs": [{"id": public(npc.id), "name": public(npc.name), "personality": public(npc.personality),
                  "trust": story.npc_trust(npc)} for npc in story.current_npcs()],
        "clues": [{"id": public(clue.id), "title": public(clue.title), "content": public(clue.content)}
                  for clue in story.clues.clues.values() if clue.id in story.clues.revealed_ids],
        "pendingCheck": None if check is None else {
            "id": check.id, "name": public(check.name), "actorId": check.actor_id, "targetId": check.target_id,
            "diceSides": check.dice_sides, "diceCount": check.rule.dice_count,
            "condition": public(check.condition_text), "participants": check.participants,
            "submitted": check.rolls, "waiting": [p for p in check.participants if p not in check.rolls]},
        "round": story.rules.state.round_number, "counters": public(story.rule_status()),
        "lastNarration": public(story.memory.turns[-1].narration) if story.memory.turns else None,
        "pendingNarration": session.pending_narration is not None,
        "retryNarration": session.retry_narration is not None,
        "pendingIntent": None if session.pending_intent is None else {
            "playerId": session.pending_intent.player_id, "text": public(session.pending_intent.text),
            "targetId": session.pending_intent.target_id},
        "historyCount": len(story.memory.turns),
    }


def create_app(store: SaveStore | None = None, *, modules: Path = MODULES, client_factory=open_client) -> FastAPI:
    app = FastAPI(title="TRPG Backend", version="1.0")
    origins = [origin.strip() for origin in os.getenv("TRPG_CORS_ORIGINS", "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173").split(",") if origin.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"], allow_headers=["Content-Type"])
    lock = Lock()
    active_games: set[str] = set()

    @contextmanager
    def game_lock(game_id):
        with lock:
            if game_id in active_games:
                raise HTTPException(409, "当前游戏正在处理请求，请稍后获取最新状态。")
            active_games.add(game_id)
        try:
            yield
        finally:
            with lock:
                active_games.remove(game_id)

    def db():
        return store if store is not None else SaveStore()

    def load(game_id: str, request: RevisionRequest | None = None) -> SaveSession:
        try:
            session = SaveSession.load(db(), game_id)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        if request is not None and session.revision != request.revision:
            raise HTTPException(409, "游戏状态已更新，请重新获取状态后提交。")
        if isinstance(request, PlayerRequest) and request.player_id not in session.story.players.players:
            raise HTTPException(400, "未知玩家 ID。")
        return session

    def finish(session, client, model):
        job = session.pending_narration
        if job is None:
            return
        story = session.story
        narrative, failed = generate_narration(None if session.ai_paused else client, model,
                                               build_system_prompt(story.module, session.difficulty), story, job)
        if failed:
            session.ai_paused = True
        if narrative and job.npc_id and job.result_message:
            narrative = story.public_text(job.result_message + "\n" + narrative)
        session.finish_narration(narrative or story.public_text(job.fallback), retryable=failed)

    @contextmanager
    def game_client(session):
        if session.ai_paused:
            yield None, ""
        else:
            with client_factory() as (client, model):
                if client is None:
                    session.ai_paused = True
                yield client, model

    def complete(session, text, result, client, model, *, player_id=None):
        story = session.story
        session.begin_narration(text, story.public_text(result.message), story.public_text(result.message), npc_id=result.npc_id, player_id=player_id)
        finish(session, client, model)
        state = game_state(session)
        state["result"] = {"applied": result.applied, "message": story.public_text(result.message)}
        if result.check_result:
            outcome = result.check_result
            state["result"]["check"] = {"id": outcome.check.id, "branchId": story.public_text(outcome.branch_id),
                                           "success": outcome.success, "rolls": outcome.check.rolls}
        return state

    def mutate(game_id, request, operation):
        with game_lock(game_id):
            session = load(game_id, request)
            if session.pending_intent:
                raise HTTPException(409, "请先恢复或取消尚未识别的行动。")
            if session.pending_narration:
                raise HTTPException(409, "请先恢复尚未完成的主持回复。")
            if session.story.current_node.ending:
                raise HTTPException(409, "游戏已结束。")
            try:
                with game_client(session) as (client, model):
                    text, result = operation(session.story, client, model)
                    return complete(session, text, result, client, model, player_id=request.player_id)
            except ValueError as error:
                raise HTTPException(400, session.story.public_text(str(error))) from error

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/modules")
    def list_modules():
        return [{"id": path.stem, "title": load_module(path).title} for path in sorted(modules.glob("*.json"))]

    @app.get("/games")
    def list_games():
        return [{"gameId": slot, "updatedAt": updated, "revision": revision} for slot, updated, revision in db().list()]

    @app.post("/games", status_code=201)
    def create(request: CreateGame):
        try:
            if request.module_id is not None:
                SaveStore.validate_slot(request.module_id)
                path = modules / f"{request.module_id}.json"
                module = load_module(path)
            else:
                module = ModuleConfig.model_validate(request.module)
                SaveStore.validate_slot(module.id)
                path = modules / f"{module.id}.json"
            with (nullcontext((None, "")) if request.offline else client_factory()) as (client, model):
                if not request.offline and client is None:
                    raise ValueError("未配置联网模型；可使用 offline=true 加载缓存规则。")
                def request_json(messages):
                    return request_narration(client, model, messages, json_output=True, max_json_tokens=12000)
                compiler = request_json if client is not None else None
                rules, _ = load_or_compile_rules(module, path, compiler)
                lifecycle, _ = load_or_compile_items(module, path, compiler)
                session = SaveSession(StoryManager(module, rules, lifecycle), request.difficulty or module.default_difficulty, db(), request.slot)
                session.ai_paused = client is None
                session.save()
                session.begin_narration("游戏开始。", session.story.current_node.description, None)
                finish(session, client, model)
                return game_state(session)
        except (ValueError, OSError) as error:
            raise HTTPException(400, str(error)) from error

    @app.get("/games/{game_id}")
    def state(game_id: str):
        return game_state(load(game_id))

    @app.get("/games/{game_id}/history")
    def history(game_id: str, offset: int = 0, limit: int = 50, npcId: str | None = None, playerId: str | None = None):
        if offset < 0 or not 1 <= limit <= 100:
            raise HTTPException(400, "offset 必须非负，limit 必须为 1 至 100。")
        story = load(game_id).story
        turns = [(index, turn) for index, turn in enumerate(story.memory.turns)
                 if (npcId is None or turn.npc_id == npcId) and (playerId is None or turn.player_id == playerId)]
        return {"total": len(turns), "offset": offset, "turns": [
            {"index": index, "playerId": turn.player_id, "npcId": turn.npc_id, "nodeId": turn.node_id,
             "timestamp": turn.timestamp, "text": story.public_text(turn.player),
             "narration": story.public_text(turn.narration), "result": story.public_text(turn.result) if turn.result else None}
            for index, turn in turns[offset:offset + limit]]}

    def process_intent(session, client, model):
        job = session.pending_intent
        story = session.story
        decision = infer_decision(client, model, story, job.text, job.player_id, job.target_id) if client is not None else None
        if decision is None or decision.unavailable:
            session.ai_paused = True
            session.save()
            state = game_state(session)
            state["result"] = {"applied": False, "intentPending": True,
                               "message": "联网识别尚未完成，行动已保存。可恢复联网重试或取消后选择本地行动。"}
            return state
        result = execute_intent(story, job.player_id, job.text, decision)
        return complete(session, job.text, result, client if decision.action_id else None, model, player_id=job.player_id)

    @app.post("/games/{game_id}/actions")
    def action(game_id: str, request: ActionRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            story = session.story
            if session.pending_intent or session.pending_narration:
                raise HTTPException(409, "请先恢复或取消待处理请求。")
            if story.current_node.ending:
                raise HTTPException(409, "游戏已结束。")
            if request.target_id is not None and request.target_id not in story.players.players:
                raise HTTPException(400, "未知目标玩家 ID。")
            if story.pending_check:
                raise HTTPException(400, "请先完成当前检定。")
            text = request.text or request.action_id
            match = story.match_action(text) if request.text is not None else None
            action_id = request.action_id or (match.id if match else None)
            try:
                online_requested = not session.ai_paused
                with game_client(session) as (client, model):
                    if action_id is not None:
                        result = execute_intent(story, request.player_id, text, ActionDecision(action_id, request.target_id))
                        return complete(session, text, result, client, model, player_id=request.player_id)
                    if suspicious_input(text):
                        result = ActionResult("请以角色身份描述具体的调查行动。", False)
                        return complete(session, text, result, None, model, player_id=request.player_id)
                    if client is None and not online_requested:
                        result = ActionResult("本地主持请选择当前行动或输入准确的行动名称。", False)
                        return complete(session, text, result, None, model, player_id=request.player_id)
                    session.retry_narration = None
                    session.pending_intent = IntentJob(player_id=request.player_id, text=text,
                                                       target_id=request.target_id, node_id=story.current_node_id)
                    session.save()
                    return process_intent(session, client, model)
            except ValueError as error:
                raise HTTPException(400, story.public_text(str(error))) from error

    @app.post("/games/{game_id}/dice")
    def dice(game_id: str, request: DiceRequest):
        return mutate(game_id, request, lambda story, client, model: (
            f"{request.player_id} 投骰 {request.rolls}", story.resolve_check(request.check_id, request.rolls, request.player_id)))

    @app.post("/games/{game_id}/items")
    def item(game_id: str, request: ItemRequest):
        def operation(story, client, model):
            if request.target_id is not None and request.target_id not in story.players.players:
                raise ValueError("未知目标玩家 ID。")
            return request.item_id, story.use_item(request.player_id, request.item_id, request.target_id)
        return mutate(game_id, request, operation)

    @app.post("/games/{game_id}/talk")
    def talk(game_id: str, request: TalkRequest):
        return mutate(game_id, request, lambda story, client, model: (
            request.text, ActionResult("请以角色身份提出具体问题。", False) if suspicious_input(request.text)
            else story.talk_npc(request.player_id, request.npc_id, request.text)))

    @app.post("/games/{game_id}/round")
    def start_round(game_id: str, request: PlayerRequest):
        return mutate(game_id, request, lambda story, client, model: ("开始回合", story.start_round(request.player_id)))

    @app.post("/games/{game_id}/mode")
    def mode(game_id: str, request: ModeRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            session.ai_paused = request.offline
            session.save()
            return game_state(session)

    @app.post("/games/{game_id}/resume")
    def resume(game_id: str, request: RevisionRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            online_requested = not session.ai_paused
            with game_client(session) as (client, model):
                if session.pending_intent:
                    return process_intent(session, client, model)
                if session.pending_narration:
                    if client is None and online_requested:
                        session.save()
                    else:
                        finish(session, client, model)
                elif session.retry_narration and client is not None:
                    story = session.story
                    narrative, failed = generate_narration(client, model, build_system_prompt(story.module, session.difficulty),
                                                           story, session.retry_narration, retry=True)
                    if narrative:
                        if session.retry_narration.npc_id and session.retry_narration.result_message:
                            narrative = story.public_text(session.retry_narration.result_message + "\n" + narrative)
                        session.replace_fallback(narrative)
                    elif failed:
                        session.ai_paused = True
                        session.save()
            return game_state(session)

    @app.post("/games/{game_id}/cancel-intent")
    def cancel_intent(game_id: str, request: RevisionRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            session.pending_intent = None
            session.save()
            return game_state(session)

    @app.post("/games/{game_id}/save")
    def save(game_id: str, request: CopyRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            try:
                session.save(request.slot)
            except ValueError as error:
                raise HTTPException(400, str(error)) from error
            return game_state(load(request.slot))

    return app


app = create_app()
