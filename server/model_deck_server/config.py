"""The server's configuration file and the model catalog it names.

Everything that belongs to one owner's machines lives in these two files;
secrets come from the environment only (see server.configure).
"""
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import fleet

HOST = re.compile(r"^[A-Za-z0-9.:-]{1,253}$")
SHA256 = re.compile(r"^[a-f0-9]{64}$")
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
ENGINES = ("llama.cpp", "vllm", "sglang", "sglang-omni", "ds4", "tensorfold")
PROFILE_KEYS = {"context", "nodes", "concurrency", "format", "ttl", "memoryGiB", "typicalLoadSeconds", "diagnostic", "sourceModel"}
MODEL_KEYS = {"profile", "engine", "effortLevels", "thinking", "thinkingKey", "reasoning", "tools", "vision", "speech", "contextEditable",
              "memoryReserveGiB", "storage"}
RECIPE_KEYS = {"artifact", "launcher", "launcherSha256", "maxParallel", "maxImages", "memoryFraction", "acceptedFractions", "memoryGiB"}
LIMITS = {"loadTimeoutSeconds": 1200, "requestSeconds": 14400, "memorySettleSeconds": 240, "bootUnloadAttempts": 20,
          "bootUnloadDelaySeconds": 3}
SERVER_KEYS = {"api", "gateway", "ollamaGateway", "stateDir", "publicApiBase", "alertUrl", "orchestratorUrl", "residentModels",
               "catalog", "limits", "tuningReview"}


class ConfigError(ValueError):
    pass


@dataclass
class Loaded:
    settings: dict
    fleet: fleet.Fleet
    profiles: dict
    catalog: dict
    recipes: dict
    ninfer: dict
    studio: dict | None = None
    comfy: list | None = None


def number(value, field, low, high, integer=False):
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ConfigError(f"{field} must be a {'whole ' if integer else ''}number from {low} to {high}.")
    return value


def url(value, field, path=False):
    try:
        parts = urlsplit(value) if isinstance(value, str) else None
    except ValueError:
        parts = None
    if not parts or parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password \
            or parts.query or parts.fragment or (not path and parts.path not in ("", "/")):
        raise ConfigError(f"{field} must be an http:// or https:// URL" + ("." if path else " without a path."))
    return value.rstrip("/")


def listener(value, field, default):
    if value is None:
        return None
    value = {**default, **value} if isinstance(value, dict) else value
    if not isinstance(value, dict) or set(value) != {"host", "port"}:
        raise ConfigError(f"{field} must be an object with host and port.")
    if not isinstance(value["host"], str) or not HOST.fullmatch(value["host"]):
        raise ConfigError(f"{field}.host must be an IP address or host name to listen on.")
    number(value["port"], field + ".port", 1, 65535, integer=True)
    return value


def server_settings(value, folder):
    if not isinstance(value, dict):
        raise ConfigError("server must be an object.")
    unknown = sorted(set(value) - SERVER_KEYS)
    if unknown:
        raise ConfigError(f"server has unknown key {unknown[0]!r}.")
    settings = {
        "api": listener(value.get("api", {}), "server.api", {"host": "127.0.0.1", "port": 9410}),
        "gateway": listener(value.get("gateway", {}), "server.gateway", {"host": "0.0.0.0", "port": 9292}),
        "ollamaGateway": listener(value.get("ollamaGateway"), "server.ollamaGateway", {"host": "0.0.0.0", "port": 11434}),
        "residentModels": value.get("residentModels", True),
        "alertUrl": url(value["alertUrl"], "server.alertUrl", path=True) if value.get("alertUrl") is not None else None,
        "orchestratorUrl": url(value["orchestratorUrl"], "server.orchestratorUrl") if value.get("orchestratorUrl") is not None else None,
        "publicApiBase": url(value.get("publicApiBase"), "server.publicApiBase", path=True),
    }
    if settings["api"] is None or settings["gateway"] is None:
        raise ConfigError("server.api and server.gateway are required listeners.")
    ports = [l["port"] for l in (settings["api"], settings["gateway"], settings["ollamaGateway"]) if l]
    if len(set(ports)) != len(ports):
        raise ConfigError("server.api, server.gateway and server.ollamaGateway need different ports.")
    if type(settings["residentModels"]) is not bool:
        raise ConfigError("server.residentModels must be true or false.")
    state = value.get("stateDir")
    if not isinstance(state, str) or not state.startswith("/"):
        raise ConfigError("server.stateDir must be an absolute path.")
    settings["stateDir"] = state
    catalog = value.get("catalog", "catalog.json")
    if not isinstance(catalog, str) or not catalog:
        raise ConfigError("server.catalog must name the catalog file.")
    settings["catalog"] = str(Path(folder) / catalog)
    limits = value.get("limits", {})
    if not isinstance(limits, dict) or set(limits) - set(LIMITS):
        raise ConfigError("server.limits takes " + ", ".join(LIMITS) + ".")
    settings["limits"] = {**LIMITS, **limits}
    for key in LIMITS:
        number(settings["limits"][key], "server.limits." + key, 0, 7 * 86400, integer=key != "bootUnloadDelaySeconds")
    review = value.get("tuningReview")
    if review is not None:
        if not isinstance(review, dict) or set(review) != {"claudeBinary", "model"} or not all(isinstance(v, str) and v for v in review.values()):
            raise ConfigError("server.tuningReview must be null or an object with claudeBinary and model.")
    settings["tuningReview"] = review
    return settings


def strings(value, field):
    if not isinstance(value, list) or not all(isinstance(v, str) and 0 < len(v) <= 40 for v in value):
        raise ConfigError(f"{field} must be a list of short strings.")
    return list(value)


def model_entry(ident, value):
    where = f"catalog models.{ident}"
    if not MODEL_ID.fullmatch(ident):
        raise ConfigError(f"{where}: model ids are letters, digits, '.', '_', ':' and '-'.")
    if not isinstance(value, dict) or set(value) - MODEL_KEYS or "profile" not in value:
        raise ConfigError(f"{where} must be an object with a profile and optionally " + ", ".join(sorted(MODEL_KEYS - {"profile"})) + ".")
    profile = value["profile"]
    if not isinstance(profile, dict) or set(profile) - PROFILE_KEYS:
        raise ConfigError(f"{where}.profile takes " + ", ".join(sorted(PROFILE_KEYS)) + ".")
    number(profile.get("context"), where + ".profile.context", 512, 16777216, integer=True)
    if profile.get("nodes") not in (1, 2) or type(profile.get("nodes")) is not int:
        raise ConfigError(f"{where}.profile.nodes must be 1 or 2.")
    for key, low, high in (("concurrency", 1, 256), ("ttl", 0, 86400), ("typicalLoadSeconds", 1, 86400)):
        if key in profile: number(profile[key], f"{where}.profile.{key}", low, high, integer=True)
    if "memoryGiB" in profile: number(profile["memoryGiB"], where + ".profile.memoryGiB", 0.1, 65536)
    if "format" in profile and not isinstance(profile["format"], str):
        raise ConfigError(f"{where}.profile.format must be text.")
    if "diagnostic" in profile and type(profile["diagnostic"]) is not bool:
        raise ConfigError(f"{where}.profile.diagnostic must be true or false.")
    entry = {"engine": value.get("engine", "llama.cpp"), "effortLevels": strings(value.get("effortLevels", []), where + ".effortLevels"),
             "thinking": value.get("thinking", False), "thinkingKey": value.get("thinkingKey", "enable_thinking"),
             "reasoning": value.get("reasoning", "template"), "tools": value.get("tools", False), "vision": value.get("vision", False),
             "speech": value.get("speech", False), "contextEditable": value.get("contextEditable", False)}
    if entry["engine"] not in ENGINES:
        raise ConfigError(f"{where}.engine must be one of " + ", ".join(ENGINES) + ".")
    if entry["thinkingKey"] not in ("thinking", "enable_thinking"):
        raise ConfigError(f"{where}.thinkingKey must be thinking or enable_thinking.")
    if entry["reasoning"] not in ("template", "top-level"):
        raise ConfigError(f"{where}.reasoning must be template or top-level.")
    for key in ("thinking", "tools", "vision", "speech", "contextEditable"):
        if type(entry[key]) is not bool:
            raise ConfigError(f"{where}.{key} must be true or false.")
    if "memoryReserveGiB" in value:
        entry["memoryReserveGiB"] = number(value["memoryReserveGiB"], where + ".memoryReserveGiB", 0, 1024)
    if "storage" in value:
        storage = value["storage"]
        if not isinstance(storage, dict) or set(storage) != {"paths", "launcherSha256"} or not SHA256.fullmatch(str(storage["launcherSha256"])) \
                or not isinstance(storage["paths"], list) or not storage["paths"] \
                or not all(isinstance(p, str) and p and not p.startswith("/") and ".." not in p.split("/") for p in storage["paths"]):
            raise ConfigError(f"{where}.storage must have paths relative to the head's storageHome and the launcher's launcherSha256.")
        entry["storage"] = {"paths": list(storage["paths"]), "launcherSha256": storage["launcherSha256"]}
    return dict(profile), entry


def recipe_entry(ident, value):
    where = f"catalog recipes.{ident}"
    if not isinstance(value, dict) or set(value) != RECIPE_KEYS:
        raise ConfigError(f"{where} needs exactly " + ", ".join(sorted(RECIPE_KEYS)) + ".")
    artifact = value["artifact"]
    if not isinstance(artifact, dict) or set(artifact) != {"id", "repo", "revision", "format"} or not all(isinstance(v, str) for v in artifact.values()):
        raise ConfigError(f"{where}.artifact needs the downloaded copy's id, repo, revision and format.")
    if not isinstance(value["launcher"], str) or not value["launcher"].startswith("/"):
        raise ConfigError(f"{where}.launcher must be an absolute path on the head.")
    if not SHA256.fullmatch(str(value["launcherSha256"])):
        raise ConfigError(f"{where}.launcherSha256 must be a SHA-256 hex digest.")
    number(value["maxParallel"], where + ".maxParallel", 1, 16, integer=True)
    number(value["maxImages"], where + ".maxImages", 1, 64, integer=True)
    number(value["memoryFraction"], where + ".memoryFraction", 0.1, 0.95)
    number(value["memoryGiB"], where + ".memoryGiB", 1, 65536)
    if not isinstance(value["acceptedFractions"], list) or value["memoryFraction"] not in value["acceptedFractions"]:
        raise ConfigError(f"{where}.acceptedFractions must list memoryFraction and any fraction older profiles saved.")
    for fraction in value["acceptedFractions"]:
        number(fraction, where + ".acceptedFractions", 0.1, 0.95)
    return {"id": ident, **value}


# The reasoning efforts NInfer's Qwen chat templates take. Any other level fails every request that names it
# ("Unexpected reasoning effort high"), and Claude Code names high by default, so a catalog listing it broke
# every Claude Code turn on the Qwen3.8-27B artifacts (2026-10-21).
NINFER_EFFORTS = ("low", "medium", "xhigh")


def ninfer_entry(digest, value):
    where = f"catalog ninferArtifacts.{digest}"
    if not SHA256.fullmatch(digest):
        raise ConfigError(f"{where}: keys are the artifact file's SHA-256 digest.")
    if not isinstance(value, dict) or set(value) != {"file", "name", "draft", "effortLevels"} \
            or not all(isinstance(value[k], str) and value[k] for k in ("file", "name", "draft")):
        raise ConfigError(f"{where} needs file, name, draft ('none' for MTP only) and effortLevels.")
    levels = strings(value["effortLevels"], where + ".effortLevels")
    unsupported = [level for level in levels if level not in NINFER_EFFORTS]
    if unsupported:
        raise ConfigError(f"{where}.effortLevels lists {', '.join(unsupported)}, which NInfer's templates refuse; "
                          f"use only {', '.join(NINFER_EFFORTS)}.")
    return {**value, "effortLevels": levels}


def load_catalog(path):
    try:
        document = json.loads(Path(path).read_text())
    except OSError as exc:
        raise ConfigError(f"The catalog {path} could not be read: {exc.strerror}.") from None
    except ValueError:
        raise ConfigError(f"The catalog {path} is not valid JSON.") from None
    if not isinstance(document, dict) or set(document) - {"models", "recipes", "ninferArtifacts"}:
        raise ConfigError("The catalog is an object with models and, optionally, recipes and ninferArtifacts.")
    models = document.get("models", {})
    if not isinstance(models, dict):
        raise ConfigError("catalog models must be an object keyed by model id.")
    profiles, catalog = {}, {}
    for ident, value in models.items():
        profiles[ident], catalog[ident] = model_entry(ident, value)
    for ident, profile in profiles.items():
        source = profile.get("sourceModel")
        if source is not None and source not in profiles:
            raise ConfigError(f"catalog models.{ident}.profile.sourceModel names {source!r}, which is not in the catalog.")
    recipes = {ident: recipe_entry(ident, value) for ident, value in document.get("recipes", {}).items()}
    ninfer = {digest: ninfer_entry(digest, value) for digest, value in document.get("ninferArtifacts", {}).items()}
    return profiles, catalog, recipes, ninfer


def studio_settings(value, machines):
    """Where Duet Studio answers and which Windows PC its renders use, or None without a studio."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"url", "machine"}:
        raise ConfigError("studio must be an object with url and machine.")
    machine = machines.by_id.get(value["machine"]) if isinstance(value["machine"], str) else None
    if not machine or machine["kind"] != "windows-pc":
        raise ConfigError("studio.machine must be the id of the windows-pc machine whose GPUs Duet Studio renders on.")
    return {"url": url(value["url"], "studio.url"), "machine": machine["id"]}


def load(path, home):
    """The configuration at path. home is the service user's home folder, which the head's runtime paths default to."""
    path = Path(path)
    try:
        document = json.loads(path.read_text())
    except OSError as exc:
        raise ConfigError(f"The configuration {path} could not be read: {exc.strerror}.") from None
    except ValueError:
        raise ConfigError(f"The configuration {path} is not valid JSON.") from None
    if not isinstance(document, dict) or set(document) - {"server", "machines", "groups", "studio", "comfy"}:
        raise ConfigError("The configuration is an object with server, machines, groups and optionally studio and comfy.")
    settings = server_settings(document.get("server"), path.parent)
    try:
        machines = fleet.parse({k: document[k] for k in ("machines", "groups") if k in document}, str(home))
    except fleet.RegistryError as exc:
        raise ConfigError(f"{path}: {exc}") from None
    studio = studio_settings(document.get("studio"), machines)
    profiles, catalog, recipes, ninfer = load_catalog(settings["catalog"])
    from .comfy import settings as comfy_settings
    comfy = comfy_settings(document.get("comfy"), machines)
    return Loaded(settings, machines, profiles, catalog, recipes, ninfer, studio, comfy)
