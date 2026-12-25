"""Wake-on-LAN and sleep for standalone machines whose registry entry declares power control.

The head shares the machines' LAN, so it sends the magic packets itself; sleep goes
through the machine's helper. Whether either happened is read from the machine's
next helper probes, never assumed.
"""
import asyncio
import socket
import time

from .store import Conflict

WAKE_PORTS = (9, 7)
WAKE_INTERVAL = 5
ACTIVE_DOWNLOADS = ("queued", "downloading", "verifying", "pausing", "cancelling")


def magic_packet(mac):
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16


def send_magic_packets(mac, broadcast, count=3):
    packet = magic_packet(mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        for _ in range(count):
            for port in WAKE_PORTS:
                sock.sendto(packet, (broadcast, port))


class PowerControl:
    def powered(self, machine):
        record = self.s.FLEET.by_id.get(machine)
        if not record or not record.get("power"):
            raise Conflict("This machine has no power control in the machine registry.")
        return record

    def power_state(self, machine):
        """The browser's view of a machine's power: awake, asleep, waking or sleeping, since when, and a note when a
        requested change did not happen. None for machines without power control."""
        if not self.s.FLEET.by_id[machine].get("power"):
            return None
        current = self.s.RT.power.get(machine) or {"state": "awake" if self.s.reachable(machine) else "asleep",
                                                    "since": self.s.RT.standalone.get(machine, {}).get("at") or time.time()}
        return {"control": True, **current}

    async def wake_machine(self, machine):
        record = self.powered(machine)
        task = self.wake_tasks.get(machine)
        if task and not task.done() and self.power_state(machine)["state"] == "waking":
            return {"machine": machine, "power": self.power_state(machine)}
        self.cancel_wake(machine)
        # Nonblocking UDP sends stay on this loop: cancelling a retry must not
        # leave a worker thread sending packets after a subsequent sleep.
        send_magic_packets(record["power"]["mac"], record["power"]["broadcast"])
        if self.power_state(machine)["state"] != "awake":
            current = {"state": "waking", "since": time.time()}
            self.s.RT.power[machine] = current
            self.wake_tasks[machine] = asyncio.create_task(self.repeat_wake(machine, current))
            self.s.probe_soon(machine)
        self.s.DB.audit("deck.machine-wake", machine)
        return {"machine": machine, "power": self.power_state(machine)}

    def cancel_wake(self, machine):
        task = self.wake_tasks.pop(machine, None)
        if task:
            task.cancel()

    async def repeat_wake(self, machine, current):
        """Retry through standby/link settling, including when the browser closes."""
        power = self.powered(machine)["power"]
        deadline = time.monotonic() + self.s.WAKE_LIMIT
        try:
            while not self.closed and self.s.RT.power.get(machine) is current:
                await asyncio.sleep(min(WAKE_INTERVAL, max(0, deadline - time.monotonic())))
                if self.closed or self.s.RT.power.get(machine) is not current:
                    break
                if time.monotonic() >= deadline:
                    self.s.RT.power[machine] = {
                        "state": "asleep", "since": time.time(),
                        "note": "The machine did not answer after the wake packets. Check that it is plugged in and Wake-on-LAN is on.",
                    }
                    break
                try:
                    send_magic_packets(power["mac"], power["broadcast"])
                except OSError:
                    # A transient send failure gets another attempt; the helper
                    # must still confirm wake before the state can say awake.
                    pass
                self.s.probe_soon(machine)
                await self.s.standalone_telemetry()
        finally:
            if self.wake_tasks.get(machine) is asyncio.current_task():
                self.wake_tasks.pop(machine, None)

    async def sleep_machine(self, machine):
        record = self.powered(machine)
        if not self.s.reachable(machine):
            raise Conflict(f"{record['name']} is not answering. It may already be asleep.")
        await self.comfy.refuse(machine)
        if self.s.lane_entries(machine):
            raise Conflict(f"{record['name']} is serving a request or a model operation. Wait for it to finish before putting it to sleep.")
        if any(machine in row["destinations"] and row["status"] in ACTIVE_DOWNLOADS for row in self.db.all("downloads")):
            raise Conflict(f"A download to {record['name']} is running. Pause it before putting the machine to sleep.")
        if job := next(iter(self.jobs.active(machine)), None):
            raise Conflict(f"{record['name']} is working on the job {job['name']}. Wait for it to finish or stop it before putting the machine to sleep.")
        self.cancel_wake(machine)
        # Said before the helper is asked, so that no job starts there in between.
        before, self.s.RT.power[machine] = self.s.RT.power.get(machine), {"state": "sleeping", "since": time.time()}
        try:
            # The helper answers, then sleeps; its connection ends with the machine, so its exit code says nothing.
            await self.machine_helper(machine, "sleep", timeout=12, lenient=True)
        except BaseException:
            if before is None: self.s.RT.power.pop(machine, None)
            else: self.s.RT.power[machine] = before
            raise
        self.s.probe_soon(machine)
        self.s.DB.audit("deck.machine-sleep", machine)
        return {"machine": machine, "power": self.power_state(machine)}
