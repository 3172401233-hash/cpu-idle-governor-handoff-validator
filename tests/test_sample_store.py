import unittest

from handoff.fence import (
    FenceToken,
    GenerationRegistry,
    StaleGenerationError,
    StaleWriteError,
)
from handoff.sample_store import FreqSample, SampleStore


class SampleStoreTest(unittest.TestCase):
    def setUp(self):
        self.registry = GenerationRegistry([0])
        self.registry.activate_config(1, 0)
        self.store = SampleStore(self.registry, samples_per_cpu=4)
        self.token = self.registry.token_for("active", 1)

    def test_samples_from_old_generation_are_invisible(self):
        self.store.record_sample(0, FreqSample(0, 1, 1000, 50))
        self.registry.offline_cpu(0, 10)
        self.registry.online_cpu(0, 20)
        with self.assertRaises(StaleGenerationError):
            self.store.record_sample(0, FreqSample(21, 1, 1000, 50))
        self.store.record_sample(0, FreqSample(21, 2, 1000, 50))
        generations = {s.generation for s in self.store.current_samples(0)}
        self.assertEqual(generations, {2})

    def test_complete_state_requires_current_commit_and_sample(self):
        self.assertFalse(self.store.has_complete_state(0))
        self.store.record_sample(0, FreqSample(0, 1, 1000, 50))
        self.assertFalse(self.store.has_complete_state(0))
        self.store.commit_freq(self.token, 0, 1, 1600, 1)
        self.assertTrue(self.store.has_complete_state(0))

    def test_reonline_invalidates_committed_state(self):
        self.store.record_sample(0, FreqSample(0, 1, 1000, 50))
        self.store.commit_freq(self.token, 0, 1, 1600, 1)
        self.registry.offline_cpu(0, 10)
        self.registry.online_cpu(0, 20)
        self.store.invalidate_on_reonline(0)
        self.assertFalse(self.store.has_complete_state(0))
        self.assertIsNone(self.store.committed_freq(0))

    def test_stale_epoch_cannot_commit(self):
        stale_token = FenceToken("stale", epoch=1, config_seq=1)
        self.registry.activate_config(2, 30)
        with self.assertRaises(StaleWriteError):
            self.store.commit_freq(stale_token, 0, 1, 1600, 41)


if __name__ == "__main__":
    unittest.main()
