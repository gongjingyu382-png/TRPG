from dataclasses import dataclass, field, replace

from rule_schema import EventType, HistoryValue


@dataclass(frozen=True)
class RuleEvent:
    event: EventType
    actor_id: str
    target_id: str
    node_id: str
    action_id: str | None = None
    branch_id: str | None = None
    success: bool | None = None
    rolls: dict[str, tuple[int, ...]] = field(default_factory=dict)


@dataclass
class RuleState:
    counters: dict[str, dict[str, int]] = field(default_factory=dict)
    history: list[RuleEvent] = field(default_factory=list)
    round_number: int = 0


@dataclass
class EvaluationContext:
    state: RuleState
    actor_id: str
    target_id: str
    rolls: dict[str, tuple[int, ...]] = field(default_factory=dict)
    variables: dict[str, dict[str, int]] = field(default_factory=dict)

    def with_target(self, target_id: str) -> "EvaluationContext":
        return replace(self, target_id=target_id)

    def dice(self, scope: str) -> list[int]:
        if scope == "all":
            return [value for results in self.rolls.values() for value in results]
        return list(self.rolls.get(self.actor_id if scope == "actor" else self.target_id, ()))

    def state_values(self, store: str, scope: str) -> dict[str, int]:
        owner = "global" if scope == "global" else (self.actor_id if scope == "actor" else self.target_id)
        values = self.state.counters if store == "counter" else self.variables
        return values.setdefault(owner, {})

    def history_count(self, query: HistoryValue) -> int:
        owner = None if query.scope == "all" else (self.actor_id if query.scope == "actor" else self.target_id)
        count = 0
        for event in reversed(self.state.history):
            if event.event != query.event or (owner is not None and owner != event.actor_id):
                continue
            if query.action_id is not None and event.action_id != query.action_id:
                continue
            if query.node_id is not None and event.node_id != query.node_id:
                continue
            matches = ((query.success is None or query.success == event.success)
                       and (query.branch_id is None or query.branch_id == event.branch_id))
            if matches:
                count += 1
            elif query.consecutive:
                break
        return count
