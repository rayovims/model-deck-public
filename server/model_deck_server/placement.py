"""Which machine takes a job, and why a job waits.

Pure decisions over plain facts: jobs.py gathers what each machine has and does, and this module picks. Every refusal
is a sentence for the owner, which the queue shows beside the waiting job.
"""
RESERVE_GIB = 20  # Left free on every disk a job's files are copied to.
CARD_SPARE_GIB = 1  # Left free on a card beside a job's own need: other programs draw on it too.
RAM_SPARE_GIB = 4
BLENDER_CARD_GIB = 6  # What a render is taken to need on the card when its job does not say.
QUIET_SECONDS = 120  # A model that answered this recently is not unloaded: whoever asked may ask again.
SYSTEMS = {"mac-studio": "mac", "windows-pc": "windows", "linux-pc": "linux", "dgx-spark": "linux"}
SYSTEM_NAMES = {"mac": "macOS", "windows": "Windows", "linux": "Linux"}
CARD_NAMES = {"nvidia": "NVIDIA", "apple": "Apple"}
PROGRAM_NAMES = {"blender": "Blender", "node": "Node.js", "python": "Python"}

# LATER ends by itself once a job, a model or another program is done; BLOCKED may last, so nothing is kept free for it.
NEVER, BLOCKED, LATER, WAKE, BESIDE, UNLOAD = "never", "blocked", "later", "wake", "beside", "unload"


def slot(job):
    return "processor" if job["needs"]["card"] == "none" else "graphics"


def card_need(job):
    return job["needs"]["cardMemoryGiB"] or (BLENDER_CARD_GIB if job["kind"] == "blender" else 1)


def room(job, card):
    """What must be free on a card for the job. A Mac's card draws on the memory the whole job runs in."""
    need = card_need(job) + CARD_SPARE_GIB
    return max(need, job["needs"]["memoryGiB"] + RAM_SPARE_GIB) if card == "apple" and job["needs"]["memoryGiB"] else need


def gib(value):
    return f"{value:.0f} GiB" if value >= 10 or value == int(value) else f"{value:.1f} GiB"


def programs(job):
    wanted = list(job["needs"]["programs"])
    return wanted if job["kind"] != "blender" or "blender" in wanted else ["blender", *wanted]


def verdict(job, m):
    """What this machine can do for the job now, and why when it cannot take it."""
    needs, name = job["needs"], m["label"]
    if needs["machine"] and needs["machine"] != m["id"]:
        return NEVER, ""
    if not m["enabled"]:
        return NEVER, f"{name} is switched off for jobs."
    if needs["system"] and needs["system"] != m["system"]:
        return NEVER, f"{name} runs {SYSTEM_NAMES[m['system']]}."
    if job["kind"] == "command" and m["system"] == "windows" and not needs["system"] and not needs["machine"]:
        return NEVER, f"{name} runs Windows, and this command does not say it is for Windows."
    graphics = slot(job) == "graphics"
    if graphics and (not m["card"] or needs["card"] not in ("any", m["card"])):
        return NEVER, f"{name} has no {CARD_NAMES.get(needs['card'], 'graphics')} card."
    if graphics and m["cardTotal"] and card_need(job) + CARD_SPARE_GIB > m["cardTotal"]:
        return NEVER, f"{name}'s card has {gib(m['cardTotal'])}, and this job needs {gib(card_need(job))} and {CARD_SPARE_GIB} GiB to spare."
    if needs["memoryGiB"] and m["ramTotal"] and needs["memoryGiB"] + RAM_SPARE_GIB > m["ramTotal"]:
        return NEVER, f"{name} has {gib(m['ramTotal'])} of memory, and this job needs {gib(needs['memoryGiB'])} and {RAM_SPARE_GIB} GiB to spare."
    size = job["files"]["bytes"] / 1024**3
    if m["diskTotal"] and size + RESERVE_GIB > m["diskTotal"]:
        return NEVER, f"{name}'s disk has {gib(m['diskTotal'])}, and this job's files need {gib(size)} and {RESERVE_GIB} GiB to spare."
    if m["id"] in job.get("refused", {}):
        return NEVER, job["refused"][m["id"]]
    absent = [p for p in programs(job) if m["programs"] is not None and p.lower() not in m["programs"]]
    missing = next((p for p in absent if p.lower() in m["sought"]), None)
    if missing:
        return NEVER, f"{name} has no {PROGRAM_NAMES.get(missing.lower(), missing)}."
    if m["recovering"]:
        return BLOCKED, f"{name} is recovering from a failed model operation."
    until, words = job.get("excluded", {}).get(m["id"], (0, ""))
    if until > m["now"]:
        return BLOCKED, words
    if not m["online"]:
        if m["power"] == "waking":
            return LATER, f"{name} is waking."
        return (WAKE, "") if m["power"] == "asleep" else (BLOCKED, f"{name} is not answering.")
    if m["power"] == "asleep":
        return BLOCKED, f"{name} is going to sleep."
    if m["personal"] and not needs["machine"]:
        return BLOCKED, f"{name} is awake, so somebody may be using it."
    if m["programs"] is None or absent:
        return BLOCKED, m["problem"] or f"{name} is being checked for its programs."
    if m["diskFree"] is not None and m["diskFree"] < size + RESERVE_GIB:
        return BLOCKED, f"{name} has only {gib(m['diskFree'])} of disk free."
    running = m["busy"][slot(job)]
    if running:
        return LATER, f"{name} is running {running}."
    frees = graphics and m["card"] == "apple" and m["models"] and not any(m["busy"].values())  # What fills it can be unloaded.
    if m["ramFree"] is not None and needs["memoryGiB"] and m["ramFree"] < needs["memoryGiB"] + RAM_SPARE_GIB and not frees:
        return (LATER if any(m["busy"].values()) else BLOCKED), f"{name} has {gib(m['ramFree'])} of memory free, and this job needs {gib(needs['memoryGiB'])}."
    if not graphics:
        return BESIDE, ""
    if m["other"]:
        return LATER, m["other"]
    if m["changing"]:
        return LATER, f"{name} is loading or unloading a model."
    need = room(job, m["card"])
    if m["cardFree"] is None:
        return BLOCKED, f"{name} did not report its card's memory."
    if m["cardFree"] >= need:
        return BESIDE, ""
    if not m["models"]:
        return BLOCKED, f"{name}'s card has {gib(m['cardFree'])} free, and this job needs {gib(card_need(job))}."
    loaded = " and ".join(m["models"])
    if not m["unload"]:
        return BLOCKED, f"{loaded} fills {name}, and its models are not unloaded for jobs."
    if m["answering"]:  # In steady use for hours, perhaps.
        return BLOCKED, f"{loaded} is answering on {name}."
    if m["quiet"] < QUIET_SECONDS:
        return LATER, f"{loaded} on {name} answered less than two minutes ago."
    return UNLOAD, ""


def by_choice(job, machines):
    """The machines in the order to try them: the owner's order for the card, the most idle processor for the rest."""
    if slot(job) == "graphics":
        return machines
    return sorted(machines, key=lambda m: -(m["cores"] or 0) * (1 - (m["load"] or 0) / 100))


def why(job, verdicts):
    """One short reason a waiting job can show: what may free up first, else what no machine has."""
    named = [text for _, text in verdicts if text]
    soon = [text for wanted in (LATER, BLOCKED) for kind, text in verdicts if kind == wanted and text]
    if soon:
        return " ".join(soon[:2])
    off = [text for text in named if text.endswith("switched off for jobs.")]
    rest = [text for text in named if text not in off]
    if rest:
        return " ".join(rest[:3])
    return off[0] if len(off) == 1 else "Every machine is switched off for jobs." if off else "No machine can run this job."


def choose(waiting, machines):
    """Walk the queue once. Returns the jobs to start as (job, machine id, how), the machines to wake as (job, machine
    id), and each job's reason to wait. A job that only one machine could ever run keeps that machine's place while it
    waits for something that ends, so later jobs that fit sooner never hold it off for good."""
    start, wake, reasons, kept = [], [], {}, set()
    for job in waiting:
        place, verdicts = slot(job), []
        for m in by_choice(job, machines):
            kind, text = verdict(job, m)
            if kind in (BESIDE, UNLOAD, WAKE) and (m["id"], place) in kept:
                kind, text = LATER, f"{m['label']} is kept for a job ahead of this one."
            verdicts.append((kind, text, m))
        found = next((v for v in verdicts if v[0] in (BESIDE, UNLOAD)), None)
        if found:
            kind, _, m = found
            start.append((job, m["id"], kind))
            m["busy"][place] = job["name"]
            if place == "graphics" and m["cardFree"] is not None:
                m["cardFree"] -= card_need(job)
            if m["ramFree"] is not None:
                m["ramFree"] -= job["needs"]["memoryGiB"]
            continue
        sleeping = next((v[2] for v in verdicts if v[0] == WAKE), None)
        if sleeping:
            wake.append((job, sleeping["id"]))
            sleeping["power"] = "waking"
            reasons[job["id"]] = f"{sleeping['label']} is waking for this job."
            continue
        possible = [(kind, m) for kind, _, m in verdicts if kind != NEVER]
        if len(possible) == 1 and possible[0][0] == LATER:
            kept.add((possible[0][1]["id"], place))
        reasons[job["id"]] = why(job, [(kind, text) for kind, text, _ in verdicts])
    return start, wake, reasons
