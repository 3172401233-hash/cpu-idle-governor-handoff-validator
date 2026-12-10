"""Deterministic reference topology and interleaving scenarios.

Topology (8 CPUs):

* 0..3 performance cores: BASE + AVX + AVX512, high-frequency OPPs.
* 4..7 efficiency cores: BASE only, lower-frequency OPPs.
"""

from .model import Capability, FreqPoint, CPU, GovernorConfig, TaskSpec
from .simulator import Scenario


def build_cpus():
    p_opps = (
        FreqPoint(1000, 1200),
        FreqPoint(1600, 2200),
        FreqPoint(2400, 3800),
        FreqPoint(3200, 6000),
    )
    e_opps = (
        FreqPoint(1000, 500),
        FreqPoint(1400, 900),
        FreqPoint(1800, 1600),
    )
    p_caps = (
        Capability.BASE | Capability.AVX | Capability.AVX512
    )
    e_caps = Capability.BASE
    cpus = {}
    for cpu_id in range(4):
        cpus[cpu_id] = CPU(cpu_id, "P", p_caps, p_opps)
    for cpu_id in range(4, 8):
        cpus[cpu_id] = CPU(cpu_id, "E", e_caps, e_opps)
    return cpus


def build_tasks():
    return (
        TaskSpec(
            task_id="crit-avx",
            required_caps=Capability.BASE | Capability.AVX,
            work_cycles=48,
            period_ms=50,
            relative_deadline_ms=45,
            critical=True,
        ),
        TaskSpec(
            task_id="crit-base",
            required_caps=Capability.BASE,
            work_cycles=30,
            period_ms=50,
            relative_deadline_ms=45,
            critical=True,
        ),
        TaskSpec(
            task_id="bulk-base",
            required_caps=Capability.BASE,
            work_cycles=90,
            period_ms=100,
            relative_deadline_ms=95,
            critical=False,
        ),
    )


def periodic_releases(tasks, duration_ms, phase_ms=10):
    releases = {}
    for task in tasks:
        tick = phase_ms
        while tick < duration_ms:
            releases.setdefault(tick, []).append(task)
            tick += task.period_ms
    return releases


def baseline_config():
    return GovernorConfig(
        config_seq=1,
        name="menu",
        sample_interval_ms=10,
        target_util_pct=80,
    )


def updated_config():
    return GovernorConfig(
        config_seq=2,
        name="teo",
        sample_interval_ms=10,
        target_util_pct=70,
    )


def hazardous_scenario(tasks, duration_ms=6000):
    """All four hazardous events interleaved inside one run."""
    releases = periodic_releases(tasks, duration_ms)
    return Scenario(
        duration_ms=duration_ms,
        releases=releases,
        hotplug={
            300: [(5, "off")],
            450: [(5, "on")],
            900: [(2, "off")],
            1050: [(2, "on")],
        },
        throttles={
            600: {0: 1600, 1: 1600},
            750: {0: 3200, 1: 3200},
        },
        config_activations={
            500: updated_config(),
        },
        faults={
            1200: ("governor",),
        },
        recovery_delay_ms=2500,
    )


def steady_scenario(tasks, duration_ms=6000):
    """No disruptions: provides the baseline for SLO comparisons."""
    return Scenario(
        duration_ms=duration_ms,
        releases=periodic_releases(tasks, duration_ms),
        recovery_delay_ms=3000,
    )


POWER_CAP_MW = 25000
STATIC_MW = 4000
