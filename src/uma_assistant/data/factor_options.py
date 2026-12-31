from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from uma_assistant.domain.enums import FactorType


@dataclass(frozen=True, slots=True)
class SpecifiedFactorOption:
    """Selectable blue/pink factor used by the completion-factor selector."""

    factor_id: str
    name: str
    factor_type: FactorType
    aliases: tuple[str, ...] = ()

    @property
    def requires_a_aptitude(self) -> bool:
        return self.factor_type is FactorType.PINK

    @property
    def type_label(self) -> str:
        return "蓝色因子" if self.factor_type is FactorType.BLUE else "粉色因子"

    @property
    def display_label(self) -> str:
        return f"{self.type_label} · {self.name}"


# The completion screen exposes five blue basic-stat factors and ten pink
# aptitude factors. Blue factors are always selectable; pink factors require
# the corresponding aptitude to be at least A at completion.
SPECIFIED_FACTOR_OPTIONS: tuple[SpecifiedFactorOption, ...] = (
    SpecifiedFactorOption(
        "blue_speed",
        "スピード",
        FactorType.BLUE,
        ("speed", "speed_1", "スピード因子", "速度", "速度因子"),
    ),
    SpecifiedFactorOption(
        "blue_stamina",
        "スタミナ",
        FactorType.BLUE,
        ("stamina", "stamina_1", "スタミナ因子", "体力", "持久力"),
    ),
    SpecifiedFactorOption(
        "blue_power",
        "パワー",
        FactorType.BLUE,
        ("power", "power_1", "パワー因子", "力量", "力量因子"),
    ),
    SpecifiedFactorOption(
        "blue_guts",
        "根性",
        FactorType.BLUE,
        ("guts", "guts_1", "根性因子"),
    ),
    SpecifiedFactorOption(
        "blue_wisdom",
        "賢さ",
        FactorType.BLUE,
        ("wisdom", "wisdom_1", "賢さ因子", "智力", "智慧"),
    ),
    SpecifiedFactorOption(
        "pink_turf",
        "芝",
        FactorType.PINK,
        ("turf", "grass", "草地", "草地因子", "芝因子"),
    ),
    SpecifiedFactorOption(
        "pink_dirt",
        "ダート",
        FactorType.PINK,
        ("dirt", "sand", "泥地", "沙地", "ダート因子"),
    ),
    SpecifiedFactorOption(
        "pink_short",
        "短距離",
        FactorType.PINK,
        ("short", "sprint", "短距离", "短距離因子"),
    ),
    SpecifiedFactorOption(
        "pink_mile",
        "マイル",
        FactorType.PINK,
        ("mile", "英里", "マイル因子"),
    ),
    SpecifiedFactorOption(
        "pink_medium",
        "中距離",
        FactorType.PINK,
        ("medium", "middle", "中距离", "中距離因子"),
    ),
    SpecifiedFactorOption(
        "pink_long",
        "長距離",
        FactorType.PINK,
        ("long", "长距离", "長距離因子"),
    ),
    SpecifiedFactorOption(
        "pink_nige",
        "逃げ",
        FactorType.PINK,
        ("nige", "runner", "逃", "逃げ因子"),
    ),
    SpecifiedFactorOption(
        "pink_senko",
        "先行",
        FactorType.PINK,
        ("senko", "leader", "領先", "先行因子"),
    ),
    SpecifiedFactorOption(
        "pink_sashi",
        "差し",
        FactorType.PINK,
        ("sashi", "betweener", "差", "差し因子"),
    ),
    SpecifiedFactorOption(
        "pink_oikomi",
        "追込",
        FactorType.PINK,
        ("oikomi", "chaser", "追", "追込因子"),
    ),
)


def _lookup_key(value: object) -> str:
    return "".join(str(value or "").strip().casefold().split())


_OPTIONS_BY_KEY: dict[str, SpecifiedFactorOption] = {}
for _option in SPECIFIED_FACTOR_OPTIONS:
    for _value in (_option.factor_id, _option.name, *_option.aliases):
        _key = _lookup_key(_value)
        if _key:
            _OPTIONS_BY_KEY.setdefault(_key, _option)


def specified_factor_option(value: object) -> SpecifiedFactorOption | None:
    key = _lookup_key(value)
    return _OPTIONS_BY_KEY.get(key) if key else None


def canonical_specified_factor_id(value: object) -> str:
    raw = str(value or "").strip()
    option = specified_factor_option(raw)
    return option.factor_id if option is not None else raw


def specified_factor_type(value: object) -> str:
    option = specified_factor_option(value)
    return option.factor_type.value if option is not None else ""


def aptitude_grade_for_factor(
    factor_id: object,
    aptitude_grades: Mapping[str, object],
) -> str:
    """Read an aptitude grade by canonical id, Japanese name, alias, or raw id."""

    raw = str(factor_id or "").strip()
    if not raw:
        return ""
    normalized_grades = {
        _lookup_key(key): str(value or "").strip().upper()
        for key, value in (aptitude_grades or {}).items()
    }
    option = specified_factor_option(raw)
    keys = [raw]
    if option is not None:
        keys.extend((option.factor_id, option.name, *option.aliases))
    for key in keys:
        grade = normalized_grades.get(_lookup_key(key))
        if grade:
            return grade
    return ""


def aptitude_meets_a(grade: object) -> bool:
    return str(grade or "").strip().upper() in {"A", "S"}
