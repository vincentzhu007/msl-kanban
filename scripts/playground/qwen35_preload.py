"""One compiled Qwen3.5 request per lease. A standby runner contains no user text."""
from contextlib import ExitStack
import queue
import re
import subprocess
import sys
import threading
import time
import uuid

from qwen35_split import BIN, BUNDLE, stage_prompt, stream_text, read_report


def blocks(tokens, limit, low_memory=False):
    # Same compact target/draft bounds as the native runner. Web output is capped at 1024.
    if low_memory and tokens < 512:
        # A large output budget can require long KV even for short input.
        # Neither the compact ring nor the primed width-one standby fits.
        return 0 if tokens + limit + 15 <= 1536 else None
    if not low_memory and tokens <= 1024 and tokens + limit + 15 <= 1536:
        return 0
    return (tokens + 1023) // 1024


def load_request(body, model):
    return (isinstance(body, dict) and body.get('model') == model and
            not set(body) - {'model', 'blocks'} and
            type(body.get('blocks', 0)) is int and 0 <= body.get('blocks', 0) <= 8)


class Runner:
    def __init__(self, args, lease, width, prompt=None, generation=None):
        self.width = width
        self.events = queue.Queue()
        self.ready = threading.Event()
        self.finished = threading.Event()
        self.snapshot = {}
        self.log = bytearray()
        self.loading = []
        self.ready_at = None
        self.job = None
        self.lease = lease
        command = f'{args.split_long_runner} {args.model_path} --raw '
        self.low_memory = getattr(args, 'split_low_memory_prefill', False)
        if self.low_memory:
            command += '--low-memory-prefill '
        if not getattr(args, 'split_native_cache', False):
            command += '--mmap-misses '
        launch = subprocess.Popen
        if prompt:
            command += f'--tokens {prompt.limit} --prompt-file {lease.enter_context(stage_prompt(args.device, prompt.prompt))}'
            launch = generation.launch
        else:
            self.job = f'pg-{uuid.uuid4().hex}.job'
            command += f'--playground-wait @/bin/{self.job} {width}'
        self.process = launch(
            [sys.executable, '-m', 'binrunner', '-t', args.device, '-p', args.port,
             'run', '--timeout', '340', command], cwd=args.binrunner,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self._read_output, daemon=True).start()
        threading.Thread(target=self._monitor, daemon=True).start()

    def _read_output(self):
        try:
            stream_text(self.process.stdout, self.events.put)
        finally:
            self.events.put(None)

    def _monitor(self):
        info = {}
        try:
            with self.process.stderr as diagnostic:
                for line in diagnostic:
                    self.log.extend(line)
                    if match := re.match(rb'\[pg-slabs\] bytes=(\d+)', line):
                        info['slab_bytes'] = int(match[1])
                    elif match := re.match(rb'\[prefill\] preload=0 ring_blocks=(\d+) native_slots=(\d+)', line):
                        # A streaming prefill allocates a ring. It never primes a file-backed expert cache.
                        info.update(streaming=True, experts=0, ring_blocks=int(match[1]), native_slots=int(match[2]))
                    elif match := re.match(rb'\[pg-experts\] records=(\d+)', line):
                        info['experts'] = int(match[1])
                    elif match := re.match(rb'\[prime\] bytes=(\d+) missing_before=\d+ missing_after=(\d+)', line):
                        info['prime_bytes'] = int(match[1])
                        info['missing_bytes'] = int(match[2])
                    elif match := re.match(rb'\[pg-memory\] (load|ready|prefill|decode|done) (\d+) (\d+)', line):
                        phase, rss, peak = match.groups()
                        self.snapshot = dict(info, phase=phase.decode(), rss_kib=int(rss), peak_kib=int(peak))
                        if phase == b'load':
                            self.loading.append(self.snapshot['rss_kib'])
                        self.events.put(self.snapshot)
                    elif line.startswith(b'[pg-ready] '):
                        self.ready_at = time.monotonic()
                        self.ready.set()
            self.process.wait()
        finally:
            # Even an abandoned tab or failed upload keeps the lease until native exit.
            try:
                self.lease.close()
            finally:
                self.finished.set()
                self.ready.set()
                self.events.put(None)

    def retire(self, device):
        # No prompt is sent to an incompatible graph. Release its lease before
        # running the ordinary one-shot path with the actual token budget.
        shell = ['hdc', '-t', device, 'shell', '-b', BUNDLE]
        marker = self.job + '.stop'
        result = subprocess.run(shell + [f'cd {BIN} && touch {marker} && echo READY'],
                                capture_output=True, timeout=10, check=True, text=True)
        if result.stdout.strip() != 'READY' or not self.finished.wait(35):
            raise OSError('Timed out retiring the standby runner')
        if b'[pg-retired]' not in self.log:
            subprocess.run(shell + [f'cd {BIN} && rm -f {marker}'],
                           capture_output=True, timeout=10, check=True)

    def status(self):
        self.ready.wait(35)
        sample = self.snapshot
        streaming = sample.get('streaming') and sample.get('ring_blocks') and sample.get('native_slots')
        primed = sample.get('experts') and sample.get('prime_bytes')
        if not self.ready_at or self.finished.is_set() or not (streaming or primed):
            raise OSError('Preload unavailable')
        expires = max(0, int(self.ready_at + 80 - time.monotonic()))
        return {'state': 'ready', 'expires_in': expires, 'memory': self.snapshot, 'loading': self.loading}

    def result(self, emit, observe):
        closed = 0
        while closed < 2:
            event = self.events.get()
            if event is None:
                closed += 1
            elif isinstance(event, dict):
                if observe:
                    observe(event)
            else:
                emit(event)
        reason, metrics = read_report(self.process.returncode, bytes(self.log))
        decoded = re.search(rb'^\[stats\] decode: (\d+) tokens', self.log, re.M)
        # Model only. The client sends a shape hint for the next turn, never text.
        hint = metrics.get('input_tokens', 0) + (int(decoded[1]) if decoded else 0) + 32
        # Prefer compact standby if the next output budget is still unknown.
        width = blocks(hint, 1024, self.low_memory)
        metrics.update(preloaded=bool(self.job), memory=self.snapshot, next_blocks=min(8, width or 0))
        return reason, metrics


class Preloader:
    """The HTTP slot serializes starts and claims. Runner owns the cross-process lease."""
    def __init__(self, args, lease):
        self.args = args
        self.lease = lease
        self.standby = None

    def start(self, *args):
        lease = ExitStack()
        try:
            lease.enter_context(self.lease())
            return Runner(self.args, lease, *args)
        except BaseException:
            lease.close()
            raise

    def load(self, width=0):
        run = self.standby
        if run and not run.finished.is_set() and (
                run.width != width or (run.ready_at and time.monotonic() - run.ready_at >= 79)):
            run.retire(self.args.device)
        if not self.standby or self.standby.finished.is_set():
            self.standby = self.start(width)
        return self.standby

    def complete(self, request, generation, emit, observe=None):
        run, self.standby = self.standby, None
        if run and not run.finished.is_set():
            # Leave a ten-second margin before native idle expiry. Long requests
            # retain the release runner's original shape selection and full context.
            low_memory = getattr(self.args, 'split_low_memory_prefill', False)
            fits = (run.width == blocks(request.tokens, request.limit, low_memory)
                    # Width four uses direct reads. The lower range needs
                    # buffered reads (or preload on a legacy runner).
                    and not (run.width == 4 and request.tokens < 3584)
                    and not (run.width > 4 and request.tokens % 1024 == 0)
                    and (not run.ready_at or time.monotonic() - run.ready_at < 80))
            generation.adopt(run.process)
            if not fits:
                run.retire(self.args.device)
            else:
                payload = str(request.limit).encode() + b'\n' + request.prompt
                with stage_prompt(self.args.device, payload, run.job, lambda: b'[pg-consumed]' in run.log):
                    try:
                        return run.result(emit, observe)
                    except OSError:
                        # Idle expiry can race HDC. Only retry if the runner exited
                        # cleanly without accepting the job or emitting tokens.
                        if run.process.returncode != 0 or b'[pg-input]' in run.log or not run.finished.is_set():
                            raise
        return self.start(None, request, generation).result(emit, observe)
