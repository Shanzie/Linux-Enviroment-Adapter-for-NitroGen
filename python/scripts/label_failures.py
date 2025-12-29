from __future__ import annotations

import argparse
import os


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record-dir", required=True, help="Recording root dir (contains failures/)")
    args = ap.parse_args()

    failures = os.path.join(args.record_dir, "failures")
    if not os.path.isdir(failures):
        print(f"No failures/ directory found: {failures}")
        return 1

    segs = [
        os.path.join(failures, d)
        for d in sorted(os.listdir(failures))
        if os.path.isdir(os.path.join(failures, d))
    ]
    if not segs:
        print("No failure segments found.")
        return 0

    for seg in segs:
        label_path = os.path.join(seg, "label.txt")
        if os.path.exists(label_path):
            with open(label_path, "r", encoding="utf-8") as f:
                existing = f.read().strip()
            # Skip if user already wrote a label (non-comment content)
            for line in existing.splitlines():
                if line.strip() and not line.strip().startswith("#"):
                    continue
        print(f"\nSegment: {seg}")
        print("Enter a label (blank to skip): ", end="", flush=True)
        label = input().strip()
        if not label:
            continue
        with open(label_path, "a", encoding="utf-8") as f:
            f.write(label + "\n")
        print(f"Wrote: {label_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
