"""Owned work must enter its cleanup scope before a cancellation is delivered."""
import asyncio
import subprocess


class OwnedTask(asyncio.Task):
    def __init__(self, coroutine):
        self.entered = False
        self.cancel_queued = False
        async def run():
            self.entered = True
            return await coroutine
        super().__init__(run(), loop=asyncio.get_running_loop())

    def cancel(self, msg=None):
        if not self.entered and not self.done():
            if not self.cancel_queued:
                self.cancel_queued = True
                # Task's first step was queued by __init__ before this callback.
                self.get_loop().call_soon(super().cancel, msg)
            return True
        return super().cancel(msg)


async def run_program(args, timeout, stderr=subprocess.DEVNULL):
    """A program's exit code, output and errors. A thread starts it: Python stands still until the program has been read
    from disk, and in the event loop that held up every client."""
    process = await asyncio.to_thread(subprocess.Popen, args, stdout=subprocess.PIPE, stderr=stderr)
    try:
        out, err = await asyncio.wait_for(asyncio.to_thread(process.communicate), timeout)
        return process.returncode, out, err
    finally:
        # Also on cancellation: the usage ledger's power reading is cancelled when the server stops.
        if process.poll() is None:
            process.kill()
