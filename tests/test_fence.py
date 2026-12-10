import unittest

from handoff.fence import (
    CpuOfflineError,
    GenerationRegistry,
    StaleGenerationError,
    StaleWriteError,
)


class GenerationRegistryTest(unittest.TestCase):
    def setUp(self):
        self.registry = GenerationRegistry([0, 1])
        self.registry.activate_config(1, 0)

    def test_hotplug_advances_generation(self):
        self.assertEqual(self.registry.generation_of(0), 1)
        self.registry.offline_cpu(0, 10)
        self.assertFalse(self.registry.is_online(0))
        new_generation = self.registry.online_cpu(0, 20)
        self.assertEqual(new_generation, 2)
        self.assertEqual(self.registry.generation_of(0), 2)

    def test_stale_config_token_rejected(self):
        self.registry.activate_config(2, 100)
        with self.assertRaises(StaleWriteError):
            self.registry.token_for("old-governor", 1)

    def test_write_gate_rejects_old_epoch_offline_and_dead_generation(self):
        token = self.registry.token_for("active", 1)
        self.registry.offline_cpu(1, 50)
        with self.assertRaises(CpuOfflineError):
            self.registry.check_write(token, 1, 1)
        self.registry.online_cpu(1, 80)
        with self.assertRaises(StaleGenerationError):
            self.registry.check_write(token, 1, 1)
        fresh = self.registry.token_for("active", 1)
        self.registry.check_write(fresh, 1, 2)

    def test_epoch_advances_on_each_activation(self):
        epoch_before = self.registry.active_epoch
        self.registry.activate_config(2, 10)
        self.assertEqual(self.registry.active_epoch, epoch_before + 1)
        with self.assertRaises(ValueError):
            self.registry.activate_config(2, 20)


if __name__ == "__main__":
    unittest.main()
