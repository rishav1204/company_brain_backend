"""Switch stored embeddings to the configured provider and size (for example OpenAI 1536 -> Voyage 1024).

Vectors from different models cannot be compared, so every stored vector is replaced:
  1. checks the configured provider returns a vector of EMBEDDING_DIMENSIONS (one small paid call);
  2. resizes each vector column to EMBEDDING_DIMENSIONS, clearing the old vectors, and rebuilds its index;
  3. re-embeds every row whose text is stored (document chunks and memory entries).
documents.semantic_embeddings keeps no text: those rows stay empty (vector search skips them) until a
document is processed again.

Set EMBEDDING_PROVIDER, VOYAGE_API_KEY and EMBEDDING_DIMENSIONS in backend/apps/api/.env first, then:
    python backend/scripts/switch_embeddings.py            # dry run: what would change
    python backend/scripts/switch_embeddings.py --apply
Step 3 can be re-run on its own (--reembed-only) if it stops part-way; it only fills empty vectors.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
sys.path.insert(0, str(API_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(API_ROOT / ".env")

import os  # noqa: E402

import psycopg  # noqa: E402

# (table, text query for rows still missing a vector: id, org_id, text)
TABLES = {
    "public.document_chunks": "SELECT id::text, org_id::text, content FROM public.document_chunks WHERE embedding IS NULL",
    "documents.semantic_chunks": "SELECT id::text, org_id::text, content FROM documents.semantic_chunks WHERE embedding IS NULL",
    "finance_os.memory_embeddings": (
        "SELECT e.id::text, e.org_id::text, m.title || E'\\n' || m.content FROM finance_os.memory_embeddings e "
        "JOIN finance_os.memory_entries m ON m.id = e.memory_id WHERE e.embedding IS NULL"
    ),
    "documents.semantic_embeddings": None,  # no stored text
}


def _dims(cur, table: str) -> int | None:
    schema, name = table.split(".")
    cur.execute(
        "SELECT a.atttypmod FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s AND a.attname = 'embedding'",
        (schema, name),
    )
    row = cur.fetchone()
    return int(row[0]) if row else None


def resize(conn, table: str, dims: int) -> None:
    schema, name = table.split(".")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = %s "
            "AND indexdef ILIKE '%%(embedding %%'",
            (schema, name),
        )
        indexes = cur.fetchall()
        for index_name, _ in indexes:
            cur.execute(f'DROP INDEX IF EXISTS "{schema}"."{index_name}"')
        cur.execute(f"UPDATE {table} SET embedding = NULL WHERE embedding IS NOT NULL")
        cur.execute(f"ALTER TABLE {table} ALTER COLUMN embedding TYPE vector({dims})")
        for _, definition in indexes:
            cur.execute(definition)
    conn.commit()


def reembed(conn, table: str, query: str) -> tuple[int, int]:
    from app.services.llm_provider import llm_provider

    with conn.cursor() as cur:
        cur.execute(query)
        rows = cur.fetchall()
    done = failed = 0
    for row_id, org_id, text in rows:
        try:
            vector = llm_provider.generate_embedding(org_id, (text or "")[:8000])
        except Exception as exc:
            failed += 1
            print(f"  {table} {row_id}: {str(exc)[:120]}")
            continue
        with conn.cursor() as cur:
            cur.execute(f"UPDATE {table} SET embedding = %s::vector WHERE id = %s::uuid", (str(vector), row_id))
        conn.commit()
        done += 1
    return done, failed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--reembed-only", action="store_true")
    args = parser.parse_args()

    from app.core.config import settings
    from app.services.llm_provider import llm_provider

    dims = int(settings.embedding_dimensions)
    print(f"provider={settings.embedding_provider} model="
          f"{settings.voyage_embedding_model if settings.embedding_provider == 'voyage' else settings.retrieval_embedding_model} dims={dims}")
    dsn = os.environ.get("POSTGRES_ADMIN_DSN") or os.environ.get("POSTGRES_DSN") or ""
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            plan = []
            for table in TABLES:
                cur.execute(f"SELECT count(*), count(embedding) FROM {table}")
                total, with_vector = cur.fetchone()
                plan.append((table, _dims(cur, table), total, with_vector))
        for table, current, total, with_vector in plan:
            print(f"  {table}: vector({current}), {total} rows, {with_vector} with a vector")
        if not args.apply and not args.reembed_only:
            print("Dry run. Re-run with --apply to resize and re-embed.")
            return 0
        if not llm_provider.embedding_ready():
            print("The embedding provider is not configured (EMBEDDING_PROVIDER / API key / AI_ENABLED).")
            return 1
        probe_org = next((r[0] for r in conn.execute("SELECT id::text FROM core.organizations LIMIT 1")), None)
        probe = llm_provider.generate_embedding(probe_org, "provider check")  # raises if the size is wrong
        print(f"Provider check: {len(probe)} numbers.")
        if args.apply:
            for table, current, _, _ in plan:
                if current != dims:
                    resize(conn, table, dims)
                    print(f"  resized {table} to vector({dims})")
        for table, query in TABLES.items():
            if query:
                done, failed = reembed(conn, table, query)
                print(f"  {table}: re-embedded {done}, failed {failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
