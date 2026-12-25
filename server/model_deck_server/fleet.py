"""The machines Model Deck drives, read from the configuration file when the server starts.

Profiles, copies and downloads store machine ids, so an id never changes once
it is used.
"""
import math
import re
import subprocess
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from .names import FOLDER, OLD_FOLDER

IDENT = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
SSH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*$")
# Interpreter and home paths reach a remote shell through ssh, so shell syntax is never allowed in them.
PATH = re.compile(r"^/[A-Za-z0-9._/+-]*$")
# A Windows path is written with forward slashes, which PowerShell and Python both take, and without spaces.
WINDOWS_PATH = re.compile(r"^[A-Za-z]:(/[A-Za-z0-9._+-]+)+$")
MAC_ADDRESS = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
IPV4 = re.compile(r"^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$")
RESERVED = {"both"}
LABELS = {"name": 100, "label": 40}
HEAD_KEYS = {"llamaServer", "llamaSwap", "vllmImage", "ollamaUrl", "storageHome"}
MACHINE_KEYS = {"id", "name", "label", "kind", "role", "ssh", "swapUrl", "python", "home", "models", "power", "memory", "mlxServe", "folder"} | HEAD_KEYS
GROUP_KEYS = {"id", "name", "label", "members"}
REMOTE = ("ssh", "python", "home")
HEAD_KINDS = ("dgx-spark", "linux-pc")
STANDALONE_KINDS = ("mac-studio", "windows-pc", "linux-pc")
# NVIDIA machines run the same helper and transfer worker, can run NInfer, and can sleep and wake.
NVIDIA_KINDS = ("windows-pc", "linux-pc")
ROLE_KEYS = {"head": (), "partner": ("ssh",), "standalone": REMOTE}
WHY = {"head": "the server runs on the head itself",
       "partner": "a partner only runs the head's pair runtimes and has no llama-swap of its own"}
SWAP_KEYS = {"binary", "config", "profilesDir", "unit"}
UNIT = re.compile(r"^[A-Za-z0-9@._-]{1,120}\.service$")
IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")
# A DGX Spark shows 121 GiB of its 128 GB to Linux; a smaller head takes the same shares of what it has. A profile may
# take the budget, a single-Spark download may hold the weights maximum, a profile without an estimate is assumed to
# need the default, and an unload has settled once the idle minimum is available again.
HEAD_MEMORY = {"totalGiB": 121, "budgetGiB": 112, "weightsMaxGiB": 105, "defaultModelGiB": 90, "idleMinAvailableGiB": 96}
# A Mac Studio profile's estimate is capped at this budget of its unified memory.
STANDALONE_MEMORY = {"mac-studio": {"budgetGiB": 240}, "windows-pc": {}, "linux-pc": {}}
# What each kind of standalone machine runs.
ENGINES = {"mac-studio": ["mlx", "llama.cpp"], "windows-pc": ["llama.cpp"], "linux-pc": ["llama.cpp"]}


class RegistryError(ValueError):
    pass


class Fleet:
    def __init__(self, machines, groups, source):
        self.machines, self.groups, self.source = machines, groups, source
        self.by_id = {m["id"]: m for m in machines}
        self.head = self.by_id["head"]
        self.standalone = [m for m in machines if m["role"] == "standalone"]
        # The one group is the head and the partner its two-Spark runtimes use. Further partners share the head's lane
        # and store copies, and only launchers that name them run on them.
        self.pair = groups[0] if groups else None
        self.partners = [m for m in machines if m["role"] == "partner"]
        self.partner = next((m for m in self.partners if self.group_of(m["id"])), None)
        # A model across N Sparks takes the first N of these.
        self.sparks = [self.head, *sorted(self.partners, key=lambda m: m is not self.partner)]

    def group_of(self, ident):
        return self.pair["id"] if self.pair and ident in self.pair["members"] else None

    def machines_of(self, profile):
        """The machines a model runs on, its own first; none when the registry lost its machine."""
        machine = self.by_id.get(profile.get("machine", "head"))
        if machine is None: return []
        return [machine] if machine["role"] == "standalone" else self.sparks[:profile.get("nodes", 1)]

    def place(self, profile):
        """Where a model runs, in words: its machine, the pair, or how many Sparks."""
        machines = self.machines_of(profile)
        if len(machines) < 2: return machines[0]["name"] if machines else profile["machine"]
        return self.pair["name"] if len(machines) == 2 else f"{len(machines)} DGX Sparks"

    def too_many(self, profile):
        """Why a model that names more Sparks than this fleet has can't run, or None."""
        nodes = profile.get("nodes", 1)
        if nodes <= len(self.sparks) or self.by_id.get(profile.get("machine", "head"), self.head)["role"] == "standalone": return None
        return (f"This model runs across {nodes} DGX Sparks, and Model Deck knows {len(self.sparks)}. "
                "Add the others to the machine registry, or choose another model.")


def helper(machine):
    """The helper script the head runs over SSH: beside the login folder on a Mac, an absolute path on an NVIDIA PC."""
    if machine["kind"] in NVIDIA_KINDS:
        return machine["home"] + "/" + machine["folder"] + "/deck_pc.py"
    return machine["folder"] + "/deck_mac.py"


def worker(machine):
    """The transfer worker on another machine, found the same way; a partner keeps it beside its login folder."""
    if machine["kind"] in NVIDIA_KINDS:
        return machine["home"] + "/" + machine["folder"] + "/deck_transfer.py"
    return machine["folder"] + "/deck_transfer.py"


def runner(machine):
    """The job runner, beside the machine's other helpers. The server installs it there itself (jobs.py)."""
    return worker(machine).rsplit("/", 1)[0] + "/deck_jobs.py"


def text(row, where):
    for key, limit in LABELS.items():
        value = row.get(key)
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
            raise RegistryError(f"{where}.{key} must be text of 1 to {limit} characters.")


def identity(row, where, keys):
    if not isinstance(row, dict):
        raise RegistryError(f"{where} must be an object.")
    ident = row.get("id")
    if not isinstance(ident, str) or not IDENT.fullmatch(ident):
        raise RegistryError(f"{where}.id must be 2 to 32 lowercase letters, digits or hyphens, starting with a letter or digit.")
    where = f"{where} ({ident})"
    unknown = sorted(set(row) - keys)
    if unknown:
        raise RegistryError(f"{where} has unknown key {unknown[0]!r}.")
    if ident in RESERVED:
        raise RegistryError(f"{where}.id {ident!r} is reserved for downloads to the Spark pair.")
    text(row, where)
    return ident, where


def swap_url(value, field):
    try:
        parts = urlsplit(value) if isinstance(value, str) else None
        port = parts.port if parts else None
    except ValueError:
        parts = port = None
    if (not parts or parts.scheme not in ("http", "https") or not parts.hostname or port is None or parts.username
            or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise RegistryError(f"{field} must be http:// or https:// with a host and a port and nothing after them, such as http://192.0.2.21:9293.")
    return value.rstrip("/")


def absolute(value, field):
    if not isinstance(value, str) or not PATH.fullmatch(value) or ".." in PurePosixPath(value).parts:
        raise RegistryError(f"{field} must be an absolute path of letters, digits, '.', '_', '+', '-' and '/', without '..'.")
    return value.rstrip("/") or "/"


def windows_path(value, field):
    if not isinstance(value, str) or not WINDOWS_PATH.fullmatch(value) or ".." in value.split("/"):
        raise RegistryError(f"{field} must be an absolute Windows path written with forward slashes and no spaces, such as C:/Users/owner/model-deck.")
    return value


def mlx_serve(value, field):
    """An optional native MLX server; Python remains the interpreter for the Mac helpers."""
    if not isinstance(value, dict) or "binary" not in value or set(value) - {"binary", "mtp"}:
        raise RegistryError(f"{field} must be an object with binary and, optionally, mtp.")
    if type(value.get("mtp", False)) is not bool:
        raise RegistryError(f"{field}.mtp must be true or false.")
    return {"binary": absolute(value["binary"], field + ".binary"), "mtp": value.get("mtp", False)}


def power(value, field):
    """Wake-on-LAN needs the adapter's MAC address; the packets go to the LAN's broadcast address."""
    if not isinstance(value, dict) or "mac" not in value or set(value) - {"mac", "broadcast"}:
        raise RegistryError(f"{field} must be an object with mac and, optionally, broadcast.")
    mac = value["mac"].lower().replace("-", ":") if isinstance(value["mac"], str) else ""
    if not MAC_ADDRESS.fullmatch(mac):
        raise RegistryError(f"{field}.mac must be the network adapter's MAC address, six hex pairs such as 00:00:5e:00:53:01.")
    broadcast = value.get("broadcast", "255.255.255.255")
    if not isinstance(broadcast, str) or not IPV4.fullmatch(broadcast):
        raise RegistryError(f"{field}.broadcast must be an IPv4 broadcast address such as 192.0.2.255.")
    return {"mac": mac, "broadcast": broadcast}


def memory(value, field, defaults):
    """Memory figures in GiB; only the ones this kind of machine uses may be set, and the rest keep their defaults."""
    if value is None:
        return dict(defaults)
    if not isinstance(value, dict) or set(value) - set(defaults):
        allowed = ", ".join(sorted(defaults)) or "nothing"
        raise RegistryError(f"{field} must be an object with {allowed}.")
    for key, number in value.items():
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number) or not 0 < number <= 65536:
            raise RegistryError(f"{field}.{key} must be a positive number of GiB.")
    return {**defaults, **value}


def graphics_memory():
    """GiB free and installed across this computer's NVIDIA cards; llama.cpp spreads a model over all of them."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=8, check=True).stdout
        cards = [[int(value) / 1024 for value in line.split(",")] for line in out.splitlines()]
        return (sum(free for free, _ in cards), sum(total for _, total in cards)) if cards else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None  # A Spark prints [N/A]: its models live in the memory Linux reports.


def model_memory(kind):
    """GiB free and installed where the head's models run, or None where neither can be read."""
    if kind == "linux-pc":
        return graphics_memory()
    try:
        with open("/proc/meminfo") as lines:
            found = {name: int(value.split()[0]) / 1048576 for name, value in (line.split(":", 1) for line in lines)}
        return found["MemAvailable"], found["MemTotal"]
    except (OSError, KeyError):
        return None


def head_memory(row, where, kind):
    reading = model_memory(kind)
    if reading is None and kind == "linux-pc":
        raise RegistryError(f"{where[:-len('.memory')]}: nvidia-smi reports no graphics memory. A linux-pc head needs an NVIDIA card and its driver.")
    installed = reading and reading[1]
    share = min(1, installed / HEAD_MEMORY["totalGiB"]) if installed else 1
    record = memory(row, where, {key: math.floor(value * share) for key, value in HEAD_MEMORY.items()})
    if installed and record["idleMinAvailableGiB"] >= installed:
        raise RegistryError(f"{where}.idleMinAvailableGiB is {record['idleMinAvailableGiB']:g}, and this computer has {installed:.0f} GiB. "
                            "Set it to the memory that is free when no model is loaded, or remove it to use the default.")
    return record


def head_runtime(row, where, home, folder, kind):
    """Where the head keeps its runtimes and models; every path defaults to the layout under the service user's home."""
    swap = row.get("llamaSwap", {})
    if not isinstance(swap, dict) or set(swap) - SWAP_KEYS:
        raise RegistryError(f"{where}.llamaSwap must be an object with binary, config, profilesDir and unit.")
    record = {"swapUrl": swap_url(row.get("swapUrl", "http://127.0.0.1:9293"), where + ".swapUrl"),
              "models": absolute(row.get("models", home + "/models/" + folder), where + ".models"),
              "llamaServer": absolute(row.get("llamaServer", home + "/llama.cpp/build/bin/llama-server"), where + ".llamaServer"),
              "storageHome": absolute(row.get("storageHome", home), where + ".storageHome"),
              "llamaSwap": {"binary": absolute(swap.get("binary", home + "/llama-swap/llama-swap"), where + ".llamaSwap.binary"),
                            "config": absolute(swap.get("config", home + "/llama-swap/config.yaml"), where + ".llamaSwap.config"),
                            "profilesDir": absolute(swap.get("profilesDir", home + "/" + folder + "/profiles"), where + ".llamaSwap.profilesDir"),
                            "unit": swap.get("unit", "llama-swap.service")},
              "vllmImage": row.get("vllmImage"),
              "ollamaUrl": row.get("ollamaUrl"),
              "memory": head_memory(row.get("memory"), where + ".memory", kind)}
    if not isinstance(record["llamaSwap"]["unit"], str) or not UNIT.fullmatch(record["llamaSwap"]["unit"]):
        raise RegistryError(f"{where}.llamaSwap.unit must be a systemd user unit name such as llama-swap.service.")
    if record["vllmImage"] is not None and (not isinstance(record["vllmImage"], str) or not IMAGE.fullmatch(record["vllmImage"])):
        raise RegistryError(f"{where}.vllmImage must be a container image reference, ideally pinned by digest, or null to turn vLLM off.")
    if record["ollamaUrl"] is not None:
        record["ollamaUrl"] = swap_url(record["ollamaUrl"], where + ".ollamaUrl")
    return record


def machine(row, where, home):
    ident, where = identity(row, where, MACHINE_KEYS)
    kind, role = row.get("kind"), row.get("role")
    if kind not in ("dgx-spark", *STANDALONE_KINDS):
        raise RegistryError(f"{where}.kind must be dgx-spark, mac-studio, windows-pc or linux-pc.")
    if role not in ROLE_KEYS:
        raise RegistryError(f"{where}.role must be head, partner or standalone.")
    if (role == "head") != (ident == "head") or role == "head" and kind not in HEAD_KINDS:
        raise RegistryError(f"{where}: the head is the one machine with id head and role head, and it is a dgx-spark or a linux-pc.")
    if role == "partner" and kind != "dgx-spark":
        raise RegistryError(f"{where}.kind: a partner must be a dgx-spark.")
    if role == "standalone" and kind not in STANDALONE_KINDS:
        raise RegistryError(f"{where}.kind: only a mac-studio, a windows-pc or a linux-pc can be standalone.")
    if "mlxServe" in row and (kind != "mac-studio" or role != "standalone"):
        raise RegistryError(f"{where}.mlxServe is only set on a standalone mac-studio.")
    for key in REMOTE:
        if key in row and key not in ROLE_KEYS[role]:
            raise RegistryError(f"{where}.{key} is not allowed: {WHY[role]}.")
        if key not in row and key in ROLE_KEYS[role]:
            raise RegistryError(f"{where}.{key} is required for a {role} machine.")
    for key in ("power",):
        if key in row and role != "standalone":
            raise RegistryError(f"{where}.{key} is not allowed: {WHY[role]}.")
    for key in sorted(HEAD_KEYS):
        if key in row and role != "head":
            raise RegistryError(f"{where}.{key} is only set on the head, which runs the server.")
    for key in ("swapUrl", "models", "memory"):
        if key in row and role == "partner":
            raise RegistryError(f"{where}.{key} is not allowed: {WHY[role]}.")
    if role == "standalone" and "swapUrl" not in row:
        raise RegistryError(f"{where}.swapUrl is required for a standalone machine.")
    # The folder under the login folder that holds this machine's helpers and profiles.
    folder = row.get("folder", FOLDER)
    if folder not in (FOLDER, OLD_FOLDER):
        raise RegistryError(f"{where}.folder must be {FOLDER}, or {OLD_FOLDER} on a machine set up under the old name.")
    record = {**{k: row[k] for k in ("id", "name", "label", "kind", "role")}, "folder": folder}
    if role == "head":
        return {**record, **head_runtime(row, where, home, record["folder"], kind)}
    if not isinstance(row["ssh"], str) or not SSH.fullmatch(row["ssh"]):
        raise RegistryError(f"{where}.ssh must look like user@host.")
    record["ssh"] = row["ssh"]
    if role == "partner":
        return record
    path = windows_path if kind == "windows-pc" else absolute
    record["swapUrl"] = swap_url(row["swapUrl"], where + ".swapUrl")
    record["python"] = path(row["python"], where + ".python")
    record["home"] = path(row["home"], where + ".home")
    record["models"] = path(row["models"], where + ".models") if "models" in row else record["home"] + "/models/" + record["folder"]
    if "mlxServe" in row:
        record["mlxServe"] = mlx_serve(row["mlxServe"], where + ".mlxServe")
    if "power" in row:
        if kind not in NVIDIA_KINDS:
            raise RegistryError(f"{where}.power is not allowed: only a windows-pc or linux-pc helper can put its machine to sleep.")
        record["power"] = power(row["power"], where + ".power")
    record["memory"] = memory(row.get("memory"), where + ".memory", STANDALONE_MEMORY[kind])
    return record


def parse(document, home):
    """The fleet from the configuration's machines and groups. home is the service user's home folder, which the
    head's runtime paths default to."""
    rows, group_rows = document.get("machines"), document.get("groups", [])
    if not isinstance(rows, list) or not rows:
        raise RegistryError("machines must be a non-empty list.")
    if not isinstance(group_rows, list):
        raise RegistryError("groups must be a list.")
    machines, ids, swaps = [], set(), {}
    for index, row in enumerate(rows):
        record = machine(row, f"machines[{index}]", home)
        where = f"machines[{index}] ({record['id']})"
        if record["id"] in ids:
            raise RegistryError(f"{where}.id is used twice.")
        ids.add(record["id"])
        if record.get("swapUrl") in swaps:
            raise RegistryError(f"{where}.swapUrl is already the llama-swap of {swaps[record['swapUrl']]}.")
        if "swapUrl" in record:
            swaps[record["swapUrl"]] = record["id"]
        machines.append(record)
    if not any(m["role"] == "head" for m in machines):
        raise RegistryError("machines needs exactly one head: id head, role head, kind dgx-spark or linux-pc.")
    partners = [m["id"] for m in machines if m["role"] == "partner"]
    kinds = {m["id"]: m["kind"] for m in machines}
    groups, grouped = [], {}
    for index, row in enumerate(group_rows):
        ident, where = identity(row, f"groups[{index}]", GROUP_KEYS)
        if ident in ids:
            raise RegistryError(f"{where}.id is already a machine or group id.")
        ids.add(ident)
        members = row.get("members")
        if not isinstance(members, list) or len(members) < 2 or not all(isinstance(m, str) for m in members) or len(set(members)) != len(members):
            raise RegistryError(f"{where}.members must list at least two different machine ids.")
        for member in members:
            if member not in kinds:
                raise RegistryError(f"{where}.members names {member!r}, which is not a machine.")
            if kinds[member] != "dgx-spark":
                raise RegistryError(f"{where}.members: only DGX Sparks form a group, and {member} is a {kinds[member]}.")
            if member in grouped:
                raise RegistryError(f"{where}.members: {member} is already in {grouped[member]}.")
            grouped[member] = ident
        groups.append({"id": ident, "name": row["name"], "label": row["label"], "members": list(members)})
    if partners and not groups:
        raise RegistryError(f"groups needs the pair: a group whose members are head and {partners[0]}.")
    if len(groups) > 1 or groups and (len(groups[0]["members"]) != 2 or "head" not in grouped):
        raise RegistryError("groups must hold one pair: head and the partner its two-Spark runtimes use. Other partners stay outside it.")
    return Fleet(machines, groups, "file")
