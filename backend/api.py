"""HTTP entry point for the local multiplayer tabletop client."""
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
import os
from typing import Annotated, Literal, get_args

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from api_contract import ErrorResponse, EventKind, EventResponse, GameStateResponse, GameSummary, HistoryResponse, ModuleReport, ModuleSummary
from api_views import game_state, module_summary, record_operation
from clue_manager import ClueManager
from kp_config import Difficulty, ModuleConfig, build_system_prompt, load_module
from main import ActionDecision, execute_intent, generate_narration, infer_decision, request_narration, suspicious_input
from item_parser import load_or_compile_items
from rule_parser import load_or_compile_rules
from rule_engine import validate_effects
from rule_schema import ExecutableRule
from save_manager import IntentJob, SaveSession, SaveStore
from story_manager import ActionResult, StoryManager

MODULES = Path(__file__).parent / "data" / "modules"


class ApiError(HTTPException):
    def __init__(self, status_code: int, code: str, detail):
        super().__init__(status_code, detail)
        self.code = code


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateGame(RequestModel):
    module_id: str | None = Field(default=None, alias="moduleId")
    module: ModuleConfig | None = None
    slot: str | None = None
    difficulty: Difficulty | None = None
    offline: bool = False
    selected_role_ids: list[str] | None = Field(alias="selectedRoleIds", default=None, min_length=1)
    selected_roles: list[str] | None = Field(alias="selectedRoles", default=None, min_length=1)
    module_version: str | None = Field(alias="moduleVersion", default=None)

    @model_validator(mode="after")
    def one_source(self):
        if (self.module_id is None) == (self.module is None):
            raise ValueError("Provide either moduleId or module.")
        if self.selected_role_ids is not None and self.selected_roles is not None:
            raise ValueError("Provide selectedRoleIds or selectedRoles, not both.")
        return self


class ModuleRequest(RequestModel):
    module: dict


class PrepareRequest(ModuleRequest):
    offline: bool = False


class PublishRequest(ModuleRequest):
    expected_version: str | None = Field(alias="expectedVersion", default=None)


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


class QueueCheckRequest(PlayerRequest):
    action_id: str = Field(alias="actionId", min_length=1)
    target_id: str | None = Field(default=None, alias="targetId")


class PresenceRequest(PlayerRequest):
    presence: Literal["present", "away"]


class CheckRequest(PlayerRequest):
    check_id: str = Field(alias="checkId")


class DiceRequest(CheckRequest):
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


def create_app(store: SaveStore | None = None, *, modules: Path = MODULES, client_factory=open_client) -> FastAPI:
    app = FastAPI(title="TRPG Backend", version="1.1",
                  responses={status: {"model": ErrorResponse} for status in (400, 404, 409, 422)})

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        fallback_codes = {400: "invalid_request", 404: "not_found", 409: "conflict", 422: "validation_error"}
        return JSONResponse(status_code=error.status_code, headers=error.headers, content={
            "code": getattr(error, "code", fallback_codes.get(error.status_code, "request_failed")),
            "message": error.detail if isinstance(error.detail, str) else "请求校验未通过。", "detail": error.detail})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        issues = [{"loc": list(issue["loc"]), "msg": issue["msg"], "type": issue["type"]} for issue in error.errors()]
        return JSONResponse(status_code=422, content={"code": "validation_error", "message": "请求参数不符合接口格式。", "detail": issues})
    origins = [origin.strip() for origin in os.getenv("TRPG_CORS_ORIGINS", "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173").split(",") if origin.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"], allow_headers=["Content-Type"])
    lock = Lock()
    active_games: set[str] = set()
    module_lock = Lock()

    @contextmanager
    def game_lock(game_id):
        with lock:
            if game_id in active_games:
                raise ApiError(409, "game_busy", "当前游戏正在处理请求，请稍后获取最新状态。")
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
            raise ApiError(409, "stale_revision", "游戏状态已更新，请重新获取状态后提交。")
        if isinstance(request, PlayerRequest) and request.player_id not in session.story.players.players:
            raise ApiError(400, "unknown_player", "未知玩家 ID。")
        return session

    def finish(session, client, model):
        job = session.pending_narration
        if job is None:
            return
        story = session.story
        narrative, failed = generate_narration(None if session.ai_paused else client, model,
                                               build_system_prompt(story.module, session.difficulty, story.selected_roles), story, job)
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

    def advance_check_queue(session):
        story = session.story
        if session.pending_intent or session.pending_narration:
            return
        changed = False
        while story.check_queue and story.pending_check is None:
            before = game_state(session)
            entry = story.check_queue.pop(0)
            result = story.activate_queued_check(entry)
            record_operation(session, before, result, operation="activate_check", player_id=entry.player_id,
                             action_id=entry.action_id, target_id=entry.target_id, queue_entry_id=entry.id)
            changed = True
        if changed:
            session.save()

    def require_queue_turn(session):
        if session.story.check_queue and session.story.pending_check is None:
            raise ApiError(409, "check_queue_pending", "请先调用 resume 恢复排队检定。")

    def complete(session, text, result, client, model, *, before, operation, player_id=None, **references):
        story = session.story
        recorded = record_operation(session, before, result, operation=operation, player_id=player_id, **references)
        session.begin_narration(text, story.public_text(result.message), story.public_text(result.message), npc_id=result.npc_id, player_id=player_id)
        finish(session, client, model)
        advance_check_queue(session)
        state = game_state(session)
        state["result"] = recorded
        return state

    def mutate(game_id, request, operation, *, kind, local=False, **references):
        with game_lock(game_id):
            session = load(game_id, request)
            require_queue_turn(session)
            if session.pending_intent:
                raise ApiError(409, "pending_intent", "请先恢复或取消尚未识别的行动。")
            if session.pending_narration:
                raise ApiError(409, "pending_narration", "请先恢复尚未完成的主持回复。")
            if session.story.current_node.ending:
                raise ApiError(409, "game_ended", "游戏已结束。")
            try:
                context = nullcontext((None, "")) if local else game_client(session)
                with context as (client, model):
                    before = game_state(session)
                    text, result = operation(session.story, client, model)
                    return complete(session, text, result, client, model, before=before, operation=kind, player_id=request.player_id, **references)
            except ValueError as error:
                raise ApiError(400, "invalid_dice" if kind == "dice" else "invalid_operation", session.story.public_text(str(error))) from error

    @app.get("/health")
    def health():
        return {"status": "ok"}

    def inspect_module(data: dict) -> tuple[ModuleConfig | None, ModuleReport]:
        try:
            module = ModuleConfig.model_validate(data)
            SaveStore.validate_slot(module.id)
            attributes = {attribute.id: attribute for attribute in module.attributes}
            items = {item.id: item for item in module.items}
            for node in module.nodes:
                for action in node.actions:
                    validate_effects(action.effects, attributes, items,
                                     allow_roll=action.check is not None or action.rule_id is not None)
        except ValidationError as error:
            issues = [f"{'.'.join(str(part) for part in issue['loc']) or 'module'}: {issue['msg']}"
                      for issue in error.errors(include_input=False, include_url=False)]
            return None, ModuleReport(valid=False, issues=issues)
        except ValueError as error:
            return None, ModuleReport(valid=False, issues=[str(error)])
        issues = module.ending_issues()
        allowed_effects = set(get_args(EventKind)) | {"check_resolved:success", "check_resolved:failure"}
        if set(module.resources.effects) - allowed_effects:
            issues.append("resources.effects 引用了未知游戏事件类型。")
        guard = ClueManager(module.hidden_clues)
        public_ids = [module.id, module.module_version, *(node.id for node in module.nodes),
                      *(node.scene_id for node in module.nodes), *(action.id for node in module.nodes for action in node.actions),
                      *(definition.id for definition in [*module.attributes, *module.items, *module.npcs, *module.rule_definitions, *module.buff_definitions]),
                      *(value for mapping in module.resources.model_dump().values() for value in mapping.values())]
        if any(guard.contains_locked(identifier) for identifier in public_ids):
            issues.append("公共 ID 或资源 ID 与受保护线索重叠。请改为稳定且不含秘密的 ID。")
        warnings = ["分支检查基于节点连通性，仍需试玩验证物品、标记及属性条件是否会导致剧情卡死。"]
        dice = sorted({sides for node in module.nodes for action in node.actions if action.check for sides in action.check.dice_slots})
        return module, ModuleReport(valid=not issues, issues=issues, warnings=warnings, module=module_summary(module), diceSides=dice)

    def registered_module(module_id: str) -> ModuleConfig:
        SaveStore.validate_slot(module_id)
        path = modules / f"{module_id}.json"
        if not path.is_file():
            raise HTTPException(404, "模组不存在。")
        module = load_module(path)
        if module.id != module_id:
            raise ValueError("模组文件名与 ID 不一致。")
        return module

    def compile_module(module: ModuleConfig, client, model):
        path = modules / f"{module.id}.json"
        def request_json(messages):
            return request_narration(client, model, messages, json_output=True, max_json_tokens=12000)
        compiler = request_json if client is not None else None
        rules, _ = load_or_compile_rules(module, path, compiler)
        lifecycle, _ = load_or_compile_items(module, path, compiler)
        return rules, lifecycle

    def prepare_module(module: ModuleConfig, offline: bool):
        with (nullcontext((None, "")) if offline else client_factory()) as (client, model):
            if not offline and client is None:
                raise ValueError("未配置联网模型；可使用 offline=true 加载缓存规则。")
            return compile_module(module, client, model)

    @app.get("/modules", response_model=list[ModuleSummary])
    def list_modules():
        summaries = []
        for path in sorted(modules.glob("*.json")):
            try:
                summaries.append(module_summary(registered_module(path.stem)))
            except (ValueError, OSError, HTTPException):
                continue
        return summaries

    @app.get("/modules/schema")
    def module_schema():
        return ModuleConfig.model_json_schema(by_alias=True)

    @app.post("/modules/validate", response_model=ModuleReport)
    def validate_module(request: ModuleRequest):
        _, report = inspect_module(request.module)
        return report

    @app.post("/modules/prepare", response_model=ModuleReport)
    def prepare(request: PrepareRequest):
        module, report = inspect_module(request.module)
        if not report.valid or module is None:
            return report
        try:
            # Compilation populates the same content-addressed cache used by game creation.
            rules, lifecycle = prepare_module(module, request.offline)
            StoryManager(module, rules, lifecycle)
            report.prepared = True
            report.compiledRules = rules
            report.compiledLifecycle = lifecycle
            report.ruleCount = len(rules)
            report.itemCount = len(lifecycle.items)
            report.buffCount = len(lifecycle.buffs)
            report.diceSides = sorted(set(report.diceSides) | {sides for rule in rules.values() if isinstance(rule, ExecutableRule) for sides in rule.dice_slots})
            other_dice = set(report.diceSides) - {6, 8, 10, 12}
            if other_dice:
                report.warnings.append(f"模组使用了额外骰面：{sorted(other_dice)}，前端需支持虚拟骰。")
        except (ValueError, OSError) as error:
            report.valid = False
            report.issues.append(str(error))
        return report

    @app.post("/modules", status_code=201, response_model=ModuleSummary)
    def publish(request: PublishRequest):
        module, report = inspect_module(request.module)
        if not report.valid or module is None:
            raise ApiError(400, "invalid_module", {"issues": report.issues})
        with module_lock:
            path = modules / f"{module.id}.json"
            if path.exists():
                try:
                    current = registered_module(module.id)
                except (ValueError, OSError) as error:
                    raise HTTPException(409, "当前模组文件无法校验，请先修复文件。") from error
                if request.expected_version != current.module_version or module.module_version == current.module_version:
                    raise ApiError(409, "module_version_conflict", "更新模组须提供现有 expectedVersion 及不同的 moduleVersion。")
            elif request.expected_version is not None:
                raise ApiError(409, "module_version_conflict", "模组不存在，无法更新指定版本。")
            modules.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=modules, suffix=".tmp", delete=False) as file:
                    temporary = Path(file.name)
                    file.write(module.model_dump_json(by_alias=True, indent=2))
                os.replace(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            return module_summary(module)

    @app.get("/modules/{module_id}", response_model=ModuleSummary)
    def module_info(module_id: str):
        try:
            return module_summary(registered_module(module_id))
        except (ValueError, OSError) as error:
            raise HTTPException(400, str(error)) from error

    @app.get("/games", response_model=list[GameSummary])
    def list_games():
        database = db()
        summaries = []
        for slot, updated, revision in database.list():
            try:
                snapshot, revision = database.read(slot)
            except ValueError:
                continue
            public = ClueManager(snapshot.module.hidden_clues).redact
            summaries.append({"gameId": slot, "updatedAt": updated, "revision": revision,
                              "moduleId": snapshot.module.id, "moduleVersion": snapshot.module.module_version,
                              "moduleTitle": public(snapshot.module.title), "difficulty": snapshot.difficulty,
                              "roleCount": len(snapshot.players), "ended": any(node.id == snapshot.current_node_id and node.ending for node in snapshot.module.nodes)})
        return summaries

    @app.post("/games", status_code=201, response_model=GameStateResponse, response_model_exclude_unset=True)
    def create(request: CreateGame):
        try:
            if request.module_id is not None:
                module = registered_module(request.module_id)
            else:
                module = request.module
                SaveStore.validate_slot(module.id)
            if module.nodes:
                _, report = inspect_module(module.model_dump(by_alias=True))
                if not report.valid:
                    raise ApiError(400, "invalid_module", {"issues": report.issues})
            if request.module_version is not None and request.module_version != module.module_version:
                raise ApiError(409, "module_version_conflict", "模组版本已更新，请重新获取模组详情。")
            selected_roles = request.selected_roles
            if request.selected_role_ids is not None:
                roles_by_id = {f"p{index}": role for index, role in enumerate(module.roles, start=1)}
                if set(request.selected_role_ids) - set(roles_by_id):
                    raise ValueError("存在未知选角 ID。")
                selected_roles = [roles_by_id[role_id] for role_id in request.selected_role_ids]
            selected_roles = module.select_roles(selected_roles)
            with (nullcontext((None, "")) if request.offline else client_factory()) as (client, model):
                if not request.offline and client is None:
                    raise ValueError("未配置联网模型；可使用 offline=true 加载缓存规则。")
                rules, lifecycle = compile_module(module, client, model)
                session = SaveSession(StoryManager(module, rules, lifecycle, selected_roles=selected_roles), request.difficulty or module.default_difficulty, db(), request.slot)
                session.ai_paused = client is None
                session.save()
                session.begin_narration("游戏开始。", session.story.current_node.description, None)
                finish(session, client, model)
                return game_state(session)
        except (ValueError, OSError) as error:
            raise HTTPException(400, str(error)) from error

    @app.get("/games/{game_id}", response_model=GameStateResponse, response_model_exclude_unset=True)
    def state(game_id: str):
        state = game_state(load(game_id))
        with lock:
            state["busy"] = game_id in active_games
        return state

    @app.get("/games/{game_id}/events", response_model=EventResponse)
    def events(game_id: str, afterSequence: int = 0, limit: int = 50):
        if afterSequence < 0 or not 1 <= limit <= 100:
            raise HTTPException(400, "afterSequence 必须非负，limit 必须为 1 至 100。")
        results = load(game_id).operation_results
        return {"total": len(results), "afterSequence": afterSequence, "operations": results[afterSequence:afterSequence + limit]}

    @app.get("/games/{game_id}/history", response_model=HistoryResponse)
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
        before = game_state(session)
        decision = infer_decision(client, model, story, job.text, job.player_id, job.target_id) if client is not None else None
        if decision is None or decision.unavailable:
            session.ai_paused = True
            result = ActionResult("联网识别尚未完成，行动已保存。可恢复联网重试或取消后选择本地行动。", False)
            recorded = record_operation(session, before, result, operation="action", player_id=job.player_id, waiting_for_ai=True)
            session.save()
            state = game_state(session)
            state["result"] = recorded
            return state
        result = execute_intent(story, job.player_id, job.text, decision)
        return complete(session, job.text, result, client if decision.action_id else None, model,
                        before=before, operation="action", player_id=job.player_id, action_id=decision.action_id, target_id=decision.target_id)

    @app.post("/games/{game_id}/actions", response_model=GameStateResponse, response_model_exclude_unset=True)
    def action(game_id: str, request: ActionRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            story = session.story
            require_queue_turn(session)
            if request.player_id in story.away_players:
                raise ApiError(409, "player_away", "请先返回座位。")
            if session.pending_intent or session.pending_narration:
                raise ApiError(409, "pending_request", "请先恢复或取消待处理请求。")
            if story.current_node.ending:
                raise ApiError(409, "game_ended", "游戏已结束。")
            if request.target_id is not None and request.target_id not in story.players.players:
                raise ApiError(400, "unknown_target", "未知目标玩家 ID。")
            if story.pending_check:
                raise ApiError(400, "pending_check", "请先完成当前检定。")
            text = request.text or request.action_id
            match = story.match_action(text) if request.text is not None else None
            action_id = request.action_id or (match.id if match else None)
            try:
                before = game_state(session)
                online_requested = not session.ai_paused
                with game_client(session) as (client, model):
                    if action_id is not None:
                        result = execute_intent(story, request.player_id, text, ActionDecision(action_id, request.target_id))
                        return complete(session, text, result, client, model, before=before, operation="action", player_id=request.player_id, action_id=action_id, target_id=request.target_id)
                    if suspicious_input(text):
                        result = ActionResult("请以角色身份描述具体的调查行动。", False)
                        return complete(session, text, result, None, model, before=before, operation="action", player_id=request.player_id)
                    if client is None and not online_requested:
                        result = ActionResult("本地主持请选择当前行动或输入准确的行动名称。", False)
                        return complete(session, text, result, None, model, before=before, operation="action", player_id=request.player_id)
                    session.retry_narration = None
                    session.pending_intent = IntentJob(player_id=request.player_id, text=text,
                                                       target_id=request.target_id, node_id=story.current_node_id)
                    session.save()
                    return process_intent(session, client, model)
            except ValueError as error:
                raise HTTPException(400, story.public_text(str(error))) from error

    @app.post("/games/{game_id}/checks/request", response_model=GameStateResponse, response_model_exclude_unset=True)
    def request_check(game_id: str, request: QueueCheckRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            story = session.story
            if story.current_node.ending:
                raise ApiError(409, "game_ended", "游戏已结束。")
            if session.pending_intent or session.pending_narration:
                raise ApiError(409, "pending_request", "请先恢复或取消待处理请求。")
            if request.player_id in story.away_players:
                raise ApiError(409, "player_away", "请先返回座位。")
            before = game_state(session)
            try:
                story.enqueue_check(request.player_id, request.action_id, request.target_id)
            except ValueError as error:
                raise ApiError(400, "invalid_check_request", story.public_text(str(error))) from error
            entry = story.check_queue[-1]
            recorded = record_operation(session, before, ActionResult("已收到检定申请。", True),
                                        operation="queue_check", player_id=request.player_id, action_id=request.action_id,
                                        target_id=request.target_id, queue_entry_id=entry.id)
            session.save()
            advance_check_queue(session)
            state = game_state(session)
            state["result"] = recorded
            return state

    @app.post("/games/{game_id}/presence", response_model=GameStateResponse, response_model_exclude_unset=True)
    def presence(game_id: str, request: PresenceRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            before = game_state(session)
            result = session.story.set_presence(request.player_id, request.presence == "away")
            recorded = record_operation(session, before, result, operation="presence", player_id=request.player_id)
            session.save()
            advance_check_queue(session)
            state = game_state(session)
            state["result"] = recorded
            return state

    @app.post("/games/{game_id}/dice", response_model=GameStateResponse, response_model_exclude_unset=True)
    def dice(game_id: str, request: DiceRequest):
        return mutate(game_id, request, lambda story, client, model: (
            f"{request.player_id} 投骰 {request.rolls}", story.resolve_check(request.check_id, request.rolls, request.player_id)), kind="dice")

    @app.post("/games/{game_id}/checks/cancel", response_model=GameStateResponse, response_model_exclude_unset=True)
    def cancel_check(game_id: str, request: CheckRequest):
        return mutate(game_id, request, lambda story, client, model: (
            "取消检定", story.cancel_check(request.check_id, request.player_id)), kind="cancel_check", local=True)

    @app.post("/games/{game_id}/items", response_model=GameStateResponse, response_model_exclude_unset=True)
    def item(game_id: str, request: ItemRequest):
        def operation(story, client, model):
            if request.target_id is not None and request.target_id not in story.players.players:
                raise ValueError("未知目标玩家 ID。")
            return request.item_id, story.use_item(request.player_id, request.item_id, request.target_id)
        return mutate(game_id, request, operation, kind="item", item_id=request.item_id, target_id=request.target_id)

    @app.post("/games/{game_id}/talk", response_model=GameStateResponse, response_model_exclude_unset=True)
    def talk(game_id: str, request: TalkRequest):
        return mutate(game_id, request, lambda story, client, model: (
            request.text, ActionResult("请以角色身份提出具体问题。", False) if suspicious_input(request.text)
            else story.talk_npc(request.player_id, request.npc_id, request.text)), kind="talk", npc_id=request.npc_id)

    @app.post("/games/{game_id}/round", response_model=GameStateResponse, response_model_exclude_unset=True)
    def start_round(game_id: str, request: PlayerRequest):
        return mutate(game_id, request, lambda story, client, model: ("开始回合", story.start_round(request.player_id)), kind="round")

    @app.post("/games/{game_id}/mode", response_model=GameStateResponse, response_model_exclude_unset=True)
    def mode(game_id: str, request: ModeRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            session.ai_paused = request.offline
            session.save()
            return game_state(session)

    @app.post("/games/{game_id}/resume", response_model=GameStateResponse, response_model_exclude_unset=True)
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
                    narrative, failed = generate_narration(client, model, build_system_prompt(story.module, session.difficulty, story.selected_roles),
                                                           story, session.retry_narration, retry=True)
                    if narrative:
                        if session.retry_narration.npc_id and session.retry_narration.result_message:
                            narrative = story.public_text(session.retry_narration.result_message + "\n" + narrative)
                        session.replace_fallback(narrative)
                    elif failed:
                        session.ai_paused = True
                        session.save()
            advance_check_queue(session)
            return game_state(session)

    @app.post("/games/{game_id}/cancel-intent", response_model=GameStateResponse, response_model_exclude_unset=True)
    def cancel_intent(game_id: str, request: RevisionRequest):
        with game_lock(game_id):
            session = load(game_id, request)
            session.pending_intent = None
            session.save()
            return game_state(session)

    @app.post("/games/{game_id}/save", response_model=GameStateResponse, response_model_exclude_unset=True)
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
