"""Validate the selected installation against the project's declared requirements."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet

ROOT = Path(__file__).resolve().parents[1]
PROFILES = {
    "trading": ("trading",),
    "research": ("trading", "research"),
    "dev": ("trading", "research", "dev"),
    "legacy": ("trading", "research", "dev"),
}
MODULES = {
    "pyyaml": "yaml",
    "alphalens-reloaded": "alphalens",
    "empyrical-reloaded": "empyrical",
    "pyfolio-reloaded": "pyfolio",
    "ta-lib": "talib",
    "scikit-learn": "sklearn",
    "imbalanced-learn": "imblearn",
}
DISTRIBUTION_ONLY = {"ruff", "pandas-stubs", "types-pyyaml", "types-jsonschema"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="trading")
    profile = parser.parse_args().profile
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    specs = [project["name"], *project["dependencies"]]
    for extra in PROFILES[profile]:
        specs.extend(project["optional-dependencies"][extra])
    if profile == "legacy":
        legacy = (ROOT / "requirements/legacy-research.txt").read_text(encoding="utf-8")
        specs.extend(line for line in legacy.splitlines() if line and not line.startswith("#"))

    versions: dict[str, str] = {}
    missing: dict[str, str] = {}
    incompatible: dict[str, str] = {}
    failures: dict[str, str] = {}
    python = sys.version.split()[0]
    if python not in SpecifierSet(project["requires-python"]):
        incompatible["python"] = project["requires-python"]
    for spec in specs:
        requirement = Requirement(spec)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        name = requirement.name.lower()
        try:
            version = metadata.version(name)
        except metadata.PackageNotFoundError:
            missing[name] = str(requirement)
            continue
        versions[name] = version
        if version not in requirement.specifier:
            incompatible[name] = str(requirement.specifier)

    modules = {
        MODULES.get(name, name.replace("-", "_"))
        for name in versions
        if name not in DISTRIBUTION_ONLY
    }
    for module in sorted(modules):
        try:
            importlib.import_module(module)
        except (ImportError, OSError) as exc:
            failures[module] = f"{type(exc).__name__}: {exc}"
    result = {
        "profile": profile,
        "python": python,
        "installed": len(versions),
        "imports_ok": len(modules) - len(failures),
        "missing_distributions": missing,
        "incompatible_versions": incompatible,
        "failed_imports": failures,
        "versions": versions,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return int(bool(missing or incompatible or failures))


if __name__ == "__main__":
    raise SystemExit(main())
