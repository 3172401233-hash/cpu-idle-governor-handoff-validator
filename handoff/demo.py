"""Runnable demonstration: baseline vs. hazardous interleaving."""

from .scenarios import (
    POWER_CAP_MW,
    STATIC_MW,
    baseline_config,
    build_cpus,
    build_tasks,
    hazardous_scenario,
    steady_scenario,
)
from .simulator import Simulator
from .validator import Validator


def _run(scenario, cpus, tasks):
    return Simulator(
        cpus=dict(cpus),
        tasks=tasks,
        scenario=scenario,
        power_cap_mw=POWER_CAP_MW,
        static_mw=STATIC_MW,
        initial_config=baseline_config(),
    ).run()


def main():
    cpus = build_cpus()
    tasks = build_tasks()

    baseline = _run(steady_scenario(tasks), cpus, tasks)
    baseline_p99 = baseline.metrics.critical_p99_latency()

    cpus = build_cpus()
    stressed = _run(hazardous_scenario(tasks), cpus, tasks)

    print("=== Baseline (no disruption) ===")
    print(f"critical jobs: released={baseline.metrics.released_critical} "
          f"completed={baseline.metrics.completed_critical}")
    print(f"critical p99 latency: {baseline_p99} ms")
    print()
    print("=== Hazardous interleaving ===")
    print(f"critical jobs: released={stressed.metrics.released_critical} "
          f"completed={stressed.metrics.completed_critical}")
    print(f"critical p99 latency: "
          f"{stressed.metrics.critical_p99_latency()} ms")
    print(f"stale governor write attempts (rejected): "
          f"{stressed.metrics.stale_write_attempts}")
    print(f"cross-generation attempts: "
          f"{stressed.metrics.stale_generation_attempts}")
    print(f"minimum power headroom: {stressed.min_headroom_mw()} mW")
    print(f"worst fault recovery: "
          f"{stressed.metrics.max_recovery_ms()} ms")
    print()
    print(Validator(stressed, baseline_p99_ms=baseline_p99).report(
        unaffected_task_ids=("bulk-base",)
    ))


if __name__ == "__main__":
    main()
