# OIG / AOG + ORO Demo Workspace

## What this project is
This repository is a work-in-progress implementation for building and querying:
- **Object Interaction Graphs (OIG)** from OCEL logs
- **Aggregated Object Interaction Graphs (AOG)** derived from those interactions
- An **Object Role Ontology (ORO)** representation exposed through Ontop/SPARQL

The current focus is to demonstrate the pipeline end-to-end in a reproducible development environment.

## Docker containers and their roles
The workspace is designed around two containers (see `.devcontainer/docker-compose.yml`):

- **`dev` container (`ontop_dev`)**
  - Main development/runtime environment
  - Runs notebooks and Python code (including inference and visualization generation)
  - Produces staged Ontop artifacts and local DuckDB files

- **`ontop` container (`ontop_service`)**
  - Hosts the Ontop endpoint on port `8080`
  - Loads staged mapping/properties/lenses files from `input/staging/`
  - Exposes SPARQL querying over the generated OIG/AOG/ORO virtual knowledge graph

## Getting started notes (mapping refresh)
When you run inference on a different dataset, the staged Ontop files in `input/staging/` are regenerated.
In practice, Ontop may continue serving a stale mapping/database state until the service is refreshed.

If query behavior looks inconsistent (for example, missing relations or unexpected 500 errors), refresh Ontop from the host terminal:

```bash
docker-compose -f .devcontainer/docker-compose.yml restart ontop
sleep 15
```

If restarting is not enough in your environment, rebuild and relaunch the Ontop service:

```bash
docker-compose -f .devcontainer/docker-compose.yml build ontop
docker-compose -f .devcontainer/docker-compose.yml up -d ontop
sleep 15
```

This is a known usability limitation in the current prototype. Future iterations will improve packaging and orchestration so mapping refreshes are more automatic and less manual.

## Notebook demo workflow
The primary demo notebook is:
- `ocel_o2o_inference.ipynb`

It demonstrates the inference + visualization workflow across multiple OCEL datasets (e.g., logistics, p2p, order management, BPIC2017), including:
- Building OIG data from object co-participation in events
- Producing AOG-level aggregations
- Generating graph visualizations
- Running ontology-role categorization examples

## Querying via endpoint and predefined queries
The Ontop endpoint is used to query the generated virtual graph (including OIG/AOG views).

In addition to ad-hoc SPARQL queries, this repo includes predefined query logic aligned with ORO role-category semantics (e.g., creation/closure/single-use/resource-like categories), including:
- In-code query definitions in `ocel_schema_inferrer.py`
- Supporting query references in `OBJECT_ROLE_ONTOLOGY_QUERIES.md`

## Current status
This is an active **work-in-progress** prototype.

Current implementation priorities are correctness and experimentation; packaging and operational tractability for process mining practioners are not the primary focus, but will be expanded on.

## Planned direction
The intended direction is to package this as a cleaner self-hosted system with a web interface that:
- Lets users browse OIG/AOG visualizations
- Lets users run and inspect query results
- Reduces notebook-first/manual orchestration
- Preserves an endpoint-driven deployment style similar to how Ontop is currently hosted
