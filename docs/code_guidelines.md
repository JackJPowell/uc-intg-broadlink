# Code Style

- Code line length: 120
- Use double quotes as default (don't mix and match for simple quoting, checked with pylint).
- Configuration:
    - `.pylint.rc` for pylint
    - `setup.cfg` for flake8 and isort

## Tooling

Install all code linting tools:

```shell
uv sync
```

### Verify

Run the mocked async integration tests (no device or network access required):

```shell
uv run python -m unittest discover -s tests -v
```

Run these checks locally:
```shell
uv run python -m pylint intg-broadlink
uv run python -m flake8 intg-broadlink --count --show-source --statistics
uv run python -m isort intg-broadlink/. --check --verbose
uv run python -m black intg-broadlink --check --verbose --line-length 120
```

Linting integration in PyCharm/IntelliJ IDEA:
1. Install plugin [Pylint](https://plugins.jetbrains.com/plugin/11084-pylint)
2. Open Pylint window and run a scan: `Check Module` or `Check Current File`

### Format Code
```shell
uv run python -m black intg-broadlink --line-length 120
```

PyCharm/IntelliJ IDEA integration:
1. Go to `Preferences or Settings -> Tools -> Black`
2. Configure:
- Python interpreter
- Use Black formatter: `On code reformat` & optionally `On save`
- Arguments: `--line-length 120`

### Sort Imports

```shell
uv run python -m isort intg-broadlink/.
```
