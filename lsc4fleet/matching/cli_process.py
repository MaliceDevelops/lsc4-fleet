"""Bounded line-oriented stdio for CLI model calls and ACP. The caller owns protocol parsing."""
import atexit, contextlib, json, os, queue, signal, subprocess, threading, time
from lsc4fleet.core import config, runner


# Worker threads are daemons. Give their finally blocks a chance to reap children on normal process exit.
_stopping = threading.Event()
_active = threading.Condition()
_running = set()


@atexit.register
def shutdown():
    _stopping.set()
    with _active:
        _active.wait_for(lambda: not _running, timeout=2)


def check(options):
    if _stopping.is_set() or (options.get('cancel') and options['cancel'].is_set()):
        raise InterruptedError('CLI call cancelled')
    if options.get('end') and time.monotonic() >= options['end']:
        raise TimeoutError('CLI call timed out')
    if options.get('deadline') and time.time() >= options['deadline']:
        raise TimeoutError("the row's time is up")


def limit():
    size = int(os.getenv('LSC4_CLI_MAX_BYTES', '4194304'))
    if size <= 0:
        raise ValueError('LSC4_CLI_MAX_BYTES must be positive')
    return size


def end_tree(p, job):
    if os.name != 'nt':
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
    elif job:
        import ctypes
        kernel = ctypes.WinDLL('kernel32')
        kernel.TerminateJobObject(ctypes.c_void_p(job), 1)
        kernel.CloseHandle(ctypes.c_void_p(job))
    elif p.poll() is None:
        runner.stop_tree(p)
    if p.poll() is None:
        p.kill()
    p.wait()


class Channel:
    """Read both pipes concurrently. Even a blocked stdin writer cannot prevent cancellation."""
    def __init__(self, p, options):
        self.p, self.options = p, options
        self.end = options.get('end', time.monotonic() + options.get('timeout', 1800))
        self.next_file_check = 0
        self.events = queue.Queue(32)
        self.writes = queue.Queue()
        self.done = threading.Event()
        self.stderr = bytearray()
        self.remaining = self.max_bytes = limit()
        self.lines = bytearray()
        self.threads = []
        for target, args in ((self.read, (p.stdout,)), (self.read, (p.stderr,)), (self.write, ())):
            thread = threading.Thread(target=target, args=args, daemon=True)
            thread.start()
            self.threads.append(thread)

    def read(self, pipe):
        try:
            while data := pipe.read1(16384):
                self.post(pipe, data)
        finally:
            self.post(pipe, None)

    def post(self, pipe, data):
        while not self.done.is_set():
            try:
                self.events.put((pipe, data), timeout=.1)
                return
            except queue.Full:
                pass

    def write(self):
        try:
            with self.p.stdin as pipe:
                while (data := self.writes.get()) is not None:
                    payload, sent = data
                    pipe.write(payload)
                    pipe.flush()
                    if sent:
                        sent.set()
        except OSError:   # child exited early, collect its diagnostics
            pass

    def send(self, obj, wait=False):
        sent = threading.Event() if wait else None
        self.writes.put(((json.dumps(obj) + '\n').encode(), sent))
        if sent:
            sent.wait(.1)   # best effort ACP cancellation, even when the child stops reading

    def check(self):
        check(self.options)
        now = time.monotonic()
        if now >= self.next_file_check and (path := self.options.get('reply_path')):
            self.next_file_check = now + .1
            with contextlib.suppress(FileNotFoundError):
                if path.lstat().st_size > self.max_bytes:
                    raise RuntimeError('codex reply exceeded LSC4_CLI_MAX_BYTES')
        if now >= self.end:
            raise TimeoutError('CLI call timed out')

    def output(self):
        closed = 0
        while closed < 2:
            self.check()
            try:
                pipe, data = self.events.get(timeout=.1)
            except queue.Empty:
                continue
            if data is None:
                closed += 1
                continue
            self.remaining -= len(data)
            if self.remaining < 0:
                raise RuntimeError('CLI output exceeded LSC4_CLI_MAX_BYTES')
            if pipe is self.p.stderr:
                self.stderr.extend(data)
                continue
            parts = data.split(b'\n')
            self.lines.extend(parts[0])
            for part in parts[1:]:
                self.check()
                yield self.lines.decode('utf8', 'replace').rstrip('\r')
                self.lines = bytearray(part)
        if self.lines:
            yield self.lines.decode('utf8', 'replace')
        while self.p.poll() is None:
            self.check()
            time.sleep(.05)

    def error(self):
        return self.stderr.decode('utf8', 'replace')

    def close(self):
        self.done.set()
        self.writes.put(None)
        for thread in self.threads:
            thread.join(timeout=1)
        self.p.stdout.close()
        self.p.stderr.close()


@contextlib.contextmanager
def channel(cmd, cwd, env, options):
    check(options)
    limit()
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, creationflags=config.NOWIN, start_new_session=os.name != 'nt')
    io = job = None
    with _active:
        _running.add(p)
    try:
        job = runner.job_of(p)
        io = Channel(p, options)
        yield io
    finally:
        try:
            end_tree(p, job)
            if io:
                io.close()
        finally:
            with _active:
                _running.discard(p)
                _active.notify_all()


def run(cmd, *, input, cwd, env, options, observe):
    with channel(cmd, cwd, env, options) as io:
        io.writes.put((input.encode(), None))
        io.writes.put(None)
        out = bytearray()
        for line in io.output():
            observe(line)
            out.extend(line.encode() + b'\n')
        return subprocess.CompletedProcess(cmd, io.p.returncode, out.decode(), io.error())
