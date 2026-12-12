# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/bootstrap.py)
#   Purpose   : One-shot initialisation run by the `migrate` service after Alembic: seeds
#               permissions/roles/admin, report templates, activates the embedding model,
#               backfills embeddings and (dev only) ingests knowledge/samples.
#   Data flow : DF-0, DF-4
#   Input     : .env settings, knowledge/samples/*.txt
#   Output    : rows in users/roles/permissions/report_templates/embedding_models, indexed sample
#               documents
#   Used by   : `migrate` service command; tests (conftest)
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Idempotent bootstrap run by the ``migrate`` service after ``alembic upgrade head``.

* seeds permissions, system roles and the bootstrap admin user,
* seeds report templates,
* registers the active embedding model,
* (development only, when ALLOW_MOCK_SERVICES=true) ingests the sample knowledge base.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import worker_session
from app.core.logging import configure_logging, get_logger
from app.models import Permission, ReportTemplate, Role, User
from app.reporting.spec import REPORT_TITLES
from app.security.passwords import hash_password
from app.security.permissions import DEFAULT_ROLES, PERMISSION_DESCRIPTIONS

log = get_logger("bootstrap")


async def seed_rbac() -> None:
    s = get_settings()
    async with worker_session() as db:
        perms = {p.code: p for p in (await db.execute(select(Permission))).scalars()}
        new_codes: set[str] = set()
        for code, desc in PERMISSION_DESCRIPTIONS.items():
            if code not in perms:
                perms[code] = Permission(code=code, description=desc)
                db.add(perms[code])
                new_codes.add(code)
        await db.flush()
        for name, (desc, codes) in DEFAULT_ROLES.items():
            role = (await db.execute(select(Role).where(Role.name == name))).scalar_one_or_none()
            if role is None:
                role = Role(name=name, description=desc, is_system=True, permissions=[perms[c] for c in codes])
                db.add(role)
            elif name == "admin":
                role.permissions = list(perms.values())  # admin always has every permission
            elif new_codes & set(codes):
                # A permission introduced by an upgrade joins the system roles that list it by default.
                # Only newly created codes are added, so permissions an admin removed stay removed.
                await db.refresh(role, attribute_names=["permissions"])
                role.permissions = [*role.permissions, *(perms[c] for c in sorted(new_codes & set(codes)))]
        await db.flush()
        admin_role = (await db.execute(select(Role).where(Role.name == "admin"))).scalar_one()
        email = s.bootstrap_admin_email.lower()
        admin = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if admin is None:
            db.add(User(email=email, display_name="Administrator", auth_source="local", all_sites=True,
                        password_hash=hash_password(s.bootstrap_admin_password), roles=[admin_role]))
            log.info("bootstrap_admin_created", email=email)
        for key, title in REPORT_TITLES.items():
            if (await db.execute(select(ReportTemplate).where(ReportTemplate.key == key.value))).scalar_one_or_none() is None:
                db.add(ReportTemplate(key=key.value, name=title, description=f"{title} generated from CMS data",
                                      sections=["summary", "kpis", "charts", "findings", "incidents", "resolutions",
                                                "recommendations", "data_quality", "references"]))


async def seed_embedding_model() -> None:
    from app.rag.embeddings import ensure_active_embedding_model
    from app.rag.ingestion import ensure_embeddings_for_active_model

    async with worker_session() as db:
        model = await ensure_active_embedding_model(db)
        log.info("embedding_model_active", name=model.name, dimension=model.dimension)
        # After an embedding-model switch, embed existing current chunks for the new model so
        # retrieval keeps working without a manual "Reindex all".
        backfilled = await ensure_embeddings_for_active_model(db)
        if backfilled:
            log.info("embeddings_backfilled", chunks=backfilled, model=model.name)


async def ingest_samples(directory: Path) -> None:
    from app.rag.ingestion import index_version, register_upload

    files = sorted(directory.glob("*.txt"))
    for f in files:
        async with worker_session() as db:
            outcome = await register_upload(db, filename=f.name, data=f.read_bytes(), uploaded_by=None)
            if outcome.status in {"created", "new_version"} and outcome.version_id:
                stats = await index_version(db, outcome.version_id)
                log.info("sample_ingested", file=f.name, **stats)
            else:
                log.info("sample_skipped", file=f.name, status=outcome.status)


async def main(samples: str | None) -> None:
    configure_logging(get_settings().log_level, get_settings().log_json)
    await seed_rbac()
    await seed_embedding_model()
    s = get_settings()
    if samples and s.mock_allowed():
        await ingest_samples(Path(samples))
    elif samples:
        log.info("sample_ingestion_skipped", reason="ALLOW_MOCK_SERVICES is false")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", default=None, help="Directory of sample .txt knowledge files (dev only)")
    args = parser.parse_args()
    try:
        asyncio.run(main(args.samples))
    except Exception as exc:
        log.exception("bootstrap_failed", error=str(exc))
        sys.exit(1)
