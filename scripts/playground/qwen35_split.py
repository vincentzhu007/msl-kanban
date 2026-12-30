"""Per-request Qwen3.5 split-long inference on Kirin 9050 Pro."""
import codecs
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

PHONE = 'kirin9050-pro'
MODEL = 'Qwen3.5-35B-A3B'
BUNDLE = 'com.example.binrunner'
BIN = 'data/storage/el2/base/haps/entry/files/bin'


@dataclass(frozen=True)
class Request:
    prompt: bytes
    limit: int
    tokens: int = 0


def check_config(args):
    if args.phone_type != PHONE or args.model_id != MODEL:
        raise ValueError(f'The split-long runner requires {PHONE} and {MODEL}.')
    if not args.tokenizer or not args.lease_dir:
        raise ValueError('Provide the matching --tokenizer and shared --lease-dir.')
    if not re.fullmatch(r'bin/[a-zA-Z0-9._-]+', args.split_long_runner) or not re.fullmatch(
            r'@/bin/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9._-]+\.msl', args.model_path):
        raise ValueError('Expected bin/RUNNER and @/bin/MODEL.msl.')


@contextmanager
def stage_prompt(device, prompt, job=None, consumed=None):
    # The runner reads a file. No visitor text enters HDC shell or BinRunner arguments.
    name = job or f'pg-{uuid.uuid4().hex}.txt'
    hdc = ['hdc', '-t', device]
    shell = hdc + ['shell', '-b', BUNDLE]
    with tempfile.TemporaryDirectory() as folder:
        local = Path(folder) / name
        local.write_bytes(prompt)
        try:
            subprocess.run(hdc + ['file', 'send', '-b', BUNDLE, str(local), f'{BIN}/{name}'],
                           capture_output=True, timeout=30, check=True)
            digest = hashlib.sha256(prompt).hexdigest()
            verify = f'sha256sum {name}'
            if job:
                # The native waiter only opens the payload after the checksum passes.
                verify = f"echo '{digest}  {name}' | sha256sum -c - && touch {name}.go && echo READY"
            result = subprocess.run(shell + [f'cd {BIN} && {verify}'],
                                    capture_output=True, timeout=10, check=True, text=True)
            expected = [name + ':', 'OK', 'READY'] if job else [digest, name]
            if result.stdout.split() != expected:
                raise OSError('Prompt transfer failed')
            yield '@/bin/' + name
        finally:
            if not consumed or not consumed():
                cleanup = f'{name}.go {name}' if job else name
                subprocess.run(shell + [f'cd {BIN} && rm -f {cleanup}'],
                               capture_output=True, timeout=10, check=True)


def stream_text(output, emit):
    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
    # The runner adds a final newline when it flushes the tokenizer.
    tail = ''
    with output:
        while chunk := output.read(4096):
            text = tail + decoder.decode(chunk)
            tail = '\n' if text.endswith('\n') else ''
            if piece := text.removesuffix('\n'):
                emit(piece)
        if piece := (tail + decoder.decode(b'', final=True)).removesuffix('\n'):
            emit(piece)


def complete(args, request, generation, emit):
    """Emit UTF-8 fragments from stdout. Only stderr carries runner diagnostics."""
    with stage_prompt(args.device, request.prompt) as remote, tempfile.TemporaryFile() as log:
        read_flag = '' if getattr(args, 'split_native_cache', False) else '--mmap-misses '
        command = (f'{args.split_long_runner} {args.model_path} --tokens {request.limit} '
                   f'{read_flag}--raw --prompt-file {remote}')
        process = generation.launch(
            [sys.executable, '-m', 'binrunner', '-t', args.device, '-p', args.port,
             'run', '--timeout', '240', command],
            cwd=args.binrunner, stdout=subprocess.PIPE, stderr=log, bufsize=0)
        try:
            stream_text(process.stdout, emit)
            code = process.wait(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        log.seek(0)
        return read_report(code, log.read())


def read_report(code, stats):
    reason = re.search(rb'^\[finish reason\] (MAX_OUTPUT_LENGTH|EOS)$', stats, re.M)
    if code or not reason or not re.search(rb'^exit=0 timedOut=false\b', stats, re.M):
        raise OSError('Incomplete split-long response')
    metrics = {}
    manifest = re.search(rb'^\[manifest\] tokens=(\d+) rows=(\d+)', stats, re.M)
    load = re.search(rb'^\[load\] build_ms=(\d+\.\d+)', stats, re.M)
    prefill = re.search(rb'^\[llm_diag\] prefill_step_ms=(\d+\.\d+)', stats, re.M)
    decode = re.search(rb'^\[stats\] decode: (\d+) tokens, total (\d+\.\d+) ms', stats, re.M)
    if manifest:
        metrics.update(input_tokens=int(manifest[1]), rows=int(manifest[2]))
    # The long runner's manifest describes the 1024-row base graph.
    wide = re.search(rb'^\[wide\] valid=\d+ width=(\d+) chunks=1\b', stats, re.M)
    if wide and int(wide[1]):
        metrics['rows'] = int(wide[1])
    actual = re.search(rb'^\[pg-input\] tokens=(\d+)', stats, re.M)
    if actual:
        metrics['input_tokens'] = int(actual[1])
    if load:
        metrics['load_ms'] = float(load[1])
    if prefill:
        metrics['prefill_ms'] = float(prefill[1])
    if decode and float(decode[2]) > 0:
        metrics['decode_tps'] = int(decode[1]) * 1000 / float(decode[2])
    return ('length' if reason[1] == b'MAX_OUTPUT_LENGTH' else 'stop'), metrics
