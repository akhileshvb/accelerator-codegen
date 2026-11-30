// GENERATED BACKEND — PostgreSQL query catalog registry.
// Names no query: each query registers its entry from
// accelerators/{bench}/q{N}/postgres/aux/register.cpp (PostgresQueryCatalogRegistrar).
#pragma once

#include <cstdint>
#include <functional>
#include <string>
#include <vector>

#include "substrate/aux/core/aux_types.hpp"

namespace accelerator_codegen::aux_state::engine::postgres {

struct PostgresSharedQueryArguments {
  std::vector<core::AuxValue> values;
};

struct PostgresSharedQueryCatalogEntry {
  int query_id = 0;
  const char *workload_name = nullptr;
  const char *accelerator_id = nullptr;
  const char *base_sql = nullptr;
  const char *accelerator_sql = nullptr;
  const char *aux_sql = nullptr;
  // The query for any arguments, answering a read the state cannot serve:
  // $n is the n-th function argument (typed as the function declares it).
  const char *fallback_sql = nullptr;
};

// Plain function (defined in query_catalog.cpp, function-local storage); safe
// to call from static initialisers of any translation unit.
void RegisterPostgresQuery(const PostgresSharedQueryCatalogEntry &entry);

struct PostgresQueryCatalogRegistrar {
  explicit PostgresQueryCatalogRegistrar(const PostgresSharedQueryCatalogEntry &entry) {
    RegisterPostgresQuery(entry);
  }
};

// DDL that creates the query's SQL-visible functions (and row types), as one or more `;`-separated statements,
// each preceded by its own DROP ... IF EXISTS. The module runs every registered text in accel_register_queries().
struct PostgresQuerySql {
  const char *workload;
  int query_id;
  const char *sql;
};

void RegisterPostgresQuerySql(PostgresQuerySql entry);

struct PostgresQuerySqlRegistrar {
  explicit PostgresQuerySqlRegistrar(PostgresQuerySql entry) { RegisterPostgresQuerySql(entry); }
};

// The registered texts, ordered by workload and query id.
std::vector<PostgresQuerySql> PostgresQuerySqlEntries();

const PostgresSharedQueryCatalogEntry &LookupPostgresQuery(const std::string &workload_name,
                                                            int query_id);

// nullptr if no query registered under `accelerator_id`.
const PostgresSharedQueryCatalogEntry *FindPostgresQueryByAccelerator(const std::string &accelerator_id);

std::vector<int> PostgresQueriesForWorkload(const std::string &workload_name);

} // namespace accelerator_codegen::aux_state::engine::postgres
