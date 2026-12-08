"""CDC の基盤トピックと、テーブルごとの期待トピックを区別する。"""

import re
from dataclasses import dataclass
from enum import Enum


class TopicLayoutError(ValueError):
    """入力された識別子をそのまま表示しない命名エラー。"""


class TopicState(str, Enum):
    """存在とメッセージ観測を混同しないための状態。"""

    NOT_CREATED = "not-created"
    PRESENT_UNOBSERVED = "present-unobserved"


def _topic_name(value):
    """Kafka に渡せる文字、バイト長と予約された名前を検証する。"""
    if not (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9_.-]{1,249}", value)
        and value not in {".", ".."}
        and not value.startswith("__")
    ):
        raise TopicLayoutError("CDC_TOPIC_NAME_INVALID")
    return value


def data_topic_name(prefix, database, qualified_table):
    """Debeziumの出力と同じKafka名に変え、切り詰めが必要なら拒否する。"""
    # Javaのchar単位で置換されるため、補助平面の1文字は2個になる。
    original = f"{prefix}.{database}.{qualified_table}"
    units = original.encode("utf-16-le")
    translated = "".join(
        chr(unit) if re.fullmatch(r"[A-Za-z0-9_.-]", chr(unit)) else "_"
        for index in range(0, len(units), 2)
        for unit in (units[index] + (units[index + 1] << 8),)
    )
    return _topic_name(translated)


@dataclass(frozen=True)
class TopicLayout:
    """基盤用の四役と動的に求めたデータトピックの期待集合。"""

    config: str
    offsets: str
    status: str
    history: str
    data: tuple[str, ...]

    @property
    def infrastructure(self):
        """Connector起動前に契約を検査する永続トピック群。"""
        return self.config, self.offsets, self.status, self.history

    def observe_data(self, observed):
        """存在確認だけでは、メッセージがあるとは判断しない。"""
        return {
            name: TopicState.PRESENT_UNOBSERVED
            if name in observed
            else TopicState.NOT_CREATED
            for name in self.data
        }


def topic_layout(*, infrastructure, prefix, database, enabled_tables):
    """外部設定から期待する名前を作り、役割間の衝突を拒否する。"""
    prefix = _topic_name(prefix)
    infrastructure = tuple(_topic_name(name) for name in infrastructure)
    if len(infrastructure) != 4:
        raise TopicLayoutError("CDC_INFRASTRUCTURE_TOPIC_ROLES_INVALID")
    data = tuple(
        sorted(
            data_topic_name(prefix, database, table)
            for table in enabled_tables
        )
    )
    if not data:
        raise TopicLayoutError("CDC_DATA_TOPIC_SELECTION_EMPTY")
    names = {*infrastructure, *data}
    # Kafkaはメトリクス上でピリオドとアンダースコアを同一視する。
    metric_names = {name.replace(".", "_") for name in names}
    if len(metric_names) != len(infrastructure) + len(data):
        raise TopicLayoutError("CDC_TOPIC_NAME_COLLISION")
    return TopicLayout(*infrastructure, data)
