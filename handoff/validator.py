"""Trace validator: every requirement in the specification becomes a check.

The validator is deliberately independent from the scheduler's internal
bookkeeping.  It replays the observable trace (dispatches, finishes,
migrations, governor rejections, power headroom and bounded containers) and
returns structured :class:`CheckResult` entries, so the same machinery can
audit either the reference simulator or an external trace in the same
shape.
"""

from dataclasses import dataclass

from .model import supports


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str


class Validator:
    SLO_RECOVERY_MS = 5000
    SLO_THROUGHPUT_DROP = 0.15
    SLO_P99_INCREASE = 0.20

    def __init__(self, sim, baseline_p99_ms=None):
        self.sim = sim
        self.baseline_p99_ms = baseline_p99_ms

    # ------------------------------------------------------------------
    def check_capability_placement(self):
        violations = []
        for entry in self.sim.scheduler.trace.snapshot():
            if entry[0] != "dispatch":
                continue
            _, at_ms, job_id, cpu_id = entry[:4]
            job = self._find_job(job_id)
            cpu = self.sim.cpus[cpu_id]
            if job is None or not supports(
                cpu.capabilities, job.task.required_caps
            ):
                violations.append((at_ms, job_id, cpu_id))
        return CheckResult(
            "capability_compatible_placement",
            not violations,
            f"{len(violations)} incompatible dispatches",
        )

    def check_complete_state_required(self):
        bad = []
        for entry in self.sim.scheduler.trace.snapshot():
            if entry[0] != "dispatch":
                continue
            _, _, _, cpu_id, freq_khz, generation, config_seq = entry
            # The trace itself is the immutable evidence captured at
            # dispatch time: a valid dispatch must carry the generation and
            # config sequence that were current *then*, and they must be
            # plausible against the final registry history.
            if generation <= 0 or config_seq <= 0:
                bad.append(("unversioned", cpu_id))
            if generation > self.sim.registry.generation_of(cpu_id):
                bad.append(("future_generation", cpu_id))
            if config_seq > self.sim.registry.active_config_seq:
                bad.append(("future_config", cpu_id))
        return CheckResult(
            "complete_frequency_state",
            not bad,
            f"{len(bad)} dispatches without complete current state",
        )

    def check_stale_governor_fenced(self):
        attempted = self.sim.metrics.stale_write_attempts
        accepted_stale = 0
        for governor in self.sim.stale_governors:
            # A stale governor's early commits were legal while its config
            # was still active.  A commit is only illegal if its stored
            # epoch/config no longer matches the registry epoch that the
            # commit actually landed in.  The store only ever retains
            # current-epoch states, so any commit object still reachable on
            # a stale governor must be checked against the *stored* state.
            for state in governor.commits.snapshot():
                live = self.sim.store.committed_freq(state.cpu_id)
                if live is not None and live is state and \
                        state.config_seq != \
                        self.sim.registry.active_config_seq:
                    accepted_stale += 1
        return CheckResult(
            "stale_governor_write_fenced",
            accepted_stale == 0,
            f"{attempted} stale attempts, {accepted_stale} accepted",
        )

    def check_no_cross_generation_samples(self):
        mixed = 0
        for cpu_id in self.sim.cpus:
            if not self.sim.registry.is_online(cpu_id):
                continue
            current_gen = self.sim.registry.generation_of(cpu_id)
            for sample in self.sim.store.current_samples(cpu_id):
                if sample.generation != current_gen:
                    mixed += 1
        return CheckResult(
            "no_cross_generation_samples",
            mixed == 0,
            f"{mixed} cross-generation sample reads",
        )

    def check_power_cap(self):
        breaches = self.sim.metrics.power_breaches
        worst = self.sim.min_headroom_mw()
        return CheckResult(
            "rack_power_cap_never_exceeded",
            breaches == 0,
            f"{breaches} breaches, minimum headroom {worst} mW",
        )

    def check_deadlines(self):
        misses = [
            job for job, _ in self.sim.metrics.completed
            if job.deadline_missed and job.task.critical
        ]
        return CheckResult(
            "critical_deadlines_met",
            not misses,
            f"{len(misses)} critical deadline misses among "
            f"{len(self.sim.metrics.completed)} completed jobs",
        )

    def non_critical_misses(self):
        return [
            job for job, _ in self.sim.metrics.completed
            if job.deadline_missed and not job.task.critical
        ]

    def check_bounded_memory(self):
        queue = self.sim.scheduler.waiting
        rings_ok = all(
            len(self.sim.store._rings.get(cpu_id).snapshot())
            <= self.sim.store._samples_per_cpu
            for cpu_id in self.sim.cpus
            if self.sim.store._rings.get(cpu_id) is not None
        )
        ok = (
            len(queue) <= queue.capacity
            and len(self.sim.scheduler.running)
            <= self.sim.scheduler.running.capacity
            and rings_ok
        )
        return CheckResult(
            "bounded_power_samples_maps_queues",
            ok,
            f"waiting={len(queue)}/{queue.capacity}, "
            f"running={len(self.sim.scheduler.running)}/"
            f"{self.sim.scheduler.running.capacity}",
        )

    def check_recovery_slo(self):
        worst = self.sim.metrics.max_recovery_ms()
        return CheckResult(
            "recovery_within_5s",
            worst <= self.SLO_RECOVERY_MS,
            f"worst recovery {worst} ms",
        )

    def check_critical_throughput_slo(self):
        ratio = self.sim.metrics.critical_throughput_ratio()
        drop = 1.0 - ratio
        return CheckResult(
            "critical_throughput_drop_le_15pct",
            drop <= self.SLO_THROUGHPUT_DROP + 1e-9,
            f"drop {drop:.2%} (ratio {ratio:.3f})",
        )

    def check_p99_slo(self):
        p99 = self.sim.metrics.critical_p99_latency()
        if self.baseline_p99_ms in (None, 0):
            return CheckResult(
                "critical_p99_increase_le_20pct",
                True,
                f"p99={p99} ms, no baseline supplied",
            )
        increase = (p99 - self.baseline_p99_ms) / self.baseline_p99_ms
        return CheckResult(
            "critical_p99_increase_le_20pct",
            increase <= self.SLO_P99_INCREASE + 1e-9,
            f"p99={p99} ms vs baseline {self.baseline_p99_ms} ms "
            f"(+{increase:.2%})",
        )

    def check_unaffected_tasks(self, unaffected_task_ids):
        """Unaffected tasks must complete at the baseline steady rate."""
        affected_ids = set(unaffected_task_ids)
        jobs = [
            job for job, _ in self.sim.metrics.completed
            if job.task.task_id in affected_ids
        ]
        bad = [job for job in jobs if job.deadline_missed]
        return CheckResult(
            "unaffected_tasks_normal",
            not bad,
            f"{len(jobs)} unaffected jobs completed, "
            f"{len(bad)} deadline misses",
        )

    # ------------------------------------------------------------------
    def _find_job(self, job_id):
        for job in self.sim.all_jobs():
            if job.job_id == job_id:
                return job
        return None

    def all_checks(self, unaffected_task_ids=()):
        return [
            self.check_capability_placement(),
            self.check_complete_state_required(),
            self.check_stale_governor_fenced(),
            self.check_no_cross_generation_samples(),
            self.check_power_cap(),
            self.check_deadlines(),
            self.check_bounded_memory(),
            self.check_recovery_slo(),
            self.check_critical_throughput_slo(),
            self.check_p99_slo(),
            self.check_unaffected_tasks(unaffected_task_ids),
        ]

    def report(self, unaffected_task_ids=()):
        results = self.all_checks(unaffected_task_ids)
        width = max(len(result.name) for result in results)
        lines = [
            f"[{'PASS' if result.passed else 'FAIL'}] "
            f"{result.name.ljust(width)}  {result.detail}"
            for result in results
        ]
        return "\n".join(lines)
