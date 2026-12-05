"""Запуск тестов и независимая проверка порогов стратегии 5.4."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    return subprocess.run([sys.executable, "-m", "coverage", *args], cwd=ROOT).returncode


def main():
    test_status = run("run", "-m", "pytest", "-q", "-rx")
    # Отчёты сохраняются даже при падении теста: полезно для диагностики CI.
    statuses = [
        test_status,
        run("report", "--include=pelmeni/*", "--fail-under=85"),
        run("report", "--include=api/*", "--fail-under=70"),
        run("report", "--include=storage/*"),
        run("xml"),
        run("html"),
    ]
    return 1 if any(statuses) else 0


if __name__ == "__main__":
    raise SystemExit(main())

