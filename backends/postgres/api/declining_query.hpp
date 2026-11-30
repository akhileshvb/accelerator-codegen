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

inline bool Bound(const DecliningQuery &query) { return !query.binding.empty() && query.binding.size() == query.argument_types.size(); }

// A query with neither default arguments nor a $n template is one instance: the function also has a form of no
// arguments, answering it.
inline bool SingleInstance(const DecliningQuery &query) { return !Bound(query) && query.base_sql.find('$') == std::string::npos; }

// The entry point a harness calls: with the default arguments, with $1 ... $n (a template without a default
// binding), or with none (a single instance).
inline std::string Call(const DecliningQuery &query, const std::vector<std::string> &types) {
  std::vector<std::string> arguments;
  for (std::size_t i = 0; !SingleInstance(query) && i < types.size(); ++i)
    arguments.push_back(Bound(query) ? "CAST(" + Quoted(query.binding[i]) + " AS " + types[i] + ")" : "$" + std::to_string(i + 1));
  return "SELECT * FROM " + query.table_function + "(" + Join(arguments) + ")";
}

// The function is plain SQL over the fallback query. Its result columns are the query's own: read from a view of
// the query with NULLs for the arguments.
inline std::string FunctionSql(const DecliningQuery &query, const std::vector<std::string> &types) {
  const std::string list = Join(types);
  std::vector<std::string> quoted_types;
  for (const auto &type : types) quoted_types.push_back(Quoted(type));
  return "DO $declining$\n"
         "DECLARE\n"
         "  existing record;\n"
         "  fallback text := $fallback$" + query.fallback_sql + "$fallback$;\n"
         "  probe text := fallback;\n"
         "  types text[] := ARRAY[" + (types.empty() ? "]::text[]" : Join(quoted_types) + "]") + ";\n"
         "  columns text;\n"
         "BEGIN\n"
         "  FOR existing IN SELECT oid::regprocedure AS signature FROM pg_proc WHERE proname = '" + query.table_function + "' LOOP\n"
         "    EXECUTE 'DROP FUNCTION ' || existing.signature || ' CASCADE';\n"
         "  END LOOP;\n"
         "  FOR i IN REVERSE " + std::to_string(types.size()) + "..1 LOOP\n"
         "    probe := replace(probe, '$' || i, 'CAST(NULL AS ' || types[i] || ')');\n"
         "  END LOOP;\n"
         "  EXECUTE 'CREATE TEMP VIEW accel_declining_probe AS ' || probe;\n"
         "  SELECT string_agg(format('%I %s', attname, format_type(atttypid, atttypmod)), ', ' ORDER BY attnum) INTO columns\n"
         "    FROM pg_attribute WHERE attrelid = 'accel_declining_probe'::regclass AND attnum > 0;\n"
         "  DROP VIEW accel_declining_probe;\n"
         "  EXECUTE format('CREATE FUNCTION " + query.table_function + "(" + list + ") RETURNS TABLE (%s) STABLE LANGUAGE sql AS %L',\n"
         "                 columns, fallback);\n" +
         (SingleInstance(query)
              ? "  EXECUTE format('CREATE FUNCTION " + query.table_function + "() RETURNS TABLE (%s) STABLE LANGUAGE sql AS %L',\n"
                "                 columns, $instance$" + query.base_sql + "$instance$);\n"
              : std::string()) +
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
