# Documentation index

| Doc | Audience | Summary |
| --- | -------- | ------- |
| [database.md](database.md) | Engineering | Tables, layered design, ER diagram, Alembic chain. |
| [api.md](api.md) | Engineering, integrators | All HTTP routes, request/response shapes, async-job flows. |
| [local-docker.md](local-docker.md) | Developers | Run the full stack on Docker Compose with seed data. |
| [railway.md](railway.md) | Ops / deploy | Production deploy to Railway (web + API + Postgres). |
| [fastsim.md](fastsim.md) | Analysts, engineering | FASTSim pipeline, distance definition, accuracy upgrade paths. |
| [region-scope.md](region-scope.md) | Product | Kansas-first scope, optional national mode, region picker contract. |
| [feed-coverage.md](feed-coverage.md) | Product, data | Coverage checklist for Kansas major metros (KC, Wichita, Topeka, Manhattan). |

The dashboard live at [http://localhost:3000](http://localhost:3000) and the
auto-generated OpenAPI / Swagger UI at
[http://localhost:8000/docs](http://localhost:8000/docs) remain the source of
truth for endpoint payload shapes.
