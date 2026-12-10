"""Bounded persistent CellSearch protocol; each instance owns one USB receiver."""
import os
import select
import subprocess
import tempfile
import time


class SessionError(RuntimeError):
    pass


class ScannerSession:
    def __init__(self, command, env, stop=None):
        self.stop = stop
        self.buffer = b''
        self.ready = False
        self.stderr = tempfile.TemporaryFile()
        try:
            self.child = subprocess.Popen(command, env=dict(env, RTL_CAL_SERVER='1'),
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=self.stderr, bufsize=0)
        except BaseException:
            self.stderr.close()
            raise

    def _line(self, deadline):
        while b'\n' not in self.buffer:
            if self.stop is not None and self.stop.is_set():
                raise SessionError('Shutdown requested')
            remaining=deadline-time.monotonic()
            if remaining<=0:
                raise SessionError('Persistent scanner request timed out')
            readable,_,_=select.select([self.child.stdout],[],[],min(.2,remaining))
            if not readable:
                continue
            chunk=os.read(self.child.stdout.fileno(),65536)
            if not chunk:
                self.stderr.seek(0)
                error=self.stderr.read().decode(errors='replace')[-1500:]
                raise SessionError('Persistent scanner exited unexpectedly: '+error)
            self.buffer+=chunk
            if len(self.buffer)>2*1024*1024:
                raise SessionError('Persistent scanner response exceeded limit')
        raw,self.buffer=self.buffer.split(b'\n',1)
        return raw.decode(errors='strict')

    def request(self, frequency, correction, uncertainty, timeout):
        deadline=time.monotonic()+timeout
        try:
            if not self.ready:
                while self._line(deadline)!='RTL_CAL_READY 1':
                    pass
                self.ready=True
            self.child.stdin.write(f'{frequency} {correction} {uncertainty}\n'.encode())
            self.child.stdin.flush()
            rows=[]
            while True:
                line=self._line(deadline)
                if line=='RTL_CAL_DONE 1':
                    break
                if line.startswith('RTL_CAL_CELL '):
                    rows.append(line)
            # stderr is diagnostic only, not an unbounded pipe or memory buffer.
            self.stderr.seek(0)
            self.stderr.truncate()
            return '\n'.join(rows)
        except (OSError,UnicodeError,SessionError) as e:
            self.close(graceful=False)
            raise SessionError(str(e)) from e

    def close(self, graceful=True):
        child=getattr(self,'child',None)
        if child is not None:
            if graceful and child.poll() is None:
                child.stdin.close()
                try:
                    child.wait(timeout=.25)
                except subprocess.TimeoutExpired:
                    pass
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            for stream in (child.stdin,child.stdout):
                if stream:
                    stream.close()
            self.child=None
        self.stderr.close()
