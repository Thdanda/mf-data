"""Small helpers shared by the jobs."""
import json, os


def write_json(path, obj, **kw):
    """Write to a temporary file first, so a crash can never leave a half-written data file."""
    kw.setdefault("separators", (",", ":"))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, allow_nan=False, **kw)
    os.replace(tmp, path)
