import unittest

from handoff.model import TaskSpec
from handoff.model import Capability
from handoff.scenarios import (
    POWER_CAP_MW,
    STATIC_MW,
    baseline_config,
    build_cpus,
)
from handoff.simulator import Scenario, Simulator


class AdmissionBackpressureTest(unittest.TestCase):
    def test_waiting_queue_capacity_is_enforced(self):
        cpus = build_cpus()
        for cpu in cpus.values():
            cpu.capabilities = Capability.BASE
        unschedulable = TaskSpec(
            task_id="stranded",
            required_caps=Capability.AMX,
            work_cycles=10,
            period_ms=100,
            relative_deadline_ms=100,
        )
        releases = {tick: [unschedulable] for tick in range(10, 90, 5)}
        sim = Simulator(
            cpus, (unschedulable,),
            Scenario(duration_ms=120, releases=releases),
            POWER_CAP_MW, STATIC_MW, baseline_config(),
            max_waiting=4,
        ).run()
        self.assertLessEqual(len(sim.scheduler.waiting), 4)
        self.assertGreater(len(sim.metrics.rejected), 0)
        reasons = {rejection.reason for rejection in sim.metrics.rejected}
        self.assertIn("waiting_queue_full", reasons)

    def test_sample_ring_is_bounded_per_cpu(self):
        cpus = build_cpus()
        task = TaskSpec(
            task_id="t",
            required_caps=Capability.BASE,
            work_cycles=5,
            period_ms=100,
            relative_deadline_ms=100,
        )
        sim = Simulator(
            cpus, (task,),
            Scenario(duration_ms=300, releases={5: [task]}),
            POWER_CAP_MW, STATIC_MW, baseline_config(),
            samples_per_cpu=4,
        ).run()
        for cpu_id in cpus:
            ring = sim.store._rings.get(cpu_id)
            self.assertIsNotNone(ring)
            self.assertLessEqual(len(ring), 4)


if __name__ == "__main__":
    unittest.main()
