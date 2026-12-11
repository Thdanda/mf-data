#!/usr/bin/env python3
"""Run before publishing: refuse a data file that is broken or has suddenly shrunk."""
import json, os, subprocess, sys

# file -> (main key, fewest entries allowed)
RULES = {"fund-data.json": ("funds", 1000), "fund-ratings.json": ("ratings", 300),
         "stock-fundamentals.json": ("stocks", 500), "amfi-fundamentals.json": ("schemes", 1000),
         "symbol-map.json": (None, 500)}


def size(obj, key):
    return len(obj[key] if key else obj)


def main(paths):
    bad = []
    for path in paths:
        if os.path.isdir(path):          # the small parts of fund-data.json
            for name in os.listdir(path):
                try:
                    with open(os.path.join(path, name), encoding="utf-8") as fh:
                        json.load(fh)["funds"]
                except Exception as e:
                    bad.append(f"{path}/{name}: cannot be read ({e})")
            continue
        if path not in RULES:
            continue
        key, least = RULES[path]
        try:
            with open(path, encoding="utf-8") as fh:
                now = size(json.load(fh), key)
        except Exception as e:
            bad.append(f"{path}: cannot be read ({e})")
            continue
        old = subprocess.run(["git", "show", f"HEAD:{path}"], capture_output=True)
        before = size(json.loads(old.stdout), key) if old.returncode == 0 else 0
        if now < least or now < 0.8 * before:
            bad.append(f"{path}: only {now} entries (before: {before}, minimum: {least})")
        else:
            print(f"{path}: ok, {now} entries")
    if bad:
        sys.exit("Not publishing:\n" + "\n".join(bad))


if __name__ == "__main__":
    main(sys.argv[1:])
