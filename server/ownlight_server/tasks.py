"""Owned work must enter its cleanup scope before a cancellation is delivered."""
import asyncio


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
