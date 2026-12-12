# Dependency licenses

The install groups are defined in [pyproject.toml](pyproject.toml). These notes summarize the license metadata in the reviewed Python distributions. Each distribution includes its own license and notices, including terms for any bundled libraries.

| Group | Packages and reported licenses |
| --- | --- |
| Core | Pydantic, SQLAlchemy and referencing (MIT), aiosqlite (MIT), jsonschema and PyYAML (MIT), Windows tzdata (Apache-2.0) |
| Trading and data | FastAPI and DuckDB (MIT), Uvicorn and HTTPX (BSD-3-Clause), Alembic (MIT), PyArrow (Apache-2.0), Prometheus client (Apache-2.0 and BSD-2-Clause), packaging (Apache-2.0 or BSD-2-Clause) |
| Numerical libraries | pandas (BSD-3-Clause), NumPy and SciPy (BSD-style licenses with additional bundled notices) |
| Optional research | CVXPY (Apache-2.0), Optuna (MIT), ReportLab (BSD) |
| Development | pytest, Ruff and mypy (MIT), HTTPX2 (BSD-3-Clause), Hypothesis (MPL-2.0), Playwright (Apache-2.0) |

The development installation includes the research libraries needed to test the historical workbench. The separate [legacy inventory](requirements/legacy-research.txt) lists optional migration tools such as Backtrader and vectorbt. They are outside the default runtime and this inventory. Review the terms of those distributions separately if using them.

See the [frontend lockfile](frontend/package-lock.json) for the resolved JavaScript dependencies and [third-party notices](THIRD_PARTY_NOTICES.md) for vendor software.
