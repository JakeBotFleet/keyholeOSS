FROM ghcr.io/astral-sh/uv:0.12.9@sha256:8b940d3a9d65bed080436972241af2e21c84b5e8c9193f7014ed71479ee795ff AS uv
FROM restic/restic:0.18.0@sha256:4cf4a61ef9786f4de53e9de8c8f5c040f33830eb0a10bf3d614410ee2fcb6120 AS restic
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS build
WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --group community --no-install-project --no-cache

FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
COPY --from=build /app/.venv .venv
COPY --from=restic /usr/bin/restic /usr/local/bin/restic
COPY deploy/restic-LICENSE.txt /usr/local/share/doc/restic/LICENSE
COPY research_inbox/*.py research_inbox/schema.sql research_inbox/
COPY deploy/backup.py deploy/community*.py deploy/community-backup.sh deploy/
USER 65532:65532
CMD ["python", "-m", "deploy.community", "/data/community.db", "--container"]
