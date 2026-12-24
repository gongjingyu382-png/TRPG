import unicodedata

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rule_schema import Text


def normalized_text(text: str) -> str:
    return "".join(character for character in unicodedata.normalize("NFKD", text).casefold() if character.isalnum())


class HiddenClue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Text
    title: Text
    content: Text
    requires_flags: list[Text] = Field(alias="requiresFlags", default_factory=list)
    requires_visited_nodes: list[Text] = Field(alias="requiresVisitedNodes", default_factory=list)
    reveal_by_npc: Text | None = Field(alias="revealByNpc", default=None)
    protected_terms: list[Text] = Field(alias="protectedTerms", min_length=1)

    @model_validator(mode="after")
    def validate_unlock(self) -> "HiddenClue":
        if not self.requires_flags and not self.requires_visited_nodes and self.reveal_by_npc is None:
            raise ValueError("隐藏线索必须定义至少一个解锁条件。")
        if any(not normalized_text(term) for term in self.protected_terms):
            raise ValueError("protectedTerms 必须包含可识别的文字或数字。")
        return self


class ClueManager:
    """隐藏线索保存在本地，根据实际游戏状态逐条解锁。"""

    def __init__(self, clues: list[HiddenClue]):
        self.clues = {clue.id: clue for clue in clues}
        self.visited_nodes: set[str] = set()
        self.revealed_ids: set[str] = set()

    def update(self, node_id: str, flags: set[str]) -> tuple[HiddenClue, ...]:
        self.visited_nodes.add(node_id)
        newly_revealed = []
        for clue in self.clues.values():
            if (clue.id not in self.revealed_ids and clue.reveal_by_npc is None
                    and set(clue.requires_flags).issubset(flags)
                    and set(clue.requires_visited_nodes).issubset(self.visited_nodes)):
                self.revealed_ids.add(clue.id)
                newly_revealed.append(clue)
        return tuple(newly_revealed)

    def reveal_from_npc(self, npc_id: str, flags: set[str]) -> tuple[HiddenClue, ...]:
        revealed = []
        for clue in self.clues.values():
            if (clue.reveal_by_npc == npc_id and clue.id not in self.revealed_ids
                    and set(clue.requires_flags).issubset(flags)
                    and set(clue.requires_visited_nodes).issubset(self.visited_nodes)):
                self.revealed_ids.add(clue.id)
                revealed.append(clue)
        return tuple(revealed)

    def revealed_clues(self) -> list[HiddenClue]:
        return [clue for clue in self.clues.values() if clue.id in self.revealed_ids]

    def public_clues(self) -> str:
        lines = [f"{clue.title}：{clue.content}" for clue in self.revealed_clues()]
        return "\n".join(lines) or "暂无已经公开的隐藏线索。"

    def _locked_spans(self, text: str) -> list[tuple[int, int]]:
        terms = {
            normalized_text(term)
            for clue in self.clues.values() if clue.id not in self.revealed_ids
            for term in (*clue.protected_terms, clue.content)
        }
        if not terms:
            return []

        characters, positions = [], []
        for index, original in enumerate(text):
            for character in unicodedata.normalize("NFKD", original).casefold():
                if character.isalnum():
                    characters.append(character)
                    positions.append(index)
        normalized = "".join(characters)
        spans = []
        for term in terms:
            if not term:
                continue
            start = normalized.find(term)
            while start >= 0:
                spans.append((positions[start], positions[start + len(term) - 1] + 1))
                start = normalized.find(term, start + len(term))
        return sorted(spans)

    def contains_locked(self, text: str) -> bool:
        return bool(self._locked_spans(text))

    def redact(self, text: str) -> str:
        spans = self._locked_spans(text)
        if not spans:
            return text
        merged = []
        for start, end in spans:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        parts = []
        previous = 0
        for start, end in merged:
            parts.extend((text[previous:start], "[尚未公开的信息]"))
            previous = end
        parts.append(text[previous:])
        return "".join(parts)
