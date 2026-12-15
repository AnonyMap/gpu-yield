"""Assemble the standalone script from ordered Python source units."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNITS = """
core config detection ollama downloads memory benchmarks standin page network
warmup health controls transfers watcher commands remote diagnostics setup updates cli
""".split()


def build():
    parts = []
    for name in UNITS:
        path = ROOT / "src" / (name + ".py")
        text = path.read_text(encoding="utf-8").rstrip()
        compile(text, str(path), "exec")
        parts.append(text)
    result = "\n\n\n".join(parts) + "\n"
    compile(result, "gpu-yield", "exec")
    return result.encode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    script = ROOT / "gpu-yield"
    data = build()
    if args.check:
        if script.read_bytes() != data:
            raise SystemExit("gpu-yield is stale. Run python3 tools/build.py")
    else:
        script.write_bytes(data)
        script.chmod(0o755)
