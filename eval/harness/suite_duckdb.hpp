// SCAFFOLDING
// The DuckDB side of the test-suite format (suite.hpp): the reference engine's query runners and the
// spec validation.  Included by the harnesses that run DuckDB; engine harnesses over another
// engine's client use suite.hpp alone.
#pragma once

#include <iostream>

#include "duckdb.hpp"
#include "duckdb/main/materialized_query_result.hpp"
#include "eval/harness/suite.hpp"

namespace accelerator_codegen::suite {

inline std::unique_ptr<duckdb::MaterializedQueryResult> Q(duckdb::Connection &c, const std::string &sql) {
  auto r = c.Query(sql);
  Require(r && !r->HasError(), (r ? r->GetError() : "query failed") + ": " + sql);
  return r;
}

inline std::string Cell(const duckdb::Value &v) { return v.IsNull() ? "NULL" : v.ToString(); }

inline Rows Collect(duckdb::QueryResult &r) {
  auto &m = dynamic_cast<duckdb::MaterializedQueryResult &>(r);
  Rows rows;
  for (duckdb::idx_t i = 0; i < m.RowCount(); ++i) {
    std::vector<std::string> row;
    for (duckdb::idx_t c = 0; c < m.ColumnCount(); ++c)
      row.push_back(Cell(m.GetValue(c, i)));
    rows.push_back(std::move(row));
  }
  return rows;
}

// The query with its parameters (the tuple's literals, evaluated by DuckDB).
inline Rows RunQuery(duckdb::Connection &c, const std::string &query_sql, const std::string &tuple) {
  duckdb::vector<duckdb::Value> values;
  if (!tuple.empty()) {
    auto t = Q(c, "SELECT " + tuple);
    for (duckdb::idx_t i = 0; i < t->ColumnCount(); ++i)
      values.push_back(t->GetValue(i, 0));
  }
  auto stmt = c.Prepare(query_sql);
  Require(stmt && !stmt->HasError(), stmt ? stmt->GetError() : "prepare failed");
  auto r = stmt->Execute(values, false);
  Require(r && !r->HasError(), r ? r->GetError() : "query failed");
  return Collect(*r);
}

// The bounds query's candidates (float_bounds.hpp), at the connection's snapshot.
inline float_bounds::Probe RunProbe(duckdb::Connection &c, const std::string &bounds_sql, const std::string &tuple) {
  Q(c, float_bounds::kPrelude);
  duckdb::vector<duckdb::Value> values;
  if (!tuple.empty()) {
    auto t = Q(c, "SELECT " + tuple);
    for (duckdb::idx_t i = 0; i < t->ColumnCount(); ++i)
      values.push_back(t->GetValue(i, 0));
  }
  auto stmt = c.Prepare(bounds_sql);
  Require(stmt && !stmt->HasError(), stmt ? stmt->GetError() : "prepare failed");
  auto r = stmt->Execute(values, false);
  Require(r && !r->HasError(), r ? r->GetError() : "bounds query failed");
  return {r->names, Collect(*r)};
}

inline Rows RunAccel(duckdb::Connection &c, const std::string &function, const std::string &tuple) {
  auto r = Q(c, "SELECT * FROM " + function + "(" + tuple + ")");
  return Collect(*r);
}

inline Ordering MakeOrdering(duckdb::Connection &c, const std::string &sql, const std::vector<std::string> &tuples) {
  return MakeOrdering(sql, [&]() -> std::vector<std::string> {
    auto stmt = c.Prepare(sql);
    if (!stmt || stmt->HasError())
      return {};
    auto names = stmt->GetNames();
    // A parameter whose type only its value decides (e.g. `SUM(x) * $2`) leaves the statement
    // unbound until it runs: its output names are placeholders ("unknown") until then, so take
    // them from a run with the first tuple DuckDB can evaluate.
    if (!stmt->GetStatementProperties().bound_all_parameters)
      for (const auto &tuple : tuples) {
        try {
          duckdb::vector<duckdb::Value> values;
          if (!tuple.empty()) {
            auto t = Q(c, "SELECT " + tuple);
            for (duckdb::idx_t i = 0; i < t->ColumnCount(); ++i)
              values.push_back(t->GetValue(i, 0));
          }
          auto r = stmt->Execute(values, false);
          if (!r || r->HasError())
            continue;
          names = r->names;
          break;
        } catch (const std::exception &) {
        }
      }
    return std::vector<std::string>(names.begin(), names.end());
  });
}


// The spec runs on the database: no accelerator needed (the suite is written before the accelerator).
// Setup runs, every tuple evaluates, and every transaction applies, rolls back to the state before it,
// and applies again in sequence (committed).  Per transaction: how many tuples' answers it changes
// (a transaction that changes none can catch no stale maintenance).
inline int Validate(const std::string &path, const Spec &spec, const std::string &query_sql,
                    const std::string &schema_sql, std::ostream &out = std::cout) {
  duckdb::DuckDB db(path);
  duckdb::Connection c(db);
  std::vector<std::string> errors;
  auto run = [&](const std::string &what, const std::string &sql) {
    auto r = c.Query(sql);
    if (!r || r->HasError())
      errors.push_back(what + ": " + (r ? r->GetError() : std::string("failed")));
  };
  if (!schema_sql.empty())
    run("schema constraints", schema_sql);
  if (!spec.setup.empty())
    run("setup.sql", spec.setup);
  const auto ordering = MakeOrdering(c, query_sql, spec.params);
  // the same answer, up to the order and LIMIT cut that ties leave open
  // the bounds query (VERUS_KIT_BOUNDS_SQL) must admit the reference's own answer
  const char *bounds_file = std::getenv("VERUS_KIT_BOUNDS_SQL");
  const std::string bounds_sql = bounds_file && *bounds_file ? ReadFile(bounds_file) : std::string();
  // (with rounded DOUBLE aggregates the reference itself varies from run to run: an admissible answer counts as the same)
  auto same = [&](std::size_t k, const Rows &a, const Rows &b) {
    if (CompareOrdered(ordering, a, b, [&] { return RunQuery(c, ordering.unlimited_sql, spec.params[k]); }) == 0)
      return true;
    return !bounds_sql.empty() && float_bounds::Judge(query_sql, RunProbe(c, bounds_sql, spec.params[k]), a).empty();
  };
  auto answers = [&](std::vector<Rows> &out) {
    out.clear();
    for (const auto &t : spec.params) {
      try {
        out.push_back(RunQuery(c, query_sql, t));
      } catch (const std::exception &) {
        out.emplace_back(); // reported once, below
      }
    }
  };
  int nonempty = 0;
  std::string tuple_rows = "[";
  std::vector<Rows> before;
  for (const auto &t : spec.params) {
    try {
      const auto rows = RunQuery(c, query_sql, t);
      if (!bounds_sql.empty())
        if (const auto why = float_bounds::Judge(query_sql, RunProbe(c, bounds_sql, t), rows); !why.empty())
          errors.push_back("params " + t + ": the reference answer is not admissible by the bounds query: " + why);
      nonempty += !rows.empty();
      tuple_rows += std::string(before.empty() ? "" : ",") + std::to_string(rows.size());
      before.push_back(rows);
    } catch (const std::exception &e) {
      errors.push_back("params " + t + ": " + e.what());
      tuple_rows += std::string(before.empty() ? "" : ",") + "-1";
      before.emplace_back();
    }
  }
  int txn_errors = 0;
  std::string effects = "[";
  for (std::size_t i = 0; i < spec.txns.size(); ++i) {
    // rolled back: applied inside a transaction and undone
    c.BeginTransaction();
    auto r = c.Query(spec.txns[i]);
    const bool applies = r && !r->HasError();
    c.Rollback();
    std::string problem = applies ? "" : (r ? r->GetError() : std::string("failed"));
    std::vector<Rows> now;
    if (applies) {
      answers(now);
      for (std::size_t k = 0; k < now.size() && problem.empty(); ++k)
        if (!same(k, now[k], before[k]))
          problem = "the answer to " + spec.params[k] + " differs after the rollback: " + RowsJson(now[k], 2) +
                    " vs " + RowsJson(before[k], 2);
    }
    // committed, in sequence: a transaction is checked on the state the ones before it leave (a subquery
    // that finds a row on the original data may find none later)
    int changed = 0;
    if (problem.empty() && !IsRollbackTxn(spec.txns[i])) {
      c.BeginTransaction();
      auto applied = c.Query(spec.txns[i]);
      if (!applied || applied->HasError()) {
        problem = applied ? applied->GetError() : std::string("failed");
        c.Rollback();
      } else {
        c.Commit();
        answers(now);
        for (std::size_t k = 0; k < now.size(); ++k)
          changed += !same(k, now[k], before[k]);
        before = now;
      }
    }
    if (!problem.empty()) {
      ++txn_errors;
      if (errors.size() < 20)
        errors.push_back("txn " + std::to_string(i) + " (" + spec.txn_names[i] + "): " + problem);
    }
    effects += std::string(i ? "," : "") + "{\"txn\":" + Json(spec.txn_names[i]) + ",\"changes_answers_of\":" +
               std::to_string(changed) + "}";
  }
  std::string ej = "[";
  for (std::size_t i = 0; i < errors.size(); ++i)
    ej += (i ? "," : "") + Json(errors[i]);
  out << "{\"mode\":\"validate\",\"params\":" << spec.params.size() << ",\"params_nonempty\":" << nonempty << ",\"tuple_rows\":" << tuple_rows << "]"
            << ",\"txns\":" << spec.txns.size() << ",\"bench_txns\":" << spec.bench_txns.size()
            << ",\"txn_errors\":" << txn_errors << ",\"txn_effects\":" << effects << "],\"errors\":" << ej << "]}"
            << std::endl;
  return errors.empty() ? 0 : 1;
}

} // namespace accelerator_codegen::suite
