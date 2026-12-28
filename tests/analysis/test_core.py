"""Large-file core lifecycle, bounds, cancellation and chunk boundary regressions."""
import datetime
import hashlib
import json
import struct
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from fixtures.make_big import make_big
from n6705c_seq.analysis import core
from n6705c_seq.analysis.contracts import AnalysisCancelled, SourceChanged, LimitExceeded, CacheWriteError


def opened(tmp_path, cache_root, n=3001):
    path = make_big(tmp_path / 'source.dlog', n, channels=2, trailer=True)
    meta, blob = core.open_dlog(path, cache_root)
    return path, meta, core.acquire_handle(meta['handle'], cache_root), blob


def test_paths_maps_refcounts_and_roots(tmp_path, cache_root):
    path, meta, entry, _ = opened(tmp_path, cache_root)
    assert meta['handle'] == hashlib.sha1(path.read_bytes()).hexdigest()
    assert meta['fileName'] == path.name
    assert meta['cacheVersion'] == core.CACHE_VERSION
    assert all(isinstance(a, np.memmap) and not a.flags.writeable for a in entry['V'].values())
    second = core.acquire_handle(meta['handle'], cache_root)
    assert second is entry
    assert core.close_all() is False
    core.release_handle(entry)
    assert core.close_all() is False
    other_root = tmp_path / 'other'
    core.open_dlog(path, other_root)
    other = core.acquire_handle(meta['handle'], other_root)
    assert other is not entry
    core.release_handle(second)
    assert not core.close_all()
    assert entry['V'][1]._mmap.closed
    core.release_handle(other)
    assert core.close_all()


@pytest.mark.parametrize('damage', ['version', 'missing', 'truncated', 'metadata'])
def test_cache_damage_rebuilt(tmp_path, cache_root, damage):
    path, meta, entry, blob = opened(tmp_path, cache_root)
    core.release_handle(entry)
    assert core.close_all()  # Windows cannot unlink/truncate files that are still mapped
    directory = cache_root / meta['handle']
    if damage == 'version':
        m = json.loads((directory / 'meta.json').read_text())
        m['cacheVersion'] = -1
        (directory / 'meta.json').write_text(json.dumps(m))
    elif damage == 'missing':
        (directory / 'P1_l0min.npy').unlink()
    elif damage == 'truncated':
        (directory / 'V1.npy').write_bytes(b'broken')
    else:
        (directory / 'meta.json').write_text('{')
    rebuilt, new_blob = core.open_dlog(path, cache_root)
    assert rebuilt['cacheVersion'] == core.CACHE_VERSION and new_blob == blob
    assert not list(cache_root.glob('*.tmp-*'))


@pytest.mark.parametrize('stage', ['hash', 'parse', 'lod'])
def test_cancel_cleans_build(tmp_path, cache_root, stage):
    path = make_big(tmp_path / 'cancel.dlog', 10003, channels=2)
    flag = threading.Event()
    cancelled_at = []
    def progress(current, pct):
        if current == stage and not flag.is_set():
            cancelled_at.append(time.monotonic())
            flag.set()
    with pytest.raises(AnalysisCancelled):
        core.open_dlog(path, cache_root, cancel=flag, progress=progress)
    assert time.monotonic() - cancelled_at[0] < 2
    assert list(cache_root.iterdir()) == []
    assert core.close_all()


@pytest.mark.parametrize('stage', ['hash', 'parse', 'lod'])
def test_source_change_not_published(tmp_path, cache_root, stage):
    path = make_big(tmp_path / 'changing.dlog', 10003, channels=2)
    changed = False
    def progress(current, pct):
        nonlocal changed
        if current == stage and not changed:
            changed = True
            with path.open('ab') as f:
                f.write(b'change')
    with pytest.raises(SourceChanged):
        core.open_dlog(path, cache_root, progress=progress)
    assert list(cache_root.iterdir()) == []


def test_same_digest_only_one_build(tmp_path, cache_root, monkeypatch):
    path = make_big(tmp_path / 'parallel.dlog', 10003)
    original = core._build_cache
    builds = []
    def build(*args):
        builds.append(1)
        time.sleep(.05)
        return original(*args)
    monkeypatch.setattr(core, '_build_cache', build)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: core.open_dlog(path, cache_root), range(4)))
    assert len(builds) == 1
    assert all(m == results[0][0] and b == results[0][1] for m, b in results)
    assert len(list(cache_root.iterdir())) == 1


def test_waiting_builder_cancellable(tmp_path, cache_root):
    path = make_big(tmp_path / 'waiting.dlog', 100)
    digest = hashlib.sha1(path.read_bytes()).hexdigest()
    flag = threading.Event()
    with core.storage.path_lock(cache_root / digest):
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(core.open_dlog, path, cache_root, cancel=flag)
            flag.set()
            with pytest.raises(AnalysisCancelled):
                future.result(timeout=2)


def test_chunked_values_stats_and_corrected_buckets(tmp_path, cache_root, monkeypatch):
    _, _, entry, _ = opened(tmp_path, cache_root)
    ref = core.get_values(entry, 'P', 1, 0, 3005, True, .1)
    monkeypatch.setattr(core, 'CORE_CHUNK_RECORDS', 127)
    monkeypatch.setattr(core, '_STATS_CHUNK', 127)
    got = core.get_values(entry, 'P', 1, 0, 3005, True, .1)
    assert np.array_equal(ref, got)
    stats = core.compute_stats(entry, 'P', 1, 0, 3005, True, .1)
    assert stats['min'] == ref.min() and stats['max'] == ref.max()
    assert np.isclose(stats['avg'], ref.mean(), rtol=1e-9)
    t, mn, mx = core.compute_buckets(entry, 'P', 1, 0, 3005, 19, True, .1)
    size = -(-len(ref) // 19)
    starts = np.arange(0, len(ref), size)
    assert np.array_equal(mn, np.minimum.reduceat(ref, starts))
    assert np.array_equal(mx, np.maximum.reduceat(ref, starts))
    assert t.size == mn.size
    with pytest.raises(LimitExceeded):
        core.get_values(entry, 'V', 1, 0, core.CORE_MAX_VALUES_SPAN, False, 0)
    with pytest.raises(LimitExceeded):
        core.compute_buckets(entry, 'V', 1, 0, 10, core.MAX_BUCKETS + 1, False, 0)


def test_lru_closes_unpinned_maps(tmp_path, cache_root, monkeypatch):
    path, meta, entry, _ = opened(tmp_path, cache_root)
    monkeypatch.setattr(core, 'CACHE_MAX_BYTES', 1)
    path2 = make_big(tmp_path / 'two.dlog', 100)
    meta2, _ = core.open_dlog(path2, cache_root)
    assert entry['dir'].exists() and not entry['V'][1]._mmap.closed
    core.release_handle(entry)
    core.open_dlog(path2, cache_root)
    assert not entry['dir'].exists() and entry['V'][1]._mmap.closed
    assert (cache_root / meta2['handle']).exists()


def test_csv_sparse_compare_gathers_and_cancels(tmp_path, cache_root, monkeypatch):
    _, _, primary, _ = opened(tmp_path, cache_root)
    # A virtual huge source detects accidental contiguous reads without allocating it.
    class Sparse:
        def __getitem__(self, index):
            assert isinstance(index, np.ndarray), 'compare must gather indices'
            assert index.size <= core.CSV_ROWS_PER_CHUNK
            return index.astype(np.float32)
    other = {'meta': {'tint': 1e-9, 'nRecords': 10**12}, 'V': {1: Sparse()}, 'I': {1: Sparse()}}
    cols = [{'entry': other, 'kind': 'P', 'ch': 1, 'label': 'compare'}]
    flag = threading.Event()
    stream = core.iter_csv(primary, cols, 0, 100, True, .1, datetime.datetime(2026, 1, 1), cancel=flag)
    assert next(stream).startswith(b'14585A')
    body = next(stream)
    assert body.count(b'\r\n') == 101
    stream = core.iter_csv(primary, cols, 0, 100, False, 0, datetime.datetime.now(), cancel=flag)
    next(stream)
    flag.set()
    with pytest.raises(AnalysisCancelled):
        next(stream)


def test_failed_publish_closes_maps_and_removes_tmp(tmp_path, cache_root, monkeypatch):
    path = make_big(tmp_path / 'write.dlog', 100)
    def fail(*args):
        raise OSError('disk full')
    monkeypatch.setattr(core.os, 'replace', fail)
    with pytest.raises(CacheWriteError):
        core.open_dlog(path, cache_root)
    assert list(cache_root.iterdir()) == []


def test_open_refuses_lod_over_response_limit_without_leaking_pin(tmp_path, cache_root, monkeypatch):
    path = make_big(tmp_path / 'big.dlog', 100)
    monkeypatch.setattr(core, "MAX_RESPONSE_BYTES", core.META_RESERVE_BYTES + 16)
    with pytest.raises(LimitExceeded):
        core.open_handle(path, cache_root)
    assert all(e['_refs'] == 0 for e in core._open_cache.values())
    assert core.close_all()


def test_h1_open_handle_transfers_one_reference(tmp_path, cache_root):
    path = make_big(tmp_path / 'owned.dlog', 100)
    meta, blob, entry = core.open_handle(path, cache_root)
    assert entry['_refs'] == 1
    assert not core.close_all()
    # Reopening a pinned digest must reuse its live mappings.
    meta2, blob2, second = core.open_handle(path, cache_root)
    assert second is entry and entry['_refs'] == 2
    assert meta2 == meta and blob2 == blob
    core.release_handle(second)
    core.release_handle(entry)
    assert core.close_all()
    assert core.open_dlog(path, cache_root) == (meta, blob)
    assert all(e['_refs'] == 0 for e in core._open_cache.values())
    assert core.close_all()


@pytest.mark.parametrize('warm', [False, True])
@pytest.mark.parametrize('failure', ['cancel', 'source', 'blob', 'evict'])
def test_h2_failure_after_pin_releases(tmp_path, cache_root, monkeypatch, warm, failure):
    path = make_big(tmp_path / 'failure.dlog', 100)
    if warm:
        core.open_dlog(path, cache_root)
    flag = threading.Event()
    acquire = core.acquire_handle
    acquired = []

    class BrokenBlob:
        size = 1
        nbytes = 4
        def tobytes(self):
            raise RuntimeError('blob failed')

    def progress(stage, pct):
        if stage == 'pinned':
            if failure == 'cancel':
                flag.set()
            elif failure == 'source':
                with path.open('ab') as f:
                    f.write(b'changed')

    def pin(*args):
        entry = acquire(*args)
        acquired.append(entry)
        if failure == 'blob':
            entry['lod'][next(iter(entry['lod']))] = BrokenBlob()
        progress('pinned', 100)
        return entry

    def fail_evict(*args):
        raise RuntimeError('evict failed')

    monkeypatch.setattr(core, 'acquire_handle', pin)
    if failure == 'evict':
        monkeypatch.setattr(core, '_evict', fail_evict)
    error = {'cancel': AnalysisCancelled, 'source': SourceChanged,
             'blob': RuntimeError, 'evict': RuntimeError}[failure]
    with pytest.raises(error):
        core.open_handle(path, cache_root, cancel=flag, progress=progress)
    assert len(acquired) == 1 and acquired[0]['_refs'] == 0
    assert core.close_all()
    assert not list(cache_root.glob('*.tmp-*'))


def test_h3_returned_pin_survives_concurrent_eviction(tmp_path, cache_root, monkeypatch):
    path = make_big(tmp_path / 'a.dlog', 101)
    other = make_big(tmp_path / 'b.dlog', 102)
    monkeypatch.setattr(core, 'CACHE_MAX_BYTES', 1)
    _, _, entry = core.open_handle(path, cache_root)
    before = core.get_values(entry, 'V', 1, 0, 100, False, 0)
    with ThreadPoolExecutor(1) as pool:
        pool.submit(core.open_dlog, other, cache_root).result(timeout=5)
    assert entry['dir'].exists() and not entry['V'][1]._mmap.closed
    assert np.array_equal(core.get_values(entry, 'V', 1, 0, 100, False, 0), before)
    core.release_handle(entry)
    core.open_dlog(other, cache_root)
    assert entry['V'][1]._mmap.closed and not entry['dir'].exists()
    core.release_handle(entry)  # stale release is harmless


def test_h7_open_skips_busy_directory_and_continues(tmp_path, cache_root, monkeypatch):
    paths = [make_big(tmp_path / f'{n}.dlog', n) for n in (101, 102, 103)]
    _, _, busy = core.open_handle(paths[0], cache_root)
    _, _, victim = core.open_handle(paths[1], cache_root)
    core.release_handle(busy)
    core.release_handle(victim)
    rename = type(cache_root).rename
    attempts = []

    def retire(path, target):
        if path in (busy['dir'], victim['dir']):
            entry = busy if path == busy['dir'] else victim
            assert entry['V'][1]._mmap.closed  # close before Windows deletion
            attempts.append(path)
            if path == busy['dir']:
                raise PermissionError('in use')
        return rename(path, target)

    monkeypatch.setattr(type(cache_root), 'rename', retire)
    monkeypatch.setattr(core, 'CACHE_MAX_BYTES', 1)
    meta, _ = core.open_dlog(paths[2], cache_root)
    assert set(attempts) == {busy['dir'], victim['dir']}
    assert busy['dir'].exists() and not victim['dir'].exists()
    assert (cache_root / meta['handle']).exists()


@pytest.mark.parametrize('stage', ['hash', pytest.param('parse', marks=pytest.mark.skipif(
    sys.platform == 'win32', reason='cannot truncate a file that is memory-mapped on Windows'))])
def test_r1_r2_truncation_at_checkpoint(tmp_path, cache_root, stage):
    path = make_big(tmp_path / 'truncate.dlog', 10003)
    changed = False
    def progress(current, pct):
        nonlocal changed
        if current == stage and not changed:
            changed = True
            with path.open('r+b') as f:
                f.truncate(1)
    with pytest.raises(SourceChanged):
        core.open_handle(path, cache_root, progress=progress)
    assert changed
    assert list(cache_root.iterdir()) == []
    assert core.close_all()


def test_r3_source_deleted_before_open(tmp_path, cache_root):
    path = make_big(tmp_path / 'gone.dlog', 100)
    path.unlink()
    with pytest.raises(SourceChanged):
        core.open_handle(path, cache_root)
    assert list(cache_root.iterdir()) == []


@pytest.mark.parametrize('change', ['delete', 'resize', 'unchanged'])
def test_r4_hash_read_oserror_restats(tmp_path, cache_root, monkeypatch, change):
    path = make_big(tmp_path / 'read.dlog', 100)
    path_open = type(path).open
    error = OSError('source read failed')

    class FailingReader:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, size):
            if change == 'delete':
                path.unlink()
            elif change == 'resize':
                with path_open(path, 'ab') as f:
                    f.write(b'change')
            raise error

    def open_source(p, *args, **kwargs):
        if p == path and args == ('rb',):
            return FailingReader()
        return path_open(p, *args, **kwargs)

    monkeypatch.setattr(type(path), 'open', open_source)
    with pytest.raises(SourceChanged if change != 'unchanged' else OSError) as caught:
        core.open_handle(path, cache_root)
    if change == 'unchanged':
        assert caught.value is error
    assert list(cache_root.iterdir()) == []


@pytest.mark.parametrize('step', ['memmap', 'parse'])
@pytest.mark.parametrize('changed', [False, True])
def test_source_build_oserror_restats(tmp_path, cache_root, monkeypatch, step, changed):
    if changed and step == 'parse' and sys.platform == 'win32':
        pytest.skip('cannot delete a file that is memory-mapped on Windows')
    path = make_big(tmp_path / 'build-read.dlog', 100)
    def fail(*args, **kwargs):
        if changed:
            path.unlink()
        raise OSError('read failed')
    if step == 'memmap':
        monkeypatch.setattr(core.np, 'memmap', fail)
    else:
        monkeypatch.setattr(core, 'parse_dlog', fail)
    with pytest.raises(SourceChanged if changed else CacheWriteError):
        core.open_handle(path, cache_root)
    assert list(cache_root.iterdir()) == []


@pytest.mark.parametrize('value', ['nan', 'inf', '-inf', '0', '-0.001'])
def test_invalid_tint_rejected(tmp_path, cache_root, value):
    path = make_big(tmp_path / 'invalid-tint.dlog', 3)
    data = path.read_bytes().replace(b'<tint>0.001</tint>', f'<tint>{value}</tint>'.encode())
    path.write_bytes(data)
    with pytest.raises(core.DlogFormatError):
        core.parse_dlog(data)
    with pytest.raises(core.DlogFormatError):
        core.open_handle(path, cache_root)
    assert list(cache_root.iterdir()) == []


@pytest.mark.parametrize('value, expected', [('nan', None), ('inf', None), ('-inf', None),
                                             ('0', 0.0), ('1.5', 1.5)])
def test_declared_time_normalized(tmp_path, cache_root, value, expected):
    path = make_big(tmp_path / 'declared-time.dlog', 3)
    path.write_bytes(path.read_bytes().replace(b'<time>1.0</time>', f'<time>{value}</time>'.encode()))
    assert core.parse_dlog(path.read_bytes())['declaredTime'] == expected
    meta, _ = core.open_dlog(path, cache_root)
    assert meta['declaredTime'] == expected
    json.dumps(meta, allow_nan=False)
    # Also verify the persisted metadata on a warm open.
    assert core.close_all()
    warm, _ = core.open_dlog(path, cache_root)
    assert warm['declaredTime'] == expected


def test_csv_two_four_channel_files_and_column_limit(tmp_path, cache_root):
    primary_path = make_big(tmp_path / 'primary.dlog', 5, channels=4)
    compare_path = make_big(tmp_path / 'compare.dlog', 7, channels=4)
    _, _, primary = core.open_handle(primary_path, cache_root)
    _, _, compare = core.open_handle(compare_path, cache_root)
    columns = [dict(entry=entry, kind=kind, ch=ch, label=f'{source}:{kind}{ch}')
               for source, entry in [('p', primary), ('c', compare)]
               for ch in range(1, 5) for kind in 'VIP']
    now = datetime.datetime(2026, 1, 1)
    lines = b''.join(core.iter_csv(primary, columns, 0, 4, False, 0, now)).decode().splitlines()
    assert len(columns) == 24 and len(lines) == 9
    assert lines[3].split(',') == ['Time'] + [c['label'] for c in columns]
    for index, line in enumerate(lines[4:]):
        values = [float(cell) for cell in line.split(',')]
        assert len(values) == 25
        assert values[0] == pytest.approx(index * .001)
        for column, value in zip(columns, values[1:]):
            expected = core.get_values(column['entry'], column['kind'], column['ch'],
                                       index, index, False, 0)[0]
            assert value == pytest.approx(float(expected), abs=1e-9)
    with pytest.raises(LimitExceeded, match='CSV columns'):
        next(core.iter_csv(primary, columns + [columns[0]], 0, 4, False, 0, now))


@pytest.mark.parametrize('warm', [False, True])
def test_open_ignores_lru_touch_failure(tmp_path, cache_root, monkeypatch, warm):
    path = make_big(tmp_path / 'touch.dlog', 5)
    if warm:
        core.open_dlog(path, cache_root)
        assert core.close_all()
    def fail(*args, **kwargs):
        raise FileNotFoundError('another process moved the directory')
    monkeypatch.setattr(core.os, 'utime', fail)
    meta, _, entry = core.open_handle(path, cache_root)
    assert entry['_refs'] == 1
    assert core.acquire_handle(meta['handle'], cache_root) is entry
    assert entry['_refs'] == 2
    assert core.get_values(entry, 'V', 1, 0, 4, False, 0).size == 5


def test_csv_compare_index_rounds_half_up_like_viewer(tmp_path, cache_root):
    def make(name, tint, n):
        path = make_big(tmp_path / name, n, channels=1)
        path.write_bytes(path.read_bytes().replace(b'<tint>0.001</tint>', f'<tint>{tint}</tint>'.encode()))
        return core.open_handle(path, cache_root)[2]
    primary, compare = make('p.dlog', 1, 4), make('c.dlog', 2, 3)
    cols = [dict(entry=compare, kind='V', ch=1, label='c')]
    lines = b''.join(core.iter_csv(primary, cols, 0, 3, False, 0, datetime.datetime(2026, 1, 1))).decode().splitlines()
    # time 1 / period 2 = 0.5 -> sample 1 (Math.round), not 0 (half-to-even); time 3 -> 1.5 -> 2
    assert [float(line.split(',')[1]) for line in lines[4:]] == pytest.approx([1.0, 1.001, 1.001, 1.002])


def test_header_search_is_bounded_and_cancellable(monkeypatch):
    monkeypatch.setattr(core, 'DLOG_MAX_HEADER_BYTES', 64)
    with pytest.raises(core.DlogFormatError, match='exceeds 64 bytes'):
        core.parse_dlog(b'x' * 100 + b'</dlog>\n')
    flag = threading.Event()
    flag.set()
    with pytest.raises(AnalysisCancelled):
        core.parse_dlog(b'<dlog></dlog>\n', cancel=flag)


def _nan_entry(n=64 * 200):
    V = np.arange(n, dtype=np.float32)
    V[3] = np.nan          # partial block: valid extrema must survive
    V[64:128] = np.nan     # all-NaN block
    I = np.ones(n, dtype=np.float32)
    lod = core.build_lod({1: V}, {1: I}, n, [1])
    flat = {f'{key}_l{level}{which}': arr
            for key, levels in lod.items() for level in (0, 1)
            for which, arr in zip(('min', 'max'), levels[f'level{level}'])}
    return {'meta': {'tint': 1.0, 'nRecords': n}, 'V': {1: V}, 'I': {1: I}, 'lod': flat}, lod


def test_lod_ignores_nan_like_viewer():
    assert core.CACHE_VERSION == 2
    _, lod = _nan_entry()
    for key in ('V1', 'P1'):
        mn, mx = lod[key]['level0']
        assert mn.dtype == mx.dtype == np.float32
        assert (mn[0], mx[0]) == (0, 63)
        assert (mn[1], mx[1]) == (np.inf, -np.inf)
        mn, mx = lod[key]['level1']
        assert (mn[0], mx[0]) == (0, 4095)
    nan = np.full(5000, np.nan, dtype=np.float32)
    lod = core.build_lod({1: nan}, {1: nan}, nan.size, [1])
    for level in ('level0', 'level1'):
        mn, mx = lod['V1'][level]
        assert np.all(mn == np.inf) and np.all(mx == -np.inf)


@pytest.mark.parametrize('hi, n_buckets, first, second', [
    (255, 4, (0, 63), (np.inf, -np.inf)),            # raw scan
    (12799, 200, (0, 63), (np.inf, -np.inf)),        # LOD, one entry per bucket
    (12799, 100, (0, 63), (128, 255)),               # LOD, merged entries
])
def test_buckets_ignore_nan(hi, n_buckets, first, second):
    entry, _ = _nan_entry()
    _, mn, mx = core.compute_buckets(entry, 'V', 1, 0, hi, n_buckets, False, 0)
    assert (mn[0], mx[0]) == first
    assert (mn[1], mx[1]) == second


def test_lod_level_merge_ignores_nan():
    values = np.array([np.nan, 1, np.nan, np.nan], dtype=np.float32)
    level = {'min': values, 'max': values, 'factor': 64, 'n': 4}
    _, mn, mx = core._buckets_from_lod_level(level, 0, 255, 1.0, 2)
    assert mn.tolist() == [1, np.inf] and mx.tolist() == [1, -np.inf]


def test_model_is_not_borrowed_from_another_channel():
    header = (b'<dlog><tint>0.001</tint>'
              b'<channel id="1"><sense_volt>1</sense_volt></channel>'
              b'<channel id="2"><sense_volt>1</sense_volt><model>N6781A</model></channel></dlog>\n')
    data = header + struct.pack('>II2f', 0, 1, 1.0, 2.0)
    assert core.parse_dlog(data)['channelModels'] == ['CH1', 'N6781A', None, None]
