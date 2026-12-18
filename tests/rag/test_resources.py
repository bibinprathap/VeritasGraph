import json
import sys
import threading
from types import SimpleNamespace

import pytest

from eval.rag import resources


def test_measure_without_gpu(monkeypatch):
    monkeypatch.setitem(sys.modules, 'pynvml', None)
    with resources.measure() as stats:
        assert stats == {}
    assert stats['seconds'] >= 0
    assert stats['sample_interval_s'] > 0
    assert stats['peak_rss_bytes'] > 0
    assert stats['gpu_bytes'] is None
    json.dumps(stats, allow_nan=False)


def test_background_tree_peak_and_cleanup_on_error(monkeypatch):
    sampled = threading.Event()
    workers = set()
    caller = threading.current_thread()

    def children(recursive):
        assert recursive
        if threading.current_thread() is caller:
            return []
        workers.add(threading.current_thread())
        sampled.set()
        return [SimpleNamespace(pid=2, memory_info=lambda: SimpleNamespace(rss=30))]

    root = SimpleNamespace(pid=1, children=children, memory_info=lambda: SimpleNamespace(rss=10))
    monkeypatch.setattr(resources.psutil, 'Process', lambda: root)
    shutdown = threading.Event()
    gpu = SimpleNamespace(
        nvmlInit=lambda: None, nvmlShutdown=shutdown.set, NVMLError=RuntimeError,
        nvmlDeviceGetCount=lambda: 1, nvmlDeviceGetHandleByIndex=lambda i: i,
        nvmlDeviceGetComputeRunningProcesses=lambda device: [
            SimpleNamespace(pid=2, usedGpuMemory=50),
            SimpleNamespace(pid=3, usedGpuMemory=100),
        ],
    )
    monkeypatch.setitem(sys.modules, 'pynvml', gpu)
    with pytest.raises(RuntimeError, match='query failed'):
        with resources.measure(0.001) as stats:
            assert sampled.wait(2)
            raise RuntimeError('query failed')
    assert stats['seconds'] > 0
    assert stats['sample_interval_s'] == 0.001
    assert stats['peak_rss_bytes'] == 40
    assert stats['gpu_bytes'] == 50
    assert shutdown.is_set()
    assert len(workers) == 1 and not workers.pop().is_alive()


@pytest.mark.parametrize('interval', [0, -1, float('nan'), float('inf')])
def test_invalid_interval(interval):
    with pytest.raises(ValueError):
        with resources.measure(interval):
            pytest.fail('invalid interval accepted')


def test_summary():
    rows = [
        dict(retrieval=dict(seconds=1, peak_rss_bytes=10), generation=dict(seconds=4),
             tokens=0, error=None),
        dict(retrieval=dict(seconds=3), generation=dict(seconds=1, gpu_bytes=0), tokens=12),
        dict(retrieval=dict(seconds=100), generation=dict(peak_rss_bytes=20),
             tokens=None, error='timeout'),
    ]
    summary = resources.summarize(rows)
    assert summary['retrieval_p50_s'] == 2
    assert summary['retrieval_p95_s'] == pytest.approx(2.9)
    assert summary['generation_p50_s'] == 2.5
    assert summary['generation_p95_s'] == pytest.approx(3.85)
    assert summary['end_to_end_p50_s'] == 4.5
    assert summary['end_to_end_p95_s'] == pytest.approx(4.95)
    assert summary['queries_per_second'] == pytest.approx(2 / 9)
    assert summary['peak_rss_bytes'] == 20
    assert summary['gpu_bytes'] == 0
    assert summary['total_tokens'] == 12
    assert summary['tokens_per_query'] == 6
    json.dumps(summary, allow_nan=False)


def test_missing_metrics():
    assert all(v is None for v in resources.summarize([]).values())
    row = dict(retrieval=dict(seconds=0), generation=dict(seconds=0))
    summary = resources.summarize([row])
    assert summary['end_to_end_p95_s'] == 0
    assert summary['queries_per_second'] is None
    assert summary['gpu_bytes'] is None
    assert summary['tokens_per_query'] is None
    partial = resources.summarize([dict(row, tokens=10), dict(row, tokens=None)])
    assert partial['total_tokens'] is None
    assert partial['tokens_per_query'] is None