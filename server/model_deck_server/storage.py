"""Storage inventory and reviewed deletion under the server's admission lanes.

Custom launchers named in the catalog protect the folders the catalog lists for
them while their digest matches. Simple GGUF launchers are resolved from the
current config. Unknown launchers make legacy cleanup read-only.
"""
import asyncio
import hashlib
import json
import os
import secrets
import shlex
import shutil
import stat
import time
from pathlib import Path
import yaml
from .store import Conflict

WEIGHTS = (".gguf", ".safetensors", ".bin", ".pt", ".pth")


def tree_state(path):
    """No symlink following, cross-filesystem traversal, or unbounded walks."""
    path = Path(path)
    root = path.lstat()
    rows, total, allocated, weights, unsafe = [], 0, 0, False, False
    stack = [path]
    while stack:
        item = stack.pop()
        info = item.lstat()
        if len(rows) >= 50000: raise Conflict("This folder is too large to inspect safely.")
        rows.append((str(item.relative_to(path)), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode, info.st_nlink))
        if info.st_dev != root.st_dev or stat.S_ISLNK(info.st_mode): unsafe = True; continue
        if stat.S_ISDIR(info.st_mode):
            stack.extend(sorted(item.iterdir(), reverse=True))
        elif stat.S_ISREG(info.st_mode):
            total += info.st_size
            allocated += info.st_blocks * 512 if info.st_nlink == 1 else 0
            weights = weights or item.name.lower().endswith(WEIGHTS)
        else: unsafe = True
    return {"bytes": total, "reclaimBytes": allocated, "weights": weights, "unsafe": unsafe,
            "fingerprint": hashlib.sha256(json.dumps(rows).encode()).hexdigest()}


def overlap(a, b):
    return a == b or a in b.parents or b in a.parents


class ModelStorage:
    def storage_home(self):
        return Path(self.s.FLEET.head["storageHome"]).resolve()

    def protected_storage(self):
        home, paths, unknown = self.storage_home(), [], []
        try:
            config = yaml.safe_load(Path(self.swap_config).read_text())
            for model, entry in config.get("models", {}).items():
                command = entry.get("cmd", "")
                for key, value in config.get("macros", {}).items():
                    command = command.replace("${" + key + "}", value)
                args = shlex.split(command)
                custom = self.s.CATALOG.get(model, {}).get("storage")
                if custom:
                    launcher = Path(args[0])
                    if launcher.stat().st_size > 1024 * 1024 or hashlib.sha256(launcher.read_bytes()).hexdigest() != custom["launcherSha256"]:
                        unknown.append(model)
                    # Resolved like every other launcher path: a link must protect the folder it points at.
                    paths.extend(((home / p).resolve(), model) for p in custom["paths"])
                    continue
                cwd = home
                if "--chdir" in args: cwd = Path(args[args.index("--chdir") + 1])
                found = []
                for index, arg in enumerate(args[:-1]):
                    if arg in ("-m", "--model", "--model-path", "--mmproj", "--mtp", "--dspark"):
                        value = args[index + 1]
                        if "$" in value: unknown.append(model); continue
                        candidate = Path(value)
                        found.append(candidate if candidate.is_absolute() else cwd / candidate)
                if not found: unknown.append(model)
                paths.extend((p.resolve(), model) for p in found)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, yaml.YAMLError):
            unknown.append("runtime configuration")
        return paths, unknown

    def legacy_storage(self):
        home = self.storage_home()
        candidates = []
        roots = [home / "models", home / ".lmstudio/models", home / "gguf"]
        for root in roots:
            if not root.is_dir() or root.resolve() != root: continue
            if root.name == "models" and root.parent.name == ".lmstudio":
                for owner in root.iterdir():
                    if owner.is_dir() and not owner.is_symlink(): candidates.extend(owner.iterdir())
            else: candidates.extend(root.iterdir())
        protected, unknown = self.protected_storage()
        rows = []
        for path in candidates:
            if path.name.startswith(".") or path.resolve() != path or overlap(path.resolve(), self.root.resolve()): continue
            try: detail = tree_state(path)
            except (OSError, Conflict): continue
            if not detail["weights"]: continue
            uses = [model for protected_path, model in protected if overlap(path.resolve(), protected_path)]
            # Split GGUF files referenced by their first shard share a prefix.
            if path.suffix.lower() == ".gguf" and "-of-" in path.name:
                prefix = path.name.rsplit("-", 3)[0]
                uses += [model for protected_path, model in protected if protected_path.parent == path.parent and protected_path.name.startswith(prefix)]
            reason = ("Used by an existing runtime profile. Its files are protected." if uses else
                      "Runtime configuration needs review before older files can be deleted." if unknown else
                      "This folder contains links or special files and needs manual review." if detail["unsafe"] else "")
            ident = "disk-" + hashlib.sha256(str(path.relative_to(home)).encode()).hexdigest()[:24]
            rows.append({"id": ident, "name": path.name, "origin": "existing", "destination": "head", "bytes": detail["bytes"], "reclaimBytes": detail["reclaimBytes"],
                         "profiles": sorted(set(uses)), "protected": bool(reason), "reason": reason,
                         "_path": str(path), "_fingerprint": detail["fingerprint"]})
        return rows

    async def storage_rows(self):
        rows = await asyncio.to_thread(self.legacy_storage)
        protected, _ = self.protected_storage()
        for artifact in self.db.all("artifacts", 500):
            referenced = [model for path, model in protected if overlap(self.root.resolve() / artifact["id"], path)]
            for target in artifact["destinations"]:
                # A two-Spark runtime lives on the head and reads the partner Spark's copy too, and no other machine's:
                # deleting the partner's copy must not take it.
                partner = bool(self.s.FLEET.partner) and target == self.s.FLEET.partner["id"]
                profiles = [p["id"] for p in self.db.all("profiles") if p.get("artifactId") == artifact["id"] and
                            (p.get("machine", "head") == target or partner and p.get('runtimeRecipe'))]
                pair = partner and any(p.get("artifactId") == artifact["id"] and p.get("runtimeRecipe") for p in self.db.all("profiles"))
                reason = ("Used by an existing runtime profile. Its files are protected." if referenced else
                          "This copy backs the model's two-Spark runtime. Remove that profile first, then delete the copies." if pair else "")
                rows.append({"id": "managed-" + artifact["id"] + "-" + target, "name": artifact["name"], "origin": "ownlight", "artifactId": artifact["id"],
                             "destination": target, "bytes": artifact["total"], "reclaimBytes": artifact["total"], "profiles": sorted(profiles), "protected": bool(reason), "reason": reason})
        return sorted(rows, key=lambda x: (-x["reclaimBytes"], x["name"]))

    async def storage_inventory(self):
        return {"items": [{k: v for k, v in row.items() if not k.startswith("_")} for row in await self.storage_rows()], "disks": await self.disk_state()}

    async def preview_delete(self, ident):
        if not isinstance(ident, str): raise Conflict("Choose a discovered model copy.")
        row = next((row for row in await self.storage_rows() if row["id"] == ident), None)
        if not row: raise Conflict("This model copy is no longer available. Refresh storage.")
        if row["protected"]: raise Conflict(row["reason"])
        token = secrets.token_hex(24)
        now = time.time()
        self.storage_previews = {k: v for k, v in getattr(self, "storage_previews", {}).items() if v["expiresAt"] > now}
        if len(self.storage_previews) >= 20: self.storage_previews.pop(next(iter(self.storage_previews)))
        preview = {**row, "token": token, "expiresAt": now + 300}
        if row["origin"] == "ownlight":
            artifact = self.db.get("artifacts", row["artifactId"])
            preview["_artifact"] = hashlib.sha256(json.dumps(artifact, sort_keys=True).encode()).hexdigest()
        self.storage_previews[token] = preview
        return {k: v for k, v in preview.items() if not k.startswith("_")}

    def deletion_preview(self, token):
        row = getattr(self, "storage_previews", {}).get(token) if isinstance(token, str) else None
        if not row or row["expiresAt"] < time.time(): raise Conflict("This deletion preview expired. Review the model again.")
        return row

    async def delete_storage(self, token):
        preview = self.deletion_preview(token)
        current = next((row for row in await self.storage_rows() if row["id"] == preview["id"]), None)
        if not current or current["protected"]: raise Conflict("This model is now protected or unavailable. Refresh storage.")
        if current["profiles"] != preview["profiles"] or current.get("_fingerprint") != preview.get("_fingerprint"):
            raise Conflict("The files or their profiles changed. Review deletion again.")
        if current["origin"] == "ownlight":
            artifact = self.db.get("artifacts", current["artifactId"])
            if hashlib.sha256(json.dumps(artifact, sort_keys=True).encode()).hexdigest() != preview["_artifact"]:
                raise Conflict("This model copy changed. Review deletion again.")
            # Profile removal is guarded and verified before any weights disappear.
            for profile in current["profiles"]: await self.remove_profile(profile)
            await self.delete_artifact(current["artifactId"], destination=current["destination"])
        else:
            path = Path(current["_path"])
            home = self.storage_home()
            if not path.is_relative_to(home) or path.resolve() != path: raise Conflict("Storage changed. Refresh and try again.")
            tombstone = path.with_name(".model-deck-delete-" + secrets.token_hex(12))
            os.replace(path, tombstone)
            try:
                if tombstone.is_dir():
                    # Cancellation must not release the machine's lane while a filesystem
                    # worker is still deleting. Drain it before rollback.
                    task = asyncio.create_task(asyncio.to_thread(shutil.rmtree, tombstone))
                    cancelled = False
                    while not task.done():
                        try: await asyncio.shield(task)
                        except asyncio.CancelledError: cancelled = True
                    task.result()
                    if cancelled: raise asyncio.CancelledError()
                else: tombstone.unlink()
            except BaseException:
                if tombstone.exists() and not path.exists(): os.replace(tombstone, path)
                raise
        self.storage_previews.pop(token, None)
        self.forget_disks()
