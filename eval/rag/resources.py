"""Sample local RAG resource use and summarize serial query runs."""

import math
import threading
from contextlib import contextmanager, suppress
from time import perf_counter

import psutil


@contextmanager
def _gpu_reader():
    """Optionally sample NVIDIA compute allocations, not device-wide usage."""
    try:
        import pynvml as nv
    except ImportError:
        yield None
        return
    try:
        nv.nvmlInit()
    except nv.NVMLError:
        yield None
        return

    def read(pids):
        try:
            count = nv.nvmlDeviceGetCount()
            if not count:
                return None
            total = 0
            for i in range(count):
                device = nv.nvmlDeviceGetHandleByIndex(i)
                for proc in nv.nvmlDeviceGetComputeRunningProcesses(device):
                    if proc.pid in pids:
                        if proc.usedGpuMemory in (None, 2**64 - 1):
                            return None
                        total += proc.usedGpuMemory
            return total
        except nv.NVMLError:
            return None

    try:
        yield read
    finally:
        with suppress(nv.NVMLError):
            nv.nvmlShutdown()


@contextmanager
def measure(sample_interval_s: float = 0.05):
    """Yield a dict filled on exit, including when the measured block raises.

    RSS sums resident pages across the process tree (shared pages may count
    more than once). Short-lived peaks between samples may be missed.
    """
    if not math.isfinite(sample_interval_s) or sample_interval_s <= 0:
        raise ValueError("sample_interval_s must be finite and positive")
    root = psutil.Process()
    result = {}
    stop = threading.Event()
    peak_rss = peak_gpu = None

    def sample():
        nonlocal peak_rss, peak_gpu
        processes = [root]
        with suppress(psutil.Error):
            processes.extend(root.children(recursive=True))
        rss = []
        for proc in processes:
            with suppress(psutil.Error):
                rss.append(proc.memory_info().rss)
        if rss:
            peak_rss = max(peak_rss or 0, sum(rss))
        if gpu_reader is not None:
            gpu = gpu_reader({p.pid for p in processes})
            if gpu is not None:
                peak_gpu = max(peak_gpu or 0, gpu)

    def monitor():
        while not stop.wait(sample_interval_s):
            sample()

    with _gpu_reader() as gpu_reader:
        sample()
        thread = threading.Thread(target=monitor, daemon=True)
        thread.start()
        start = perf_counter()
        try:
            yield result
        finally:
            elapsed = perf_counter() - start
            stop.set()
            thread.join()
            sample()
            result.update(seconds=elapsed, peak_rss_bytes=peak_rss,
                          gpu_bytes=peak_gpu, sample_interval_s=sample_interval_s)


def _percentile(values, fraction):
    if not values:
        return None
    position = (len(values) - 1) * fraction
    low = int(position)
    return values[low] + (values[math.ceil(position)] - values[low]) * (position - low)


def summarize(rows: list[dict]) -> dict:
    """Report successful query timings and tokens, but peaks across all attempts.

    End-to-end time sums both stages. Throughput assumes serial execution.
    Incomplete totals and rates are unknown, not zero or partial sums.
    """
    stages = ('retrieval', 'generation')
    successful = [row for row in rows if row.get('error') is None]
    times = {stage: [] for stage in (*stages, 'end_to_end')}
    for row in successful:
        durations = [row[stage].get('seconds') for stage in stages]
        for stage, duration in zip(stages, durations):
            if duration is not None:
                times[stage].append(duration)
        if None not in durations:
            times['end_to_end'].append(sum(durations))

    result = {}
    for stage, values in times.items():
        values.sort()
        for p in (50, 95):
            result[f'{stage}_p{p}_s'] = _percentile(values, p / 100)
    elapsed = sum(times['end_to_end'])
    n = len(successful)
    result['queries_per_second'] = (
        n / elapsed if elapsed and len(times['end_to_end']) == n else None
    )
    for field in ('peak_rss_bytes', 'gpu_bytes'):
        samples = (row[stage].get(field) for row in rows for stage in stages)
        result[field] = max((v for v in samples if v is not None), default=None)
    tokens = [row.get('tokens') for row in successful]
    total = sum(tokens) if tokens and None not in tokens else None
    result['total_tokens'] = total
    result['tokens_per_query'] = total / n if total is not None else None
    return result