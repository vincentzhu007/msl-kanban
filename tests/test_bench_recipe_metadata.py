#!/usr/bin/env python3
"""Unit tests for bench_recipe.cc .msl metadata parsing (old KV layout and new manifest layout).

Builds a host probe from bench_recipe.cc with stub llm headers and runs it with the
seven recipe arguments; the probe forks a worker that writes the device log.
Usage: python3 tests/test_bench_recipe_metadata.py
"""
import ctypes
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
REAL_MANIFEST = Path(__file__).resolve().parent / 'fixtures' / 'bench_recipe' / 'manifest_qwen25_05b_q30_20261218.json'

STUB_TYPES = '''#pragma once
#include <stdbool.h>
#include <stdint.h>
typedef struct MSLLMModel *MSLLMModelHandle;
typedef enum { kMSLLM_SUCCESS = 0 } MSLLMStatus;
typedef enum { kMSLLM_RUNNING = 0, kMSLLM_FINISHED_BY_EOS = 1 } MSLLMFinishReason;
typedef struct { int32_t max_new_tokens; bool do_sample; float temperature; int32_t top_k; float top_p;
  float repetition_penalty; } MSLLMGenerationConfig;
typedef void (*MSLLMStreamCallback)(const char *, MSLLMFinishReason, void *);
'''
STUB_LLM = '''#pragma once
#include "llm/llm_types.h"
#ifdef __cplusplus
extern "C" {
#endif
MSLLMModelHandle MSLLMCreateModel(void);
MSLLMStatus MSLLMDestroyModel(MSLLMModelHandle *);
MSLLMStatus MSLLMBuildModel(MSLLMModelHandle, const char *);
MSLLMStatus MSLLMSetGenerationConfig(MSLLMModelHandle, MSLLMGenerationConfig);
MSLLMStatus MSLLMStreamGenerate(MSLLMModelHandle, const char *, MSLLMStreamCallback, void *);
#ifdef __cplusplus
}
#endif
'''
# The benchmark path must stop at the context check or reach model creation; the stub fails creation.
STUB_IMPL = '''#include "llm/llm.h"
#include <cstdio>
extern "C" {
MSLLMModelHandle MSLLMCreateModel(void) { std::puts("STUB_CREATE_MODEL"); return nullptr; }
MSLLMStatus MSLLMDestroyModel(MSLLMModelHandle *) { return kMSLLM_SUCCESS; }
MSLLMStatus MSLLMBuildModel(MSLLMModelHandle, const char *) { return kMSLLM_SUCCESS; }
MSLLMStatus MSLLMSetGenerationConfig(MSLLMModelHandle, MSLLMGenerationConfig) { return kMSLLM_SUCCESS; }
MSLLMStatus MSLLMStreamGenerate(MSLLMModelHandle, const char *, MSLLMStreamCallback, void *) { return kMSLLM_SUCCESS; }
}
'''


def compiler():
    for name in (os.environ.get('CXX'), 'clang++', 'g++', 'c++'):
        if name and shutil.which(name):
            return name
    raise unittest.SkipTest('no host C++ compiler')


def kv_entry(key, value, kind):
    key = key.encode()
    if kind == 1:
        data = struct.pack('<I', value)
    elif kind == 0:
        data = bytes([value])
    else:
        data = value.encode()
    return struct.pack('<I', len(key)) + key + struct.pack('<II', kind, len(data)) + data


def old_msl(entries):
    body = b''.join(entries)
    return b'.MSL' + struct.pack('<IIIII', 1, len(entries), 0, 4096, 0) + body + b'\0' * 64


def new_msl(resources, declared=None):
    """resources: list of (name, payload). Table starts at 24, payloads at 4096."""
    count = len(resources) if declared is None else declared
    table_end = 24 + 88 * len(resources)
    table, blobs, offset = b'', b'', 4096
    for name, payload in resources:
        table += name.encode().ljust(64, b'\0') + struct.pack('<QQII', offset, len(payload), 1, 0)
        span = max(4096, (len(payload) + 4095) // 4096 * 4096)
        blobs += payload.ljust(span, b'\0')
        offset += span
    head = b'.MSL' + struct.pack('<IIIII', 1, 0, count, 4096, 0)
    return head + table + b'\0' * (4096 - table_end) + blobs


def patch_entry(data, index, offset=None, size=None):
    data = bytearray(data)
    base = 24 + 88 * index
    if offset is not None:
        data[base + 64:base + 72] = struct.pack('<Q', offset)
    if size is not None:
        data[base + 72:base + 80] = struct.pack('<Q', size)
    return bytes(data)


def manifest(graphs):
    doc = {'format_version': '1.0', 'model': {'name': 'm', 'task': 'generation'}, 'graphs': graphs}
    return json.dumps(doc, indent=2).encode()


class BenchRecipeMetadata(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The probe worker calls setsid(); become a subreaper so it stays our child and we can read its exit code.
        ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)
        cls.tmp = tempfile.TemporaryDirectory()
        work = Path(cls.tmp.name)
        (work / 'llm').mkdir()
        (work / 'llm' / 'llm_types.h').write_text(STUB_TYPES)
        (work / 'llm' / 'llm.h').write_text(STUB_LLM)
        (work / 'stub.cc').write_text(STUB_IMPL)
        cls.probe = work / 'probe'
        cmd = [compiler(), '-std=c++17', '-Wall', '-Wextra', '-I', str(work),
               str(ROOT / 'scripts/edge_slm_bench/bench_recipe.cc'), str(work / 'stub.cc'), '-o', str(cls.probe)]
        built = subprocess.run(cmd, capture_output=True, text=True)
        if built.returncode:
            raise AssertionError('host build failed:\n' + built.stdout + built.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def write(self, data):
        self.counter = getattr(self, 'counter', 0) + 1
        path = Path(self.tmp.name) / ('m%d.msl' % self.counter)
        path.write_bytes(data)
        return str(path)

    def bench(self, data, context=2048):
        """Runs the probe and returns (worker exit code, worker log)."""
        log = Path(self.tmp.name) / 'log.txt'
        if log.exists():
            log.unlink()
        parent = subprocess.run([str(self.probe), self.write(data), '2', str(log), str(context), '4', '2'],
                                capture_output=True, text=True, timeout=60, check=True)
        pid = int(parent.stdout.split('WORKER_PID')[1].split()[0])
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            waited, status = os.waitpid(pid, os.WNOHANG)
            if waited == pid:
                return os.waitstatus_to_exitcode(status), log.read_text() if log.exists() else ''
            time.sleep(0.05)
        os.kill(pid, 9)
        raise AssertionError('worker did not exit')

    def assert_context(self, data, expected_meta, context=2048):
        code, log = self.bench(data, context)
        self.assertEqual(code, 3)  # stub fails MSLLMCreateModel right after the context check
        self.assertIn('STUB_CREATE_MODEL', log)
        self.assertNotIn('mismatch', log)
        self.assertEqual([line for line in log.splitlines() if line.startswith('META ')], expected_meta)

    def assert_unknown_context(self, data):
        code, log = self.bench(data)
        # Unreadable metadata exits 2 silently; a readable package without a context exits 2 after the mismatch line.
        self.assertEqual(code, 2)
        self.assertTrue(log == '' or 'ERROR model context mismatch: -1 vs 2048' in log, log)
        self.assertNotIn('STUB_CREATE_MODEL', log)

    # 1. old layout
    def test_old_layout_reads_kv_max_length(self):
        data = old_msl([kv_entry('model.name', 'qwen', 4), kv_entry('npu.max_length', 2048, 1),
                        kv_entry('npu.chunk_size', 64, 1)])
        self.assert_context(data, ['META model.name=qwen', 'META npu.max_length=2048', 'META npu.chunk_size=64'])

    def test_old_layout_mismatch_still_reported(self):
        code, log = self.bench(old_msl([kv_entry('npu.max_length', 1024, 1)]))
        self.assertEqual(code, 2)
        self.assertIn('ERROR model context mismatch: 1024 vs 2048', log)

    # 2. new layout
    def test_new_layout_real_manifest(self):
        real = REAL_MANIFEST.read_bytes()
        self.assertIn(b'\n  "graphs": [', real)
        self.assert_context(new_msl([('npu_offline/model.omc', b'omc'), ('vocab/vocab.bin', b'vocab'),
                                     ('manifest.json', real)]), ['META npu.max_length=2048'])

    def test_new_layout_compact_json_and_manifest_first(self):
        compact = b'{"graphs":[{"id":"text","kind":"llm","dims":{"max_length":2048}}]}'
        self.assert_context(new_msl([('manifest.json', compact), ('weights/w', b'w')]), ['META npu.max_length=2048'])

    def test_new_layout_multi_graph_prefers_llm_kind(self):
        doc = manifest([{'id': 'vision', 'kind': 'vision', 'dims': {'num_deepstack': 1}},
                        {'id': 'draft', 'kind': 'draft', 'dims': {'max_length': 512}},
                        {'id': 'text', 'kind': 'llm', 'dims': {'head_dim': 64, 'max_length': 2048}}])
        self.assert_context(new_msl([('a', b'a'), ('manifest.json', doc)]), ['META npu.max_length=2048'])

    def test_new_layout_strings_with_braces_and_escapes(self):
        doc = ('{\n\t"note" : "brace } and \\"graphs\\" [ {",\n'
               '  "graphs": [ {"id": "text", "kind": "llm", "file": "a\\/b", '
               '"dims": {"max_length": 4096, "x": [1, 2.5, -3e2, true, null]}} ],\n'
               '  "tail": {}\n}\n').encode()
        self.assert_context(new_msl([('manifest.json', doc)]), ['META npu.max_length=4096'], context=4096)

    def test_new_layout_mismatch_reported_with_parsed_value(self):
        code, log = self.bench(new_msl([('manifest.json', manifest([{'kind': 'llm', 'dims': {'max_length': 1024}}]))]))
        self.assertEqual(code, 2)
        self.assertIn('ERROR model context mismatch: 1024 vs 2048', log)

    # 3. missing / corrupt / out of range
    def test_rejects_bad_magic_and_short_file(self):
        self.assert_unknown_context(b'NOPE' + b'\0' * 40)
        self.assert_unknown_context(b'.MSL' + b'\0' * 4)
        self.assert_unknown_context(b'')

    def test_rejects_missing_manifest(self):
        self.assert_unknown_context(new_msl([('npu_offline/model.omc', b'x')]))
        self.assert_unknown_context(new_msl([], declared=0))

    def test_rejects_truncated_table(self):
        data = new_msl([('manifest.json', manifest([{'kind': 'llm', 'dims': {'max_length': 2048}}]))])
        self.assert_unknown_context(new_msl([('manifest.json', b'{}')], declared=3)[:24 + 88])
        self.assert_unknown_context(data[:60])

    def test_rejects_out_of_range_manifest(self):
        data = new_msl([('weights/w', b'w'),
                        ('manifest.json', manifest([{'kind': 'llm', 'dims': {'max_length': 2048}}]))])
        self.assert_unknown_context(patch_entry(data, 1, offset=len(data) - 4))
        self.assert_unknown_context(patch_entry(data, 1, offset=1 << 40))
        self.assert_unknown_context(patch_entry(data, 1, size=1 << 40))
        self.assert_unknown_context(patch_entry(data, 1, offset=0))
        self.assert_unknown_context(patch_entry(data, 1, size=0))

    def test_corrupt_or_incomplete_manifest_reports_unknown_context(self):
        good = manifest([{'kind': 'llm', 'dims': {'max_length': 2048}}])
        cases = [b'{"graphs": [', good[:-5], b'not json', b'[]',
                 manifest([{'kind': 'llm', 'dims': {'head_dim': 64}}]),
                 manifest([{'kind': 'llm', 'dims': {'max_length': '2048'}}]),
                 manifest([{'kind': 'llm', 'dims': {'max_length': 2048.5}}]),
                 manifest([{'kind': 'a', 'dims': {'max_length': 1024}}, {'kind': 'b', 'dims': {'max_length': 2048}}]),
                 good + b' trailing']
        for doc in cases:
            with self.subTest(doc=doc[:40]):
                self.assert_unknown_context(new_msl([('manifest.json', doc)]))


if __name__ == '__main__':
    unittest.main()
