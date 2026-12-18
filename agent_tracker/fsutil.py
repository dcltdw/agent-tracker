"""Files written whole by replacement (R-STO-18, R-STO-19, R-STO-30, R-STO-31, R-STO-84)."""
import json
import os
import tempfile


def write_atomic(path, data, mode=0o600):
    """Write `data` (str as UTF-8, or bytes) to `path` by building a `.tmp-<random>` file in the same directory,
    flushing it to disk and renaming it over the target. The result has permission bits `mode` whatever the umask.
    On failure the old file is untouched and no temporary file is left (the error propagates)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def dump_json(obj):
    """The text of every JSON file the tracker writes: 2-space indent, keys sorted, non-ASCII escaped, one trailing
    newline (R-STO-18, R-STO-19)."""
    return json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def write_json(path, obj, mode=0o600):
    write_atomic(path, dump_json(obj), mode)


def read_json(path, default=None):
    """The parsed JSON of a file, or `default` when it is missing, unreadable or not JSON."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, RecursionError):
        return default
