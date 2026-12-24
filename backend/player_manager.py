from dataclasses import dataclass, field

from kp_config import ModuleConfig
from item_schema import BuffInstance, ItemInstance


@dataclass(frozen=True)
class AttributeChange:
    attribute_id: str
    before: int
    after: int
    player_id: str | None = None


@dataclass(frozen=True)
class ItemChange:
    item_id: str
    before: int
    after: int
    player_id: str
    deltas: tuple[int, ...] = ()


@dataclass(frozen=True)
class ActionRecord:
    action_id: str
    node_id: str
    target_id: str
    message: str
    check_id: str | None = None
    dice_result: int | None = None
    success: bool | None = None
    branch_id: str | None = None
    rolls: dict[str, tuple[int, ...]] = field(default_factory=dict)


@dataclass
class PlayerState:
    id: str
    role: str
    attributes: dict[str, int] = field(default_factory=dict)
    inventory: dict[str, int] = field(default_factory=dict)
    actions: list[ActionRecord] = field(default_factory=list)
    item_instances: list[ItemInstance] = field(default_factory=list)
    buffs: list[BuffInstance] = field(default_factory=list)


class PlayerManager:
    def __init__(self, module: ModuleConfig, selected_roles: list[str] | None = None):
        self.attribute_definitions = {attribute.id: attribute for attribute in module.attributes}
        self.item_definitions = {item.id: item for item in module.items}
        defaults = {attribute.id: attribute.default for attribute in module.attributes}
        selected = module.roles if selected_roles is None else selected_roles
        role_ids = {role: f"p{index}" for index, role in enumerate(module.roles, start=1)}
        self.players = {
            role_ids[role]: PlayerState(
                id=role_ids[role], role=role,
                attributes={**defaults, **module.role_attributes.get(role, {})},
                inventory={item: count for item, count in module.role_inventories.get(role, {}).items() if count},
            )
            for role in selected
        }

    @property
    def first_id(self) -> str:
        return next(iter(self.players))

    def find(self, identifier: str) -> PlayerState | None:
        return self.players.get(identifier) or next((player for player in self.players.values() if player.role == identifier), None)

    def commit(self, attributes: tuple[AttributeChange, ...], items: tuple[ItemChange, ...]) -> None:
        # 先校验整批效果，再修改状态，避免部分成功、部分失败。
        for change in attributes:
            player = self.players.get(change.player_id)
            if player is None or player.attributes.get(change.attribute_id) != change.before:
                raise ValueError("角色属性已变化，无法应用过期的结算结果。")
        for change in items:
            player = self.players.get(change.player_id)
            if player is None or player.inventory.get(change.item_id, 0) != change.before or change.after < 0:
                raise ValueError("角色背包已变化，无法应用过期的结算结果。")

        for change in attributes:
            self.players[change.player_id].attributes[change.attribute_id] = change.after
        for change in items:
            inventory = self.players[change.player_id].inventory
            if change.after:
                inventory[change.item_id] = change.after
            else:
                inventory.pop(change.item_id, None)

    def status(self) -> str:
        lines = []
        for player in self.players.values():
            attributes = "、".join(f"{self.attribute_definitions[key].name} {value}" for key, value in player.attributes.items()) or "无数值属性"
            inventory = "、".join(f"{self.item_definitions[key].name}×{value}" for key, value in player.inventory.items()) or "空"
            lines.append(f"{player.id} {player.role}：{attributes}；背包：{inventory}")
        return "\n".join(lines)

    def history(self) -> str:
        lines = []
        for player in self.players.values():
            lines.append(f"{player.id} {player.role}：")
            lines.extend(f"  {record.message}" for record in player.actions)
            if not player.actions:
                lines.append("  暂无已结算行动。")
        return "\n".join(lines)
