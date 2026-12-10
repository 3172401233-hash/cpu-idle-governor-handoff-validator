"""Discrete-event simulator driving every interleaving in the failure mode.

One virtual millisecond per tick.  Each tick processes, in a deterministic
order: fault recovery, hotplug events, governor sampling/committing,
job release, EDF scheduling, one millisecond of execution progress, and
finally power/state invariant checks.  Scenarios script the exact moments
of task migration, hotplug, thermal throttle and governor hot-update, so
the tests can reproduce the hazardous interleavings deterministically.
"""

from dataclasses import dataclass, field

from .fence import GenerationRegistry
from .governor import Governor
from .metrics import Metrics
from .model import FaultEvent, Job
from .power import PowerCapExceeded, RackPowerModel
from .sample_store import SampleStore
from .scheduler import Scheduler


@dataclass
class Scenario:
    duration_ms: int
    releases: dict = field(default_factory=dict)          # t -> [TaskSpec]
    hotplug: dict = field(default_factory=dict)           # t -> [(id, "off"/"on")]
    throttles: dict = field(default_factory=dict)         # t -> {id: khz}
    config_activations: dict = field(default_factory=dict)  # t -> GovernorConfig
    faults: dict = field(default_factory=dict)            # t -> ("governor"/"scheduler")
    recovery_delay_ms: int = 4000
    governor_tick_ms: int = 10


class Simulator:
    def __init__(self, cpus, tasks, scenario, power_cap_mw, static_mw,
                 initial_config, samples_per_cpu=16, max_waiting=1024):
        self.cpus = cpus
        self.tasks = {task.task_id: task for task in tasks}
        self.scenario = scenario
        self.registry = GenerationRegistry(cpus.keys())
        self.registry.activate_config(initial_config.config_seq, 0)
        self.store = SampleStore(
            self.registry, samples_per_cpu=samples_per_cpu
        )
        self.power = RackPowerModel(
            power_cap_mw, static_mw, cpus, self.store
        )
        self.active_config = initial_config
        self.governor_counters = {"stale_write": 0, "stale_generation": 0}
        self.active_governor = Governor(
            "active", initial_config, self.store, self.registry, cpus,
            counters=self.governor_counters,
        )
        self.standby_governor = Governor(
            "standby", initial_config, self.store, self.registry, cpus,
            counters=self.governor_counters,
        )
        self.stale_governors = []
        self.metrics = Metrics()
        self._next_job_id = 0
        self._open_fault = None
        self.scheduler = Scheduler(
            self.registry, self.store, self.power, cpus, self.tasks,
            token_supplier=self._active_token,
            max_waiting=max_waiting,
        )
        self.headroom_log = []
        self.power_breach_events = []

    # ------------------------------------------------------------------
    def _active_token(self):
        return self.registry.token_for(
            "scheduler", self.active_config.config_seq
        )

    def _release_jobs(self, now_ms):
        for task in self.scenario.releases.get(now_ms, ()):
            job = Job(
                job_id=self._next_job_id,
                task=task,
                release_ms=now_ms,
                deadline_ms=now_ms + task.relative_deadline_ms,
                remaining_kc=task.work_cycles,
            )
            self._next_job_id += 1
            self.metrics.record_release(job)
            self.scheduler.admit(job, now_ms)

    def _apply_hotplug(self, now_ms):
        for cpu_id, action in self.scenario.hotplug.get(now_ms, ()):
            if action == "off":
                self.registry.offline_cpu(cpu_id, now_ms)
                self.scheduler.offline_cpu(cpu_id, now_ms)
                self.store.invalidate_on_reonline(cpu_id)
            else:
                self.registry.online_cpu(cpu_id, now_ms)
                self.store.invalidate_on_reonline(cpu_id)

    def _apply_throttles(self, now_ms):
        for cpu_id, ceiling_khz in \
                self.scenario.throttles.get(now_ms, {}).items():
            cpu = self.cpus[cpu_id]
            cpu.thermal_limit_khz = min(
                ceiling_khz, cpu.opp_table[-1].freq_khz
            )
            state = self.store.committed_freq(cpu_id)
            if state is not None and state.freq_khz > ceiling_khz:
                self._throttle_within_power(cpu_id, ceiling_khz, now_ms)

    def _throttle_within_power(self, cpu_id, ceiling_khz, now_ms):
        """Lower frequency to the highest OPP that still fits the cap."""
        cpu = self.cpus[cpu_id]
        token = self._active_token()
        generation = self.registry.generation_of(cpu_id)
        overrides = {
            cid: state.freq_khz
            for cid in self.registry.online_cpus()
            if (state := self.store.committed_freq(cid)) is not None
        }
        chosen = None
        for point in reversed(cpu.points_at_or_below(ceiling_khz)):
            trial = dict(overrides)
            trial[cpu_id] = point.freq_khz
            try:
                self.power.check_plan(self.registry, trial)
                chosen = point
                break
            except PowerCapExceeded:
                continue
        if chosen is None:
            chosen = cpu.min_power_point()
        self.store.commit_freq(
            token, cpu_id, generation, chosen.freq_khz, now_ms
        )

    def _activate_config(self, now_ms):
        config = self.scenario.config_activations.get(now_ms)
        if config is None:
            return
        old = self.active_governor
        old.cache_config(self.active_config)
        self.stale_governors.append(old)
        self.registry.activate_config(config.config_seq, now_ms)
        self.active_config = config
        self.active_governor = Governor(
            "active", config, self.store, self.registry, self.cpus,
            counters=self.governor_counters,
        )
        self.standby_governor = Governor(
            "standby", config, self.store, self.registry, self.cpus,
            counters=self.governor_counters,
        )

    def _apply_faults(self, now_ms):
        fault = self.scenario.faults.get(now_ms)
        if fault is None:
            return
        kind = fault[0]
        event = FaultEvent(kind=kind, start_ms=now_ms)
        self._open_fault = event
        self.metrics.record_fault(event)
        if kind == "governor":
            self.active_governor.crash()
        else:
            self.scheduler.crash()

    def _recover_if_due(self, now_ms):
        if self._open_fault is None:
            return
        event = self._open_fault
        if now_ms - event.start_ms < self.scenario.recovery_delay_ms:
            return
        if event.kind == "governor":
            self.active_governor.recover(self.active_config)
        else:
            self.scheduler.recover()
        event.recovered_ms = now_ms
        self._open_fault = None

    # ------------------------------------------------------------------
    def _governor_tick(self, now_ms):
        if now_ms % self.scenario.governor_tick_ms != 0:
            return
        util_by_cpu = self._observed_utilization()
        if self.active_governor.alive:
            self.active_governor.tick(now_ms, util_by_cpu)
        else:
            self.standby_governor.tick(now_ms, util_by_cpu)
        for governor in self.stale_governors:
            governor.tick(now_ms, util_by_cpu)

    def _observed_utilization(self):
        util = {}
        for cpu_id in self.registry.online_cpus():
            util[cpu_id] = 95 if cpu_id in self.scheduler.running else 15
        return util

    def _check_power(self, now_ms):
        headroom = self.power.headroom_mw(self.registry)
        self.headroom_log.append((now_ms, headroom))
        if headroom < 0:
            self.power_breach_events.append((now_ms, headroom))
            self.metrics.power_breaches += 1

    def _collect_governor_errors(self):
        self.metrics.stale_write_attempts = \
            self.governor_counters["stale_write"]
        self.metrics.stale_generation_attempts = \
            self.governor_counters["stale_generation"]

    def run(self):
        for now_ms in range(self.scenario.duration_ms):
            self._recover_if_due(now_ms)
            self._apply_faults(now_ms)
            self._apply_hotplug(now_ms)
            self._apply_throttles(now_ms)
            self._activate_config(now_ms)
            self._governor_tick(now_ms)
            self._release_jobs(now_ms)
            decisions = self.scheduler.schedule(now_ms)
            finished = self.scheduler.progress(now_ms)
            for job in finished:
                self.metrics.record_completed(job)
            while len(self.scheduler.rejections) > 0:
                rejection = self.scheduler.rejections.popleft()
                self.metrics.record_rejection(rejection)
            self._check_power(now_ms)
        self._collect_governor_errors()
        return self

    # ------------------------------------------------------------------
    def all_jobs(self):
        jobs = []
        for cpu_id, job in self.scheduler.running.items():
            jobs.append(job)
        jobs.extend(self.scheduler.waiting.snapshot())
        jobs.extend(job for job, _ in self.metrics.completed)
        return jobs

    def min_headroom_mw(self):
        return min((headroom for _, headroom in self.headroom_log),
                   default=0)
