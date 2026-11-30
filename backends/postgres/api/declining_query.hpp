// GENERATED BACKEND
#pragma once

// A query registered with no accelerator behind it: the catalog entry (the query's SQL, its fallback) and the SQL
// function exist, and the function answers every call from the fallback SQL. The pipeline scaffolds a query's
// aux/register.cpp with one of these before the query's tests are written; the implementation replaces it with the
// real registration (api/catalog/query_catalog.hpp: the catalog entry and the SQL registrar).

#include <deque>
#include <string>
#include <vector>

#include "backends/postgres/api/catalog/query_catalog.hpp"

namespace accelerator_codegen::aux_state::engine::postgres {

struct DecliningQuery {
  int query_id = 0;
  std::string workload_name; // the benchmark, as its workload names it
  std::string accelerator_id;
  std::string table_function;
  std::vector<std::string> argument_types; // SQL type names of the function's arguments
  std::string base_sql;                    // the query with its default arguments, or a $n template (no default binding)
  std::string fallback_sql;                // the query for any arguments: $n is the n-th argument
  std::vector<std::string> tables;         // the tables the query reads
  std::vector<std::string> binding;        // the default arguments, as text
};

namespace declining_detail {

inline std::string PostgresType(const std::string &name) {
  if (name == "VARCHAR") return "TEXT";
  if (name == "DOUBLE") return "DOUBLE PRECISION";
  if (name == "DECIMAL") return "NUMERIC";
  return name;
}

inline std::string Quoted(const std::string &text) {
  std::string out = "'";
  for (const char c : text) out += c == '\'' ? std::string("''") : std::string(1, c);
  return out + "'";
}

inline std::string Join(const std::vector<std::string> &parts, const std::string &separator = ", ") {
  std::string out;
  for (std::size_t i = 0; i < parts.size(); ++i) out += (i ? separator : "") + parts[i];
  return out;
}

// SELECT * FROM <function>(<default arguments, or $1 ... $n>): the entry point a harness binds the arguments to.
inline std::string Call(const DecliningQuery &query, const std::vector<std::string> &types) {
  std::vector<std::string> arguments;
  for (std::size_t i = 0; i < types.size(); ++i)
    arguments.push_back(query.binding.size() == types.size()
                            ? "CAST(" + Quoted(query.binding[i]) + " AS " + types[i] + ")"
                            : "$" + std::to_string(i + 1));
  return "SELECT * FROM " + query.table_function + "(" + Join(arguments) + ")";
}

// The function is plain SQL over the fallback query. Its result columns are the query's own: read from a view of
// the query with NULLs for the arguments.
inline std::string FunctionSql(const DecliningQuery &query, const std::vector<std::string> &types) {
  const std::string list = Join(types);
  std::vector<std::string> quoted_types;
  for (const auto &type : types) quoted_types.push_back(Quoted(type));
  return "DROP FUNCTION IF EXISTS " + query.table_function + " CASCADE;\n"
         "DO $declining$\n"
         "DECLARE\n"
         "  fallback text := $fallback$" + query.fallback_sql + "$fallback$;\n"
         "  probe text := fallback;\n"
         "  types text[] := ARRAY[" + (types.empty() ? "]::text[]" : Join(quoted_types) + "]") + ";\n"
         "  columns text;\n"
         "BEGIN\n"
         "  FOR i IN REVERSE " + std::to_string(types.size()) + "..1 LOOP\n"
         "    probe := replace(probe, '$' || i, 'CAST(NULL AS ' || types[i] || ')');\n"
         "  END LOOP;\n"
         "  EXECUTE 'CREATE TEMP VIEW accel_declining_probe AS ' || probe;\n"
         "  SELECT string_agg(format('%I %s', attname, format_type(atttypid, atttypmod)), ', ' ORDER BY attnum) INTO columns\n"
         "    FROM pg_attribute WHERE attrelid = 'accel_declining_probe'::regclass AND attnum > 0;\n"
         "  DROP VIEW accel_declining_probe;\n"
         "  EXECUTE format('CREATE FUNCTION " + query.table_function + "(" + list + ") RETURNS TABLE (%s) STABLE LANGUAGE sql AS %L',\n"
         "                 columns, fallback);\n"
         "END $declining$;\n";
}

} // namespace declining_detail

struct DecliningQueryRegistrar {
  explicit DecliningQueryRegistrar(const DecliningQuery &query) {
    static std::deque<std::string> storage; // the catalog keeps pointers
    std::vector<std::string> types;
    for (const auto &type : query.argument_types) types.push_back(declining_detail::PostgresType(type));
    const auto keep = [](std::string text) { return storage.emplace_back(std::move(text)).c_str(); };
    const char *call = keep(declining_detail::Call(query, types));
    RegisterPostgresQuery({query.query_id, keep(query.workload_name), keep(query.accelerator_id), keep(query.base_sql),
                           call, call, keep(query.fallback_sql)});
    RegisterPostgresQuerySql({keep(query.workload_name), query.query_id, keep(declining_detail::FunctionSql(query, types))});
  }
};

} // namespace accelerator_codegen::aux_state::engine::postgres
