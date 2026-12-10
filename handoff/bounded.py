"""Hard-capped containers so every bounded resource has a real upper limit.

Plain Python lists/dicts grow without limit, which would make the memory
guarantees in the specification unprovable. ``BoundedList`` and
``BoundedMap`` raise :class:`CapacityExceeded` once their fixed capacity is
reached; callers (the scheduler) treat that as backpressure / admission
rejection rather than silently allocating more memory.
"""

from collections import deque


class CapacityExceeded(Exception):
    """Raised when a bounded container is pushed past its fixed capacity."""


class BoundedList:
    """Fixed-capacity FIFO list with O(1) append/popleft.

    Membership is linear in the fixed capacity; entries need not be
    hashable, so mutable jobs can be queued directly.
    """

    __slots__ = ("_cap", "_items")

    def __init__(self, capacity):
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._cap = capacity
        self._items = deque()

    @property
    def capacity(self):
        return self._cap

    def __len__(self):
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    def __contains__(self, item):
        return any(existing is item for existing in self._items)

    def __getitem__(self, index):
        return self._items[index]

    def append(self, item):
        if len(self._items) >= self._cap:
            raise CapacityExceeded("BoundedList full")
        self._items.append(item)

    def remove(self, item):
        for index, existing in enumerate(self._items):
            if existing is item:
                del self._items[index]
                return
        raise KeyError(item)

    def popleft(self):
        return self._items.popleft()

    def snapshot(self):
        return list(self._items)


class BoundedMap:
    """Fixed-capacity key/value map used for CPU maps and waiting queues."""

    __slots__ = ("_cap", "_data")

    def __init__(self, capacity):
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._cap = capacity
        self._data = {}

    @property
    def capacity(self):
        return self._cap

    def __len__(self):
        return len(self._data)

    def __contains__(self, key):
        return key in self._data

    def __getitem__(self, key):
        return self._data[key]

    def get(self, key, default=None):
        return self._data.get(key, default)

    def __setitem__(self, key, value):
        if key not in self._data and len(self._data) >= self._cap:
            raise CapacityExceeded("BoundedMap full")
        self._data[key] = value

    def __delitem__(self, key):
        del self._data[key]

    def keys(self):
        return self._data.keys()

    def values(self):
        return self._data.values()

    def items(self):
        return self._data.items()

    def snapshot(self):
        return dict(self._data)


class BoundedRing:
    """Fixed-capacity ring buffer that overwrites the oldest sample.

    Used for frequency samples: the number of retained samples per CPU is
    bounded, and stale samples are dropped by generation at read time.
    """

    __slots__ = ("_cap", "_items")

    def __init__(self, capacity):
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._cap = capacity
        self._items = deque(maxlen=capacity)

    @property
    def capacity(self):
        return self._cap

    def __len__(self):
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    def append(self, item):
        self._items.append(item)

    def latest(self):
        return self._items[-1] if self._items else None

    def snapshot(self):
        return list(self._items)
