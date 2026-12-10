"""Core data model: CPUs, tasks, jobs and governor configurations."""

from dataclasses import dataclass, field


class Capability:
    """Instruction-set capability flags expressed as a bitmask."""

    BASE = 1 << 0
    AVX = 1 << 1
    AVX512 = 1 << 2
    SVE = 1 << 3
    AMX = 1 << 4


def supports(cpu_caps, required_caps):
    """True when ``cpu_caps`` provides every bit in ``required_caps``."""
    return (cpu_caps & required_caps) == required_caps


@dataclass(frozen=True)
class FreqPoint:
    """One selectable operating point: frequency (kHz) and power (mW)."""

    freq_khz: int
    power_mw: int


@dataclass
class CPU:
    """A hardware thread/core in a heterogeneous (P/E) topology.

    ``cpu_id`` is stable across hotplug; the *generation* of the current
    online incarnation lives in the generation registry, not here, so an
    offlined/onlined CPU cannot reuse stale frequency state by accident.
    """

    cpu_id: int
    kind: str                      # "P" (performance) or "E" (efficiency)
    capabilities: int
    opp_table: tuple               # tuple[FreqPoint], ascending frequency
    thermal_limit_khz: int = 0     # hard thermal ceiling, 0 == use max OPP

    def __post_init__(self):
        table = tuple(sorted(self.opp_table, key=lambda p: p.freq_khz))
        if not table:
            raise ValueError("OPP table must not be empty")
        self.opp_table = table
        if self.thermal_limit_khz == 0:
            self.thermal_limit_khz = table[-1].freq_khz
        else:
            self.thermal_limit_khz = min(
                self.thermal_limit_khz, table[-1].freq_khz
            )

    @property
    def max_freq_khz(self):
        return self.thermal_limit_khz

    def points_at_or_below(self, freq_khz):
        """OPP points not exceeding the thermal ceiling and ``freq_khz``."""
        ceiling = min(freq_khz, self.thermal_limit_khz)
        return [p for p in self.opp_table if p.freq_khz <= ceiling]

    def min_power_point(self):
        return self.opp_table[0]


@dataclass(frozen=True)
class GovernorConfig:
    """Governor tunables carried by a configuration epoch.

    ``config_seq`` is monotonically increasing; a governor whose cached
    sequence is lower than the active one must be fenced off.
    """

    config_seq: int
    name: str
    sample_interval_ms: int
    target_util_pct: int


@dataclass(frozen=True)
class TaskSpec:
    """Static declaration of a periodic/sporadic task."""

    task_id: str
    required_caps: int
    work_cycles: int               # nominal work per job, in kilo-cycles
    period_ms: int
    relative_deadline_ms: int
    critical: bool = False


@dataclass
class Job:
    """A single released job.

    Time fields are integer milliseconds on one simulator-wide monotonic
    clock; every sample, state write and event shares that clock so a
    timeline mismatch is detectable rather than implicit.
    """

    job_id: int
    task: TaskSpec
    release_ms: int
    deadline_ms: int
    remaining_kc: int
    cpu_id: int = -1               # -1 == waiting, >=0 == dispatched
    start_ms: int = -1
    finish_ms: int = -1
    migrated_from: int = -1

    @property
    def waiting(self):
        return self.cpu_id < 0

    @property
    def done(self):
        return self.finish_ms >= 0

    @property
    def deadline_missed(self):
        return self.done and self.finish_ms > self.deadline_ms


@dataclass
class Dispatch:
    """Result of one scheduler placement decision."""

    job_id: int
    cpu_id: int
    freq_khz: int
    decided_ms: int
    generation: int
    config_seq: int


@dataclass
class Rejection:
    """A job that could not be admitted, with the first blocking reason."""

    job_id: int
    reason: str
    at_ms: int


@dataclass
class FaultEvent:
    kind: str                      # "governor_crash" | "scheduler_crash"
    start_ms: int
    recovered_ms: int = -1

    @property
    def recovery_ms(self):
        if self.recovered_ms < 0:
            return -1
        return self.recovered_ms - self.start_ms


def next_opp_for_util(cpu, util_pct, config, committed_khz):
    """Deterministic utilization -> OPP policy shared by governor replicas.

    The governor may only *release* frequency the scheduler does not need:
    a busy CPU (utilization at/above target) keeps its committed frequency,
    an idle CPU steps down one OPP toward the minimum.  It never raises the
    frequency itself, because upward changes require the rack-wide power
    feasibility check performed by the scheduler.  Thermal ceiling wins.
    """
    points = cpu.points_at_or_below(cpu.thermal_limit_khz)
    current_index = 0
    for index, point in enumerate(points):
        if point.freq_khz <= committed_khz:
            current_index = index
    if util_pct >= config.target_util_pct:
        target_index = current_index
    else:
        target_index = max(0, current_index - 1)
    return points[target_index]
