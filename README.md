# Streamhouse

> Everything for your stream under one roof.

This monorepo contains two independently packaged Windows applications and one
hosted extension:

- **Streamhouse Hub** owns Twitch, OBS, commands, automation, queues,
  variables, channel tools, and soundboard control.
- **Streamhouse AI** owns Ollama reasoning, AI settings, training review, and
  memory extraction. **Sally** is its default personality.
- **Streamhouse Soundboard Twitch Extension** is a separately deployed viewer
  frontend and relay under `extensions/twitch/`.

Hub works without AI installed or running. Streamhouse AI can launch without
Hub. When both are running they communicate through a versioned localhost API
bound only to `127.0.0.1:8765`.

## Repository map

| Change | Owner |
| --- | --- |
| Twitch, OBS, automation, desktop UI | `products/hub/` |
| Ollama, response reasoning, personality execution | `products/ai/` |
| Lightweight protocol and presence contracts | `shared/streamhouse_shared/` |
| Cross-product runtime utilities | `shared/streamhouse_runtime/` |
| AI window chrome and reusable Qt UI components | `shared/streamhouse_ui/` |
| Hosted Twitch extension and relay | `extensions/twitch/` |
| Build, packaging, release, smoke, development tools | `tools/` |
| Cross-product and release tests | `tests/integration/`, `tests/release/` |

See [architecture](docs/architecture/overview.md) for ownership and change
routing, and [product family](docs/architecture/product-family.md) for canonical
product names and dependency rules. For session continuity, start with the
[development handoff](docs/DEVELOPMENT_STATUS.md), then use the
[master reference](docs/STREAMHOUSE_MASTER_REFERENCE.md) and concise
[technical architecture](docs/ARCHITECTURE.md). Streamhouse Hub is in public
Alpha; the
[development and compatibility policy](docs/architecture/development-policy.md)
defines the clean-architecture baseline and the point at which upgrade
compatibility begins. Relay operators should use the
[production migration runbook](docs/deployment/relay-brand-migration.md), which
keeps the old service available until Render, Hub, Twitch Extension, and
database verification are complete.

## Development

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m products.hub.hub_main
.\.venv\Scripts\python.exe -m products.ai.ai_main
```

Run tests and the development smoke test:

```powershell
.\tools\development\run_tests.ps1 -q
.\.venv\Scripts\python.exe -m tools.smoke.smoke_development
```

## Windows packages

Install `requirements-build.txt`, then run:

```powershell
.\tools\build\build_all.ps1
.\tools\smoke\smoke_packaged.ps1
.\tools\release\package_all.ps1
```

Product-specific `build_hub.ps1`, `build_ai.ps1`, `package_hub.ps1`, and
`package_ai.ps1` scripts are available in the same tool directories.
For a Hub development package, pass `-TargetVersion <target>` to
`build_hub.ps1`; the Dashboard identifies it as Develop. Add
`-Feature "<feature or task>"` for an acceptance build. The commands above
produce release-version bundles, without a development identifier.

Independent outputs:

- `dist\StreamhouseHub\StreamhouseHub.exe`
- `dist\StreamhouseAI\StreamhouseAI.exe`
- `release\StreamhouseHub-<version>-windows-x64.zip`
- `release\StreamhouseAI-<version>-windows-x64.zip`

Current user data lives under `%LOCALAPPDATA%\Streamhouse`. Development and
smoke overrides use `STREAMHOUSE_DATA_DIR` and `STREAMHOUSE_SMOKE_TEST` only.
Pre-alpha Sally-era local data, settings, routines, and environment aliases are
not loaded or migrated. Encrypted Twitch tokens already stored under the
Streamhouse data root are unchanged by this cleanup; preserving older token
locations is not a compatibility requirement.
