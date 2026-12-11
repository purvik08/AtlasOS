# Atlas OS

<div align="center">

**An offline-first AI edge operating system for Raspberry Pi 5.**

[![Python](https://img.shields.io/badge/Python-3.11%2B-blue?logo=python)](https://python.org)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-green?logo=fastapi)](https://fastapi.tiangolo.com)
[![PySide6](https://img.shields.io/badge/PySide6-Qt%2FQML-41CD52?logo=qt)](https://doc.qt.io/qtforpython/)
[![Architecture diagram](https://gitdiagram.com/diagram-badge.svg)](https://gitdiagram.com/purvik08/atlasos?utm_source=readme&utm_medium=badge)

</div>

Atlas OS turns a Raspberry Pi 5 into a private, locally managed AI appliance. It provides local model management and chat, voice-capable interaction, persistent semantic memory, retrieval-augmented generation (RAG), network controls, a REST API, and purpose-built touchscreen and desktop interfaces.

The project is designed as an operating-system layer for edge AI rather than a single inference script. Services are isolated behind explicit interfaces and managed by a lifecycle runtime, so hardware integration, model serving, UI, networking, and plugins can evolve independently.

## Highlights

- Local-first AI with GGUF model discovery and `llama.cpp` support
- Provider routing for local inference and configured cloud providers
- FastAPI REST and WebSocket API with authentication, RBAC, rate limiting, and security headers
- Fullscreen Qt/QML kiosk for a Pi-connected touch display
- Desktop Qt/QML dashboard for setup, monitoring, and daily administration
- Persistent conversation history, semantic memory, and local RAG documents
- Wi-Fi, access-point, mDNS, Bluetooth, and device-health integration
- Voice pipeline hooks for wake word, speech-to-text, and text-to-speech
- Permissioned plugins, secure API-key storage, signed update verification, and systemd deployment assets

## Architecture

Explore the interactive codebase diagram to trace the repository's modules and their relationships: [open the Atlas OS architecture diagram](https://gitdiagram.com/purvik08/atlasos?utm_source=readme&utm_medium=badge).

```text
Touch kiosk / desktop dashboard / CLI / SDK
                    │
              Local API (FastAPI)
                    │
        Runtime lifecycle and service registry
       ┌────────────┼────────────┐
       │            │            │
   AI engine      Memory       Device services
   providers      and RAG      network · voice · Bluetooth
       │
 Local GGUF models or configured cloud providers
```

The runtime owns startup, shutdown, dependency ordering, background tasks, health checks, and service discovery. The API and user interfaces consume the same application services, keeping operational behavior consistent across touch, desktop, and command-line use.

## Interfaces

### Touch kiosk

The kiosk is a fullscreen, touch-oriented interface for a Raspberry Pi display. It includes Home, Chat, Apps, Models, Network, Voice, Memory, and System views. Live hardware telemetry is shown from the host; chat and model controls clearly report when a local model is unavailable instead of simulating an answer.

```bash
# Windowed development mode
python -m atlas.ui.kiosk.main

# Fullscreen device mode
ATLAS_KIOSK_FULLSCREEN=1 ATLAS_MODELS_DIR=./models python -m atlas.ui.kiosk.main
```

### Desktop dashboard

The dashboard is the broader administrative interface. It includes setup, hardware telemetry, chat, models, providers, network, voice, memory, plugins, system diagnostics, and a terminal view.

```bash
python -m atlas.ui.dashboard.main
```

### Command line

The `atlas` command provides automation-friendly access to runtime management, diagnostics, models, chat, memory, RAG, networking, plugins, credentials, and kiosk operation.

```bash
atlas --help
atlas runtime status
atlas doctor
atlas models list
atlas network status
```

## Getting started

### Requirements

- Python 3.11 or newer
- Raspberry Pi 5 for the target appliance experience (desktop development is supported)
- A local GGUF model and `llama-cpp-python` for on-device inference
- PySide6 for the Qt/QML interfaces

### Install for development

```bash
git clone <repository-url> AtlasOS
cd AtlasOS
python -m venv .venv

# Windows PowerShell
.venv\Scripts\Activate.ps1

# Linux/macOS
source .venv/bin/activate

pip install -e ".[dev,ui]"
```

Add optional capabilities as needed:

```bash
pip install -e ".[local]"      # local llama.cpp inference
pip install -e ".[voice]"      # audio, wake word, STT, and TTS dependencies
pip install -e ".[network]"    # mDNS and Linux networking integration
pip install -e ".[memory]"     # embedding and vector-store integrations
```

For Pi-specific build and image instructions, see [the Raspberry Pi 5 guide](docs/yocto/raspberrypi5-arm64.md), [Docker guide](DOCKER.md), and the image-builder files in `image/`.

## Configuration

Atlas OS reads `configs/atlas.yaml` and supports environment-variable overrides. Configuration uses nested `ATLAS_` names, for example:

```bash
ATLAS_API_URL=http://localhost:8000
ATLAS_MODELS_DIR=./models
ATLAS_AI__DEFAULT_PROVIDER=llama_cpp
```

Use the CLI to inspect the resolved configuration:

```bash
atlas config show
atlas config validate
```

Provider credentials should be stored through the key-management command rather than embedded in source or configuration files:

```bash
atlas apikey set
atlas apikey list
```

## Project layout

```text
src/atlas/
├── runtime/       application lifecycle, service registry, health, tasks
├── api/           FastAPI server, routes, authentication, SDK, web assets
├── ai/            model engine, sessions, routing, providers, tools
├── memory/        conversation store, embeddings, semantic search
├── rag/           document ingestion and retrieval service
├── network/       Wi-Fi, access point, mDNS, and backend adapters
├── voice/         audio, wake word, STT, and TTS integration
├── plugins/       manifests, permissions, sandboxing, and runtime
├── secrets/       secure API-key storage
├── update/        signed update verification
├── ui/
│   ├── kiosk/     fullscreen touch UI
│   ├── dashboard/ desktop and kiosk-style management UI
│   └── desktop/   legacy desktop panels
└── cli/           command-line subcommands

configs/           default application configuration
docker/             container and deployment support
image/              Raspberry Pi image-builder stages
systemd/            service units
tests/              unit, API, security, runtime, and UI tests
docs/               design, architecture, and platform documentation
```

## Development and testing

```bash
pytest
ruff check src tests
```

The test suite covers the runtime lifecycle, API contracts and security behavior, AI routing and sessions, memory and RAG services, device-facing integrations, and Qt model/UI loading.

## Security model

Atlas OS assumes the appliance API may be reachable on a local network. API endpoints are protected by authentication and role-based authorization; credentials are stored through the secrets service; plugin installation and execution are permissioned; and update metadata is verified with SHA-256 and Ed25519 signatures before an update is accepted.

Review [SECURITY.md](SECURITY.md) before exposing an instance beyond a trusted network.

## License

Atlas OS is licensed under the MIT License. See [pyproject.toml](pyproject.toml) for package metadata.
