# Broadlink Integration for Unfolded Circle Remote — Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## v1.4.6

Includes the changes released in v1.4.5.

### Improved
- Cleanly close device connections when the integration stops or fails to start.
- Make diagnostic logging more consistent to help troubleshoot integration issues.
- Updated Setup Flow

---

## v1.4.4

### Fixed
- Automatically retry failed device connections, including after waking from standby

---

## v1.4.2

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
