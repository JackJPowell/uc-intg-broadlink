# Broadlink Integration for Unfolded Circle Remote — Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## Unreleased

### Fixed
- Use the dependency environment's explicit Python interpreter for Docker startup
  and check runtime imports during image builds, including with a persisted older `PATH`.
- Correct application type annotations and replace the broken Pronto comparison
  script with converter regression tests.

### Improved
- Align development dependency groups and Ruff, mypy, and pytest defaults with `uc-intg-demo`.
- Use the demo's shared build workflow, including its pre-build quality checks.

## v1.4.0

### Added
- Support for additional Broadlink RM devices through the updated device library.
- Temperature and humidity sensor entities for measurements detected during setup

### Improved
- Keep the integration responsive while discovering devices, connecting, learning
  IR/RF codes, and sending commands.
- Improve IR/RF learning reliability, with automatic cleanup when learning finishes,
  times out, or is cancelled. Commands sent during learning wait until it finishes.
- Continue using existing saved IR/RF codes without relearning or configuration changes.

### Fixed
- Report failed commands and learning timeouts correctly on the Remote.
- Fix command sequences repeating more times than requested.

---

## v1.2.2 - 2026-03-10

Under the hood changes to simplify future development

---


## v0.1.0 - 2025-01-22

### Added
- First release. Control broadlink devices on your local network from your Unfolded Circle Remote.
