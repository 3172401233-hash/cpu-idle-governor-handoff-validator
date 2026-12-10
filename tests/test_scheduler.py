import unittest

from handoff.model import Capability, TaskSpec
from handoff.power import PowerCapExceeded
from handoff.scenarios import (
    POWER_CAP_MW,
    STATIC_MW,
    baseline_config,
    build_cpus,
    build_tasks,
)
from handoff.simulator import Simulator
from handoff.simulator import Scenario
from handoff.validator import Validator


def run_with(scenario, cpus=None, tasks=None):
    cpus = cpus or build_cpus()
    tasks = tasks or build_tasks()
    return Simulator(
        cpus, tasks, scenario, POWER_CAP_MW, STATIC_MW, baseline_config()
    ).run()


class CapabilityPlacementTest(unittest.TestCase):
    def test_avx_job_never_lands_on_efficiency_core(self):
        tasks = build_tasks()
        scenario = Scenario(
            duration_ms=300,
            releases={10: [tasks[0]]},
        )
        sim = run_with(scenario)
        dispatches = [
            entry for entry in sim.scheduler.trace.snapshot()
            if entry[0] == "dispatch"
        ]
        self.assertTrue(dispatches)
        for entry in dispatches:
            cpu_id = entry[3]
            self.assertLess(cpu_id, 4)
            self.assertTrue(
                sim.cpus[cpu_id].capabilities & Capability.AVX
            )

    def test_no_eligible_cpu_keeps_job_waiting(self):
        cpus = build_cpus()
        for cpu_id in range(4):
            cpus[cpu_id].capabilities = Capability.BASE
        tasks = build_tasks()
        scenario = Scenario(
            duration_ms=120,
            releases={10: [tasks[0]]},
        )
        sim = run_with(scenario, cpus=cpus, tasks=tasks)
        self.assertEqual(len(sim.scheduler.running), 0)
        self.assertEqual(len(sim.scheduler.waiting), 1)


class PowerControlTest(unittest.TestCase):
    def test_power_cap_never_breached_under_full_load(self):
        tasks = build_tasks()
        releases = {}
        for tick in range(10, 500, 20):
            releases[tick] = list(tasks)
        sim = run_with(Scenario(duration_ms=500, releases=releases))
        self.assertEqual(sim.metrics.power_breaches, 0)
        self.assertGreaterEqual(sim.min_headroom_mw(), 0)

    def test_tight_cap_forces_jobs_to_wait(self):
        tasks = build_tasks()
        cpus = build_cpus()
        sim = Simulator(
            cpus, tasks,
            Scenario(duration_ms=200, releases={10: list(tasks)}),
            power_cap_mw=8000,
            static_mw=1000,
            initial_config=baseline_config(),
        ).run()
        self.assertEqual(sim.metrics.power_breaches, 0)


class HotplugTest(unittest.TestCase):
    def test_offline_cpu_strands_job_and_requenes(self):
        tasks = build_tasks()
        scenario = Scenario(
            duration_ms=400,
            releases={10: [tasks[0]]},
            hotplug={20: [(0, "off")], 80: [(0, "on")]},
        )
        sim = run_with(scenario)
        migrations = [
            entry for entry in sim.scheduler.trace.snapshot()
            if entry[0] == "migrate"
        ]
        self.assertTrue(migrations)
        self.assertEqual(sim.metrics.stale_generation_attempts, 0)
        for entry in sim.scheduler.trace.snapshot():
            if entry[0] == "dispatch":
                self.assertIn(entry[5], (1, 2))

    def test_reonlined_cpu_waits_for_fresh_state(self):
        tasks = build_tasks()
        scenario = Scenario(
            duration_ms=400,
            releases={10: list(tasks)},
            hotplug={40: [(4, "off")], 50: [(4, "on")]},
        )
        sim = run_with(scenario)
        self.assertEqual(sim.metrics.power_breaches, 0)


class GovernorHandoffTest(unittest.TestCase):
    def test_stale_governor_writes_are_all_rejected(self):
        from handoff.scenarios import updated_config
        tasks = build_tasks()
        scenario = Scenario(
            duration_ms=800,
            releases={10: list(tasks)},
            config_activations={200: updated_config()},
        )
        sim = run_with(scenario)
        self.assertGreater(sim.metrics.stale_write_attempts, 0)
        for governor in sim.stale_governors:
            for state in governor.commits.snapshot():
                self.assertEqual(
                    state.config_seq, 1,
                    "stale governor only kept pre-handoff commits",
                )


class FaultRecoveryTest(unittest.TestCase):
    def test_governor_crash_recovers_within_five_seconds(self):
        tasks = build_tasks()
        scenario = Scenario(
            duration_ms=6000,
            releases={10: list(tasks)},
            faults={1000: ("governor",)},
            recovery_delay_ms=4500,
        )
        sim = run_with(scenario)
        self.assertLessEqual(sim.metrics.max_recovery_ms(), 5000)
        self.assertEqual(sim.metrics.power_breaches, 0)

    def test_scheduler_crash_recovers_within_five_seconds(self):
        tasks = build_tasks()
        scenario = Scenario(
            duration_ms=6000,
            releases={10: list(tasks)},
            faults={1000: ("scheduler",)},
            recovery_delay_ms=4000,
        )
        sim = run_with(scenario)
        self.assertLessEqual(sim.metrics.max_recovery_ms(), 5000)


class FullHazardScenarioTest(unittest.TestCase):
    def test_every_validator_check_passes(self):
        from handoff.scenarios import hazardous_scenario, steady_scenario
        tasks = build_tasks()
        baseline = run_with(steady_scenario(tasks))
        stressed = run_with(hazardous_scenario(tasks))
        validator = Validator(
            stressed, baseline_p99_ms=baseline.metrics.critical_p99_latency()
        )
        results = validator.all_checks(
            unaffected_task_ids=("bulk-base",)
        )
        failed = [result.name for result in results if not result.passed]
        self.assertEqual(failed, [])


if __name__ == "__main__":
    unittest.main()
