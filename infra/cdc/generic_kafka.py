"""Kafka を同一グループ内で読み、実 Topic ID と同期確定を照合する。"""

import logging
import time
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from struct import pack

from infra.cdc.generic_contract import (
    CAPTURE_HEADER,
    BoundaryError,
    Delivery,
    Position,
)

_RDKAFKA_LOG = logging.Logger("foundation_r.cdc.suppressed_kafka")
_RDKAFKA_LOG.disabled = True


def _canonical_topic_id(topic_id):
    """librdkafka の符号付き2語から Kafka の標準 URL-safe ID を得る。"""
    from confluent_kafka import Uuid

    if type(topic_id) is not Uuid:
        raise BoundaryError("TOPIC_ID_UNVERIFIED")
    most = topic_id.get_most_significant_bits()
    least = topic_id.get_least_significant_bits()
    if most == 0 and least == 0:
        raise BoundaryError("TOPIC_ID_UNVERIFIED")
    # str(Uuid) は通常 Base64 なので / と + を含みうる。
    return (
        urlsafe_b64encode(pack(">qq", most, least)).decode("ascii").rstrip("=")
    )


@dataclass(frozen=True)
class BrokerPartition:
    """観測時点のブローカー識別子と配送可能範囲。"""

    cluster_id: str
    topic_id: str
    topic: str
    partition: int
    low: int
    high: int
    committed: int | None


class KafkaDeliveries:
    """自動コミット・自動オフセット前進を行わないアダプター。"""

    def __init__(self, settings, group_id, *, timeout=10):
        """接続設定から管理 API と Consumer を独立に構成する。"""
        from confluent_kafka import Consumer
        from confluent_kafka.admin import AdminClient

        self._timeout = timeout
        safe_settings = {
            **settings,
            "logger": _RDKAFKA_LOG,
            "log_level": 0,
        }
        self._admin = AdminClient(safe_settings)
        self._consumer = Consumer(
            {
                **safe_settings,
                "group.id": group_id,
                "partition.assignment.strategy": "range",
                "enable.auto.commit": False,
                "enable.auto.offset.store": False,
                "auto.offset.reset": "error",
                "allow.auto.create.topics": False,
                "isolation.level": "read_committed",
                "queued.max.messages.kbytes": 16 * 1024,
                "fetch.max.bytes": 16 * 1024 * 1024,
            }
        )
        self._assigned = {}

    def describe(self, topic, partition):
        """管理 API の ID と Consumer の位置を同じブローカーから得る。"""
        from confluent_kafka import (
            OFFSET_INVALID,
            TopicCollection,
            TopicPartition,
        )

        try:
            metadata = self._admin.list_topics(timeout=self._timeout)
            cluster_id = metadata.cluster_id
            result = self._admin.describe_topics(
                TopicCollection([topic]), request_timeout=self._timeout
            )[topic].result(timeout=self._timeout)
            if (
                not any(item.id == partition for item in result.partitions)
                or result.name != topic
            ):
                raise BoundaryError("TOPIC_ID_UNVERIFIED")
            topic_id = _canonical_topic_id(getattr(result, "topic_id", None))
            tp = TopicPartition(topic, partition)
            low, high = self._consumer.get_watermark_offsets(
                tp, timeout=self._timeout, cached=False
            )
            rows = self._consumer.committed([tp], timeout=self._timeout)
            if len(rows) != 1 or rows[0].error is not None:
                raise BoundaryError("KAFKA_OFFSET_UNVERIFIED")
            committed = rows[0].offset
            if (
                type(low) is not int
                or type(high) is not int
                or not 0 <= low <= high
                or type(committed) is not int
                or (committed < 0 and committed != OFFSET_INVALID)
            ):
                raise BoundaryError("KAFKA_OFFSET_UNVERIFIED")
            Position(cluster_id, topic_id, topic, partition, 0)
        except BoundaryError:
            raise
        except Exception:
            raise BoundaryError("KAFKA_METADATA_UNAVAILABLE") from None
        return BrokerPartition(
            cluster_id,
            topic_id,
            topic,
            partition,
            low,
            high,
            None if committed == OFFSET_INVALID else committed,
        )

    def subscribe(self, sources, on_assign, after_assign, on_revoke):
        """所有権変更時に照合を通った位置だけを明示的に割り当てる。"""

        def assigned(consumer, partitions):
            assignment = {}
            for part in partitions:
                observed = self.describe(part.topic, part.partition)
                next_offset = on_assign(observed)
                part.offset = next_offset
                assignment[(part.topic, part.partition)] = observed
            consumer.assign(partitions)
            self._assigned = assignment
            after_assign()

        def revoked(_consumer, _partitions):
            self._assigned = {}
            on_revoke()

        self._consumer.subscribe(
            sorted(source.topic for source in sources),
            on_assign=assigned,
            on_revoke=revoked,
            on_lost=revoked,
        )

    def poll(self, timeout):
        """取得した原本は、割り当て時の ID と別途照合してから返す。"""
        try:
            message = self._consumer.poll(timeout)
        except BoundaryError:
            raise
        except Exception:
            raise BoundaryError("KAFKA_POLL_FAILED") from None
        if message is None:
            return None
        if message.error() is not None:
            raise BoundaryError("KAFKA_DELIVERY_ERROR")
        key = (message.topic(), message.partition())
        observed = self._assigned.get(key)
        if observed is None:
            raise BoundaryError("KAFKA_ASSIGNMENT_LOST")
        position = Position(
            observed.cluster_id,
            observed.topic_id,
            observed.topic,
            observed.partition,
            message.offset(),
        )
        capture = tuple(
            value
            for name, value in (message.headers() or [])
            if name == CAPTURE_HEADER
        )
        return Delivery(
            position,
            message.key(),
            message.value(),
            time.time_ns() // 1000000,
            capture,
        )

    def assert_same_partition(self, expected):
        """Topic 名だけが同じ別実体を再利用しない。"""
        now = self.describe(expected.topic, expected.partition)
        if (
            now.cluster_id != expected.cluster_id
            or now.topic_id != expected.topic_id
        ):
            raise BoundaryError("KAFKA_TOPIC_ID_CHANGED")
        return now

    def commit(self, expected, offset, *, prior):
        """現在所有するグループに次の位置を同期で確定する。"""
        from confluent_kafka import TopicPartition

        if (expected.topic, expected.partition) not in self._assigned:
            raise BoundaryError("KAFKA_ASSIGNMENT_LOST")
        observed = self.assert_same_partition(expected)
        if (
            not observed.low <= offset <= observed.high
            or observed.committed != prior
            or (prior is not None and offset < prior)
        ):
            raise BoundaryError("KAFKA_COMMIT_POSITION_UNSAFE")
        part = TopicPartition(expected.topic, expected.partition, offset)
        try:
            reply = self._consumer.commit(offsets=[part], asynchronous=False)
            if (
                not isinstance(reply, list)
                or len(reply) != 1
                or reply[0].error is not None
                or (reply[0].topic, reply[0].partition, reply[0].offset)
                != (expected.topic, expected.partition, offset)
            ):
                raise BoundaryError("KAFKA_COMMIT_NOT_CONFIRMED")
        except Exception:
            # 応答が失われても推測で再度進めない。再起動時に照合する。
            raise BoundaryError("KAFKA_COMMIT_NOT_CONFIRMED") from None

    def close(self):
        """自動コミットなしでグループ参加を終了する。"""
        try:
            self._consumer.close()
        except Exception:
            raise BoundaryError("KAFKA_CLOSE_FAILED") from None
