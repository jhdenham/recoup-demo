"""In-memory deduplication of provider event IDs (prototype).

Per process and lost on restart, which is fine: the Case API is idempotent on `event_id`
too, so this only saves it the repeat work.
"""

from collections import OrderedDict


class SeenEvents:
    """A bounded LRU set of event IDs that were handled."""

    def __init__(self, capacity: int = 10_000) -> None:
        self.capacity = capacity
        self._ids: OrderedDict[str, None] = OrderedDict()

    def seen(self, event_id: str) -> bool:
        if event_id in self._ids:
            self._ids.move_to_end(event_id)
            return True
        return False

    def remember(self, event_id: str) -> None:
        self._ids[event_id] = None
        self._ids.move_to_end(event_id)
        while len(self._ids) > self.capacity:
            self._ids.popitem(last=False)

    def clear(self) -> None:
        self._ids.clear()
