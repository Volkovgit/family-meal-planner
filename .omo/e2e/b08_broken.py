"""E2E-08: испорченный TOML — русское сообщение без трейсбека."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

BROKEN = 'db_path = ".omo/e2e/accept2.db"\nthis is not toml = = =\n[[[\n'


def run_cmd(args: list[str], config: str) -> tuple[int, str]:
    env = {"MP_CONFIG": config, "PYTHONIOENCODING": "utf-8", "PATH": str(Path(sys.executable).parent)}
    result = subprocess.run(["uv", "run", "mp", *args], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=180)
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def main() -> None:
    out: list[str] = []
    broken = Path(".omo/e2e/configbroken-accept.toml")
    broken.write_text(BROKEN, encoding="utf-8")
    for command in (["doctor"], ["serve"]):
        code, text = run_cmd(command, str(broken))
        traceback = "Traceback (most recent call last)" in text
        english = [w for w in ("TOMLDecodeError", "Invalid statement", "ValueError") if w in text]
        ok = code != 0 and not traceback
        out.append(f"[{'OK' if ok else 'ДЕФЕКТ'}] mp {' '.join(command)}: код {code}; "
                   f"трейсбек: {traceback}; технические слова: {english}")
        out.append("   " + " | ".join(line.strip() for line in text.strip().splitlines()[-6:]))
    Path(".omo/e2e/acc/b08_broken.txt").write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
