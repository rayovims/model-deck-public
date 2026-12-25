"""What this Mac's GPU draws and how busy and warm it is, with no privileged commands.

mac_memory.py runs this file as a process of its own and reads one JSON line from each source that answers. Power and
use come from counters that run from the Mac's start, so each is a mean between two samples. The last sample is kept
beside this file: the server asks every few seconds, and the mean since it last asked leaves no gap and waits for
nothing."""
import ctypes
import json
import os
import struct
import sys
import time
from pathlib import Path

LAST = Path(__file__).resolve().parent / 'mac_gpu.json'
SHORTEST = 0.25  # Seconds a mean must cover. Without a usable last sample, one call waits this long and measures itself.
LONGEST = 60  # An older sample says nothing about now. The usage ledger drops longer gaps too.
JOULES = {'mJ': 1e-3, 'uJ': 1e-6, 'nJ': 1e-9}
CHANNELS = {'GPU Energy': 'Energy Model', 'GPUPH': 'GPU Stats'}  # IOReport channel -> its group
CORE_FOUNDATION = '/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation'
IOKIT = '/System/Library/Frameworks/IOKit.framework/IOKit'
IOREPORT = '/usr/lib/libIOReport.dylib'
UTF8 = 0x08000100
SMC_CALL = struct.Struct('<I24xIIB3xBBBxI32s')  # key, size, type, attributes, result, status, command, index, bytes
SMC_VALUE, SMC_KEY_AT, SMC_KEY_INFO = 5, 8, 9


def function(library, name, result, *arguments):
    call = getattr(library, name)
    call.restype, call.argtypes = result, arguments
    return call


class IOReport:
    """The GPU's energy counter and its performance-state clock. Nothing is released: the process ends at once."""

    def __init__(self):
        core, report = ctypes.CDLL(CORE_FOUNDATION), ctypes.CDLL(IOREPORT)
        ref, index, integer = ctypes.c_void_p, ctypes.c_long, ctypes.c_int
        self.to_text = function(core, 'CFStringGetCString', ctypes.c_bool, ref, ctypes.c_char_p, index, ctypes.c_uint32)
        self.look_up = function(core, 'CFDictionaryGetValue', ref, ref, ref)
        self.length = function(core, 'CFArrayGetCount', index, ref)
        self.item = function(core, 'CFArrayGetValueAtIndex', ref, ref, index)
        self.group = function(report, 'IOReportChannelGetGroup', ref, ref)
        self.name = function(report, 'IOReportChannelGetChannelName', ref, ref)
        self.unit = function(report, 'IOReportChannelGetUnitLabel', ref, ref)
        self.value = function(report, 'IOReportSimpleGetIntegerValue', ctypes.c_int64, ref, ref)
        self.states = function(report, 'IOReportStateGetCount', integer, ref)
        self.state = function(report, 'IOReportStateGetNameForIndex', ref, ref, integer)
        self.residency = function(report, 'IOReportStateGetResidency', ctypes.c_int64, ref, integer)
        self.sample = function(report, 'IOReportCreateSamples', ref, ref, ref, ref)
        self.key = function(core, 'CFStringCreateWithCString', ref, ref, ctypes.c_char_p, ctypes.c_uint32)(None, b'IOReportChannels', UTF8)
        everything = function(report, 'IOReportCopyAllChannels', ref, ctypes.c_uint64, ctypes.c_uint64)(0, 0)
        # Sampling only these channels takes under a millisecond. Sampling a whole group asks hundreds of drivers.
        wanted = function(core, 'CFArrayCreateMutable', ref, ref, index, ref)(
            None, 0, ctypes.addressof(ctypes.c_char.in_dll(core, 'kCFTypeArrayCallBacks')))
        append = function(core, 'CFArrayAppendValue', None, ref, ref)
        for channel in self.channels(everything):
            group = CHANNELS.get(self.text(self.name(channel)))
            if group and group == self.text(self.group(channel)):
                append(wanted, channel)
        if not self.length(wanted):
            raise LookupError('IOReport lists no GPU counters on this Mac.')
        selection = function(core, 'CFDictionaryCreateMutableCopy', ref, ref, index, ref)(None, 0, everything)
        function(core, 'CFDictionarySetValue', None, ref, ref, ref)(selection, self.key, wanted)
        self.subscribed = ref()
        self.subscription = function(report, 'IOReportCreateSubscription', ref, ref, ref, ctypes.POINTER(ref), ctypes.c_uint64, ref)(
            None, selection, ctypes.byref(self.subscribed), 0, None)
        if not self.subscription:
            raise OSError('IOReport refused the GPU counters.')

    def text(self, string):
        buffer = ctypes.create_string_buffer(256)
        return buffer.value.decode() if string and self.to_text(string, buffer, len(buffer), UTF8) else ''

    def channels(self, report):
        rows = self.look_up(report, self.key) if report else None
        return [self.item(rows, i) for i in range(self.length(rows))] if rows else []

    def read(self):
        """{'GPU Energy': (count, unit), 'GPUPH': {state: ticks}}, with the channels this Mac has."""
        rows = {}
        for channel in self.channels(self.sample(self.subscription, self.subscribed, None)):
            name = self.text(self.name(channel))
            if name == 'GPUPH':
                rows[name] = {self.text(self.state(channel, i)): self.residency(channel, i) for i in range(self.states(channel))}
            else:
                rows[name] = (self.value(channel, None), self.text(self.unit(channel)).strip())
        return rows


def sample(report):
    """The joules the GPU used and the clock ticks it ran, both since the Mac started, and when that was read."""
    rows = report.read()
    now = {'at': time.monotonic()}
    count, unit = rows.get('GPU Energy', (-1, ''))
    if count >= 0 and unit in JOULES:  # A counter IOReport cannot read answers with the lowest integer.
        now['joules'] = count * JOULES[unit]
    states = rows.get('GPUPH', {})
    if 'OFF' in states:
        now['ticks'] = sum(states.values())
        now['running'] = now['ticks'] - states['OFF']
    return now


def last_sample(now):
    """The sample the last call kept, or this one when that cannot start a mean: too old, from before a restart, or
    not the same counters."""
    try:
        last = json.loads(LAST.read_text())
        usable = last.keys() == now.keys() and all(last[key] <= now[key] for key in now) and now['at'] - last['at'] <= LONGEST
    except (OSError, ValueError, TypeError, AttributeError):
        return now
    return last if usable else now


def keep(now):
    """Replace the kept sample in one step: calls overlap, and none may read half a file."""
    pending = LAST.with_suffix(f'.{os.getpid()}')
    pending.write_text(json.dumps(now))
    os.replace(pending, LAST)


def means(last, now):
    spent = {key: now[key] - last[key] for key in now if key in last}
    joules, ticks, running, values = spent.get('joules', -1), spent.get('ticks', 0), spent.get('running', 0), {}
    # On macOS 27 other counters of this group, those of each die, stand still for ordinary programs. A GPU that ran
    # and used nothing is such a counter, not 0 W.
    if joules > 0 or joules == 0 and not running:
        values['powerWatts'] = round(joules / spent['at'], 1)
    if ticks > 0 and 0 <= running <= ticks:
        values['gpuUtilization'] = round(100 * running / ticks, 1)
    return values


def power_and_use():
    report = IOReport()
    now = sample(report)
    last = last_sample(now)
    wait = SHORTEST - (now['at'] - last['at'])
    if wait > 0:
        time.sleep(wait)
        now = sample(report)
    try:
        keep(now)
    except OSError as exc:
        print(f'The sample was not kept, so the next call measures itself: {exc}', file=sys.stderr)
    return means(last, now)


def code(name):
    return int.from_bytes(name, 'big')


def temperature():
    """The mean of the GPU's sensors, the system controller's keys that start with Tg. Ownlight reads the same mean."""
    kit = ctypes.CDLL(IOKIT)
    port = ctypes.c_uint32
    matching = function(kit, 'IOServiceMatching', ctypes.c_void_p, ctypes.c_char_p)(b'AppleSMCKeysEndpoint')
    service = function(kit, 'IOServiceGetMatchingService', port, port, ctypes.c_void_p)(0, matching)
    connection, this_process = port(), port.in_dll(ctypes.CDLL(None), 'mach_task_self_')
    if not service or function(kit, 'IOServiceOpen', ctypes.c_int, port, port, port, ctypes.POINTER(port))(
            service, this_process, 0, ctypes.byref(connection)):
        raise OSError('The system controller did not open.')
    call = function(kit, 'IOConnectCallStructMethod', ctypes.c_int, port, port, ctypes.c_char_p, ctypes.c_size_t,
                    ctypes.c_char_p, ctypes.POINTER(ctypes.c_size_t))

    def ask(command, key=0, size=0, kind=0, index=0):
        answer, length = ctypes.create_string_buffer(SMC_CALL.size), ctypes.c_size_t(SMC_CALL.size)
        failed = call(connection, 2, SMC_CALL.pack(key, size, kind, 0, 0, 0, command, index, b''), SMC_CALL.size, answer, ctypes.byref(length))
        key, size, kind, _, refused, _, _, _, data = SMC_CALL.unpack(answer.raw)
        if failed or refused:
            raise LookupError(f'The system controller did not answer command {command}.')
        return key, size, kind, data

    def value(key):
        _, size, kind, _ = ask(SMC_KEY_INFO, key)  # The answer with the value leaves its own size at 0.
        return kind, ask(SMC_VALUE, key, size, kind)[3][:size]

    degrees = []
    for index in range(int.from_bytes(value(code(b'#KEY'))[1], 'big')):
        try:
            key = ask(SMC_KEY_AT, index=index)[0]
            kind, data = value(key) if key >> 16 == code(b'Tg') else (None, b'')
        except LookupError:
            continue  # One sensor that refuses does not cost the others.
        if kind == code(b'flt '):
            degrees.append(struct.unpack('<f', data)[0])
    degrees = [d for d in degrees if 0 < d <= 150]
    if not degrees:
        raise LookupError('The system controller lists no GPU sensor.')
    return {'temperature': round(sum(degrees) / len(degrees), 1)}


def main():
    for reading in (power_and_use, temperature):
        try:
            print(json.dumps(reading()), flush=True)
        except Exception as exc:  # Each source stands alone: whatever stops one leaves the other's reading.
            print(f'{reading.__name__}: {type(exc).__name__}: {exc}', file=sys.stderr)


if __name__ == '__main__':
    main()
