<div align="center">
<img src="assets/logo-animated.svg" alt="DocForge" width="96" height="96" />
<br />
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-text-reversed.svg" />
  <img src="assets/wordmark-text.svg" alt="DocForge" width="230" />
</picture>
</div>

# DocForge documentation

Start here. New to DocForge? Read **[Getting started](getting-started.md)** first.

## Guides

| Guide | For |
|---|---|
| **[Getting started](getting-started.md)** | Install, run the stack, first collection → upload → search. |
| **[REST API](rest-api.md)** | Every endpoint, authentication, curl examples. |
| **[Python SDK](python-sdk.md)** | `docforge-sdk` (async + sync) — per-resource reference. |
| **[MCP server](mcp.md)** | Drive DocForge from an AI model; the tool catalogue. |
| **[Architecture](architecture.md)** | The graph engine, packages, retrieval, quality gates. |
| **[Configuration](configuration.md)** | Every environment variable, per service. |
| **[Deployment](deployment.md)** | Production hardening, ports, secrets, GPU. |

## Reference

| Doc | Scope |
|---|---|
| [../src/docforge/PIPELINE.md](../src/docforge/PIPELINE.md) | The living pipeline reference — the 7 stages, every node, artefact and decision. |
| [brand.md](brand.md) | The visual identity — "INGESTION, FORGED": philosophy, colour ramps, type, iconography, do/don't. |
| [deployment-resources.md](deployment-resources.md) | Per-service CPU/RAM ceilings & resource strategy. |
| [dependencies.md](dependencies.md) | How dependencies move, and the versions held back on purpose. |
| [PROD-HARDENING.md](PROD-HARDENING.md) | The exhaustive pre-go-live runbook. |

## Contributing

| Doc | Scope |
|---|---|
| [conventions.md](conventions.md) | Code conventions the linters do not enforce, the changes that must travel together, the traps of the local checks. |
| [decisions.md](decisions.md) | The technical decisions recorded in the repository, newest first. |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Working on a package, the CI gate, the SDK parity steps, the paths only the maintainer merges. |
| [../AGENTS.md](../AGENTS.md) | The rules for coding agents: the exact checks, what stays the maintainer's, the map of these docs. |

`assets/` holds the logo and wordmark files used by the READMEs. A `docs/archive/` folder, when
present, is frozen legacy prose: not maintained, and skipped by the path checks.
