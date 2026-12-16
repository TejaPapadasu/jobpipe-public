import concurrent.futures as cf

from jobpipe.state import State


def test_state_is_safe_across_threads():
    s = State(None)

    def work(i):
        for j in range(50):
            s.set(f"drive:{i}:{j}", {"link": j})
            s.get(f"drive:{i}:{j}")
            s.record_health(f"src{i}", True, 1)
        return True

    with cf.ThreadPoolExecutor(max_workers=6) as pool:
        assert all(pool.map(work, range(6)))
    assert len(s.items("drive:")) == 300
