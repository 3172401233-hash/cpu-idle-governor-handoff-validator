"""SLO metrics: critical-task throughput, P99 latency, recovery time."""

def percentile(sorted_values, pct):
    """Percentile of a pre-sorted list using nearest-rank (integer pct)."""
    if not sorted_values:
        return 0
    if not 0 <= pct <= 100:
        raise ValueError("pct must be within [0, 100]")
    rank = max(1, (pct * len(sorted_values) + 99) // 100)
    return sorted_values[min(rank, len(sorted_values)) - 1]


class Metrics:
    def __init__(self):
        self.completed = []
        self.rejected = []
        self.released_critical = 0
        self.completed_critical = 0
        self.faults = []
        self.power_breaches = 0
        self.stale_write_attempts = 0
        self.stale_generation_attempts = 0
        self.capability_violations = 0

    def record_release(self, job):
        if job.task.critical:
            self.released_critical += 1

    def record_completed(self, job):
        latency = job.finish_ms - job.release_ms
        self.completed.append((job, latency))
        if job.task.critical:
            self.completed_critical += 1

    def record_rejection(self, rejection):
        self.rejected.append(rejection)

    def record_fault(self, fault):
        self.faults.append(fault)

    def critical_throughput_ratio(self):
        """Completed critical jobs / released critical jobs (0..1)."""
        if self.released_critical == 0:
            return 1.0
        return self.completed_critical / self.released_critical

    def critical_p99_latency(self):
        values = sorted(
            latency
            for job, latency in self.completed
            if job.task.critical
        )
        return percentile(values, 99)

    def overall_p99_latency(self):
        values = sorted(latency for _, latency in self.completed)
        return percentile(values, 99)

    def max_recovery_ms(self):
        durations = [
            fault.recovery_ms
            for fault in self.faults
            if fault.recovery_ms >= 0
        ]
        return max(durations) if durations else 0

    def deadline_misses(self):
        return [
            job for job, _ in self.completed
            if job.deadline_missed
        ]

