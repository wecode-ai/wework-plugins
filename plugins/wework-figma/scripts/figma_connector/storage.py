"""Private local storage with OS locks and login/logout generation fencing."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import time

from . import FigmaError


def state_root():
    value = os.environ.get("WEWORK_FIGMA_STATE_DIR")
    if value:
        root = Path(value)
        if not root.is_absolute():
            raise FigmaError(
                "figma_state_invalid", "The Figma state directory must be absolute."
            )
        return root
    if os.name == "nt":
        return (
            Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            / "Wework/wework-figma"
        )
    return Path.home() / ".local/share/wework-figma"


class Store:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else state_root()
        self.path = self.root / "state.json"

    @contextmanager
    def locked(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or self.path.is_symlink():
            raise FigmaError(
                "figma_state_invalid",
                "Figma authentication storage cannot be a symbolic link.",
            )
        if os.name != "nt":
            self.root.chmod(0o700)
        lock_path = self.root / "state.lock"
        if lock_path.is_symlink():
            raise FigmaError(
                "figma_state_invalid", "Figma authentication lock is invalid."
            )
        with open(lock_path, "a+b") as handle:
            if os.name == "nt":
                import msvcrt
                # Windows permits locking past EOF. Reading or initializing the
                # byte before acquiring the lock conflicts with another owner.
            else:
                import fcntl

                os.fchmod(handle.fileno(), 0o600)
            deadline = time.monotonic() + 45
            while True:
                try:
                    if os.name == "nt":
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise FigmaError(
                            "figma_auth_busy",
                            "Figma authentication is busy. Retry shortly.",
                        ) from None
                    time.sleep(0.05)
            try:
                yield self
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or type(data.get("generation")) is not int:
                raise ValueError()
            return data
        except FileNotFoundError:
            return {"generation": 0}
        except (ValueError, UnicodeError):
            raise FigmaError(
                "figma_state_invalid",
                "Figma authentication storage is invalid. Disconnect before reconnecting.",
            ) from None

    def write(self, data):
        fd, temporary = tempfile.mkstemp(prefix="state-", suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def begin(self):
        with self.locked():
            data = self.read()
            data["generation"] += 1
            self.write(data)
            return data["generation"]

    def commit(self, generation, grant):
        with self.locked():
            data = self.read()
            if data["generation"] != generation:
                raise FigmaError(
                    "figma_auth_cancelled", "The Figma login was cancelled or replaced."
                )
            data["grant"] = grant
            self.write(data)

    def disconnect(self):
        with self.locked():
            try:
                generation = self.read()["generation"]
            except FigmaError:
                generation = int(time.time_ns())
            self.write({"generation": generation + 1})

    def invalidate(self, token):
        with self.locked():
            data = self.read()
            if (data.get("grant") or {}).get("access_token") == token:
                self.write({"generation": data["generation"] + 1})
