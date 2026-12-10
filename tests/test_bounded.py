import unittest

from handoff.bounded import BoundedList, BoundedMap, BoundedRing, CapacityExceeded


class BoundedContainersTest(unittest.TestCase):
    def test_bounded_list_has_hard_cap(self):
        queue = BoundedList(2)
        queue.append(object())
        queue.append(object())
        with self.assertRaises(CapacityExceeded):
            queue.append(object())
        self.assertEqual(len(queue), 2)

    def test_bounded_list_fifo_and_identity_membership(self):
        queue = BoundedList(3)
        first, second = object(), object()
        queue.append(first)
        queue.append(second)
        self.assertIn(first, queue)
        self.assertIs(queue.popleft(), first)
        queue.remove(second)
        self.assertEqual(len(queue), 0)

    def test_bounded_map_rejects_new_keys_at_capacity(self):
        mapping = BoundedMap(1)
        mapping[1] = "a"
        with self.assertRaises(CapacityExceeded):
            mapping[2] = "b"
        mapping[1] = "c"
        self.assertEqual(mapping[1], "c")

    def test_bounded_ring_overwrites_oldest(self):
        ring = BoundedRing(2)
        ring.append(1)
        ring.append(2)
        ring.append(3)
        self.assertEqual(ring.snapshot(), [2, 3])
        self.assertEqual(ring.latest(), 3)


if __name__ == "__main__":
    unittest.main()
