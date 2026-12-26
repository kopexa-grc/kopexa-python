"""Time the SDK itself needs. Run: uv run python benchmarks/bench.py"""

import subprocess
import sys
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "tests"))
from support import FakeKopexa, answer, client


def records(count):
    for i in range(count):
        yield {
            "displayName": f"server-{i}",
            "kind": "HARDWARE",
            "externalType": "device",
            "externalId": str(i),
            "serial": f"SN{i:08}",
            "fields": {"rack": "A1", "units": 2},
        }


def reply(request):
    return answer({"results": [{"outcome": "UPSERT_OUTCOME_UNCHANGED"}] * 200})


def run(count):
    fake = FakeKopexa(reply)
    for _ in client(fake).assets.batch_upsert("1", records(count)):
        fake.calls.clear()


def main():
    run(1_000)
    started = time.perf_counter()
    run(100_000)
    print(f"own time per batch of 200:  {(time.perf_counter() - started) / 500 * 1000:.2f} ms")
    for count in (10_000, 100_000):
        tracemalloc.start()
        run(count)
        print(f"peak memory, {count:>7,}:      {tracemalloc.get_traced_memory()[1] / 1e6:.1f} MB")
        tracemalloc.stop()
    best = {}
    for code in ("pass", "import kopexa"):
        times = []
        for _ in range(7):
            started = time.perf_counter()
            subprocess.run([sys.executable, "-c", code], check=True)
            times.append(time.perf_counter() - started)
        best[code] = min(times)
    print(f"import:                     {(best['import kopexa'] - best['pass']) * 1000:.0f} ms")


main()
