"""Capability-aware EDF scheduler with joint power/deadline control.

Placement rules, enforced in this order:

1. CPU online (generation registry).
2. CPU capability mask covers every required instruction-set bit.
3. Frequency state is *complete*: current-generation committed frequency and
   at least one current-generation sample.
4. A frequency OPP exists whose rack-wide power plan stays within the cap.
5. At that OPP the job's worst-case completion is before its deadline.

Only when all five hold does a job leave the bounded waiting queue.  If no
CPU qualifies the job stays queued; if the queue itself is full the job is
admission-rejected, giving backpressure instead of unbounded memory.
"""

from .bounded import BoundedList, BoundedMap, CapacityExceeded
from .model import Rejection, supports


class Scheduler:
    def __init__(self, registry, store, power_model, cpus, tasks,
                 token_supplier, max_waiting=1024, max_running=4096,
                 max_trace=8192):
        self._registry = registry
        self._store = store
        self._power = power_model
        self._cpus = cpus
        self._tasks = tasks
        self._token_supplier = token_supplier
        self.waiting = BoundedList(max_waiting)
        self.running = BoundedMap(max_running)
        self.rejections = BoundedList(max_trace)
        self.trace = BoundedList(max_trace)
        self.alive = True

    # ------------------------------------------------------------------
    # Admission
    # ------------------------------------------------------------------
    def admit(self, job, at_ms):
        """Add a released job to the bounded waiting queue."""
        try:
            self.waiting.append(job)
            return True
        except CapacityExceeded:
            self._reject(job.job_id, "waiting_queue_full", at_ms)
            return False

    def _reject(self, job_id, reason, at_ms):
        self._append_trimmed(
            self.rejections, Rejection(job_id, reason, at_ms)
        )

    @staticmethod
    def _append_trimmed(container, item):
        try:
            container.append(item)
        except CapacityExceeded:
            container.popleft()
            container.append(item)

    # ------------------------------------------------------------------
    # Eligibility
    # ------------------------------------------------------------------
    def eligible_cpus(self, job):
        """CPUs passing online + capability + complete-state filters."""
        result = []
        required = job.task.required_caps
        for cpu_id in self._registry.online_cpus():
            cpu = self._cpus[cpu_id]
            if not supports(cpu.capabilities, required):
                continue
            if not self._store.has_complete_state(cpu_id):
                continue
            result.append(cpu_id)
        return result

    def ineligible_reason(self, job, cpu_id):
        cpu = self._cpus[cpu_id]
        if not supports(cpu.capabilities, job.task.required_caps):
            return "instruction_set_unsupported"
        if not self._store.has_complete_state(cpu_id):
            return "incomplete_frequency_state"
        return "not_feasible"

    # ------------------------------------------------------------------
    # Hotplug migration
    # ------------------------------------------------------------------
    def offline_cpu(self, cpu_id, at_ms):
        """Re-queue any job stranded by an offline transition.

        The job keeps its original deadline and remaining work; it is marked
        as migrated so the trace can prove it never re-runs on a CPU whose
        capabilities it cannot use.
        """
        if cpu_id not in self.running:
            return None
        job = self.running[cpu_id]
        del self.running[cpu_id]
        job.migrated_from = cpu_id
        job.cpu_id = -1
        try:
            self.waiting.append(job)
        except CapacityExceeded:
            self._reject(job.job_id, "waiting_queue_full", at_ms)
        self._append_trimmed(
            self.trace,
            ("migrate", at_ms, job.job_id, cpu_id),
        )
        return job

    # ------------------------------------------------------------------
    # Execution progress
    # ------------------------------------------------------------------
    def progress(self, at_ms):
        """Advance every running job by one millisecond of CPU service."""
        finished = []
        for cpu_id, job in list(self.running.items()):
            state = self._store.committed_freq(cpu_id)
            if state is None:
                continue
            served_kc = state.freq_khz // 1000
            job.remaining_kc = max(0, job.remaining_kc - served_kc)
            if job.remaining_kc == 0:
                job.finish_ms = at_ms + 1
                job.cpu_id = cpu_id
                del self.running[cpu_id]
                finished.append(job)
                self._append_trimmed(
                    self.trace,
                    ("finish", at_ms + 1, job.job_id, cpu_id),
                )
        return finished

    # ------------------------------------------------------------------
    # EDF placement with joint power/deadline feasibility
    # ------------------------------------------------------------------
    def _edf_order(self):
        return sorted(
            self.waiting.snapshot(),
            key=lambda job: (job.deadline_ms, 0 if job.task.critical else 1,
                             job.release_ms),
        )

    @staticmethod
    def _completion_ms(now_ms, remaining_kc, freq_khz):
        """Worst-case completion in ms.

        Must match the execution model in :meth:`progress`: each ms serves
        ``freq_khz // 1000`` kilo-cycles (integer), so completion is
        ceil(remaining_kc / (freq_khz // 1000)) ms, plus dispatch tick.
        """
        per_ms = freq_khz // 1000
        if per_ms <= 0:
            raise ValueError("frequency must be positive")
        needed_ms = (remaining_kc + per_ms - 1) // per_ms + 1
        return now_ms + needed_ms

    def _candidate_plan(self, job, cpu_id, overrides, now_ms):
        """Lowest OPP meeting power cap with a safe deadline margin.

        The estimate already includes the dispatch tick via
        :meth:`_completion_ms`, so meeting the deadline exactly is safe.
        """
        cpu = self._cpus[cpu_id]
        feasible = self._power.feasible_points(cpu, self._registry, overrides)
        for point in feasible:
            completion = self._completion_ms(
                now_ms, job.remaining_kc, point.freq_khz
            )
            if completion <= job.deadline_ms:
                return point
        return None

    def schedule(self, now_ms):
        """Try to place every waiting job, EDF first."""
        if not self.alive:
            return []
        token = self._token_supplier()
        decisions = []
        overrides = {
            cpu_id: state.freq_khz
            for cpu_id, state in (
                (cid, self._store.committed_freq(cid))
                for cid in self._registry.online_cpus()
            )
            if state is not None
        }
        for job in self._edf_order():
            placed = False
            blocking = "no_eligible_cpu"
            for cpu_id in self.eligible_cpus(job):
                if cpu_id in self.running:
                    continue
                point = self._candidate_plan(
                    job, cpu_id, overrides, now_ms
                )
                if point is None:
                    blocking = self.ineligible_reason(job, cpu_id)
                    if blocking == "not_feasible":
                        blocking = "power_or_deadline_infeasible"
                    continue
                generation = self._registry.generation_of(cpu_id)
                self._store.commit_freq(
                    token, cpu_id, generation, point.freq_khz, now_ms
                )
                overrides[cpu_id] = point.freq_khz
                job.cpu_id = cpu_id
                if job.start_ms < 0:
                    job.start_ms = now_ms
                self.running[cpu_id] = job
                self.waiting.remove(job)
                decisions.append((job, cpu_id, point.freq_khz))
                self._append_trimmed(
                    self.trace,
                    ("dispatch", now_ms, job.job_id, cpu_id,
                     point.freq_khz, generation, token.config_seq),
                )
                placed = True
                break
            if not placed:
                if now_ms >= job.deadline_ms:
                    self._reject(job.job_id, blocking, now_ms)
        return decisions

    def crash(self):
        self.alive = False

    def recover(self):
        self.alive = True
