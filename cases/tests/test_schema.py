from sqlalchemy import UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from recoup_cases import models  # noqa: F401  (registers the tables)
from recoup_cases.db import Base

EXPECTED_TABLES = {
    "users",
    "customers",
    "customer_identities",
    "customer_facts",
    "cases",
    "case_timeline",
    "actions",
    "idempotency_keys",
    "ingest_batches",
    "unmatched_records",
    "mapping_rules",
    "recommendations",
    "llm_calls",
    "policy_versions",
    "audit_events",
}


def _uniques(table: str) -> set[tuple[str, ...]]:
    return {
        tuple(c.name for c in con.columns)
        for con in Base.metadata.tables[table].constraints
        if isinstance(con, UniqueConstraint)
    }


def test_all_tables_exist_and_have_tenant_id() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    for table in Base.metadata.tables.values():
        assert "tenant_id" in table.c, table.name
        assert not table.c.tenant_id.nullable, table.name


def test_natural_key_constraints() -> None:
    assert ("tenant_id", "source", "id_type", "external_id") in _uniques("customer_identities")
    assert ("tenant_id", "source", "source_ref") in _uniques("customer_facts")
    assert ("tenant_id", "provider", "invoice_id") in _uniques("cases")
    assert "idempotency_key" in Base.metadata.tables["actions"].c
    assert "version" in Base.metadata.tables["cases"].c
    live = next(
        i
        for i in Base.metadata.tables["policy_versions"].indexes
        if i.name == "uq_policy_versions_live"
    )
    assert live.unique


def test_ddl_compiles_for_postgres() -> None:
    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        str(CreateTable(table).compile(dialect=dialect))
        for index in table.indexes:
            str(CreateIndex(index).compile(dialect=dialect))
