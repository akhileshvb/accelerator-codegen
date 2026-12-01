#pragma once

// Workload-generic Postgres harness kit: libpq connections, the registered query's SQL pair, the frozen suite's
// tuples and transactions, private database copies, result comparison.

#include <libpq-fe.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include "backends/postgres/api/catalog/query_catalog.hpp"
#include "eval/harness/suite.hpp"

#ifndef ACCEL_BENCHMARK_NAME
#define ACCEL_BENCHMARK_NAME ""
#endif
#ifndef ACCEL_SOURCE_DIR
#define ACCEL_SOURCE_DIR "."
#endif

namespace accelerator_codegen::postgres_harness {

namespace fs = std::filesystem;
using Entry = aux_state::engine::postgres::PostgresSharedQueryCatalogEntry;
using Rows = std::vector<std::vector<std::string>>;
using Tuple = std::vector<std::string>;

inline void Require(bool ok, const std::string &message) {
  if (!ok) throw std::runtime_error(message);
}

inline std::string Env(const char *name, const std::string &fallback = "") {
  const char *value = std::getenv(name);
  return value && *value ? value : fallback;
}

inline int EnvInt(const char *name, int fallback) {
  const auto value = Env(name);
  return value.empty() ? fallback : std::stoi(value);
}

inline std::string Benchmark() {
  if (std::string(ACCEL_BENCHMARK_NAME).size()) return ACCEL_BENCHMARK_NAME;
  return Env("ACCEL_AUX_BENCHMARK");
}

inline const Entry &Lookup(int query) {
  return aux_state::engine::postgres::LookupPostgresQuery(Benchmark(), query);
}

class Connection {
public:
  explicit Connection(const std::string &database) {
    conn_ = PQconnectdb(("dbname=" + database).c_str());
    if (PQstatus(conn_) != CONNECTION_OK) {
      const std::string message = PQerrorMessage(conn_);
      PQfinish(conn_);
      throw std::runtime_error("connect " + database + ": " + message);
    }
  }
  ~Connection() { PQfinish(conn_); }
  Connection(const Connection &) = delete;
  Connection &operator=(const Connection &) = delete;

  // One result set as text, NULL as "\N"; the last statement's when `sql` holds several.
  Rows Exec(const std::string &sql) {
    PGresult *result = PQexec(conn_, sql.c_str());
    const auto status = PQresultStatus(result);
    if (status != PGRES_TUPLES_OK && status != PGRES_COMMAND_OK) {
      const std::string message = PQresultErrorMessage(result);
      PQclear(result);
      throw std::runtime_error("SQL failed: " + message + "\n" + sql.substr(0, 400));
    }
    Rows rows;
    for (int i = 0; i < PQntuples(result); ++i) {
      Tuple row;
      for (int j = 0; j < PQnfields(result); ++j)
        row.push_back(PQgetisnull(result, i, j) ? "\\N" : PQgetvalue(result, i, j));
      rows.push_back(std::move(row));
    }
    PQclear(result);
    return rows;
  }

  // The output column names of the query `sql`.
  Tuple ColumnNames(const std::string &sql) {
    PGresult *result = PQexec(conn_, ("SELECT * FROM (" + sql + ") AS q LIMIT 0").c_str());
    const auto status = PQresultStatus(result);
    if (status != PGRES_TUPLES_OK) {
      const std::string message = PQresultErrorMessage(result);
      PQclear(result);
      throw std::runtime_error("SQL failed: " + message + "\n" + sql.substr(0, 400));
    }
    Tuple names;
    for (int j = 0; j < PQnfields(result); ++j) names.push_back(PQfname(result, j));
    PQclear(result);
    return names;
  }

  // The declared argument types, in order, of the SQL function `name` (of its longest signature).
  Tuple ArgumentTypes(const std::string &name) {
    const auto rows = Exec("SELECT format_type(t, NULL) FROM unnest((SELECT proargtypes::oid[] FROM pg_proc WHERE proname = '" +
                           name + "' ORDER BY pronargs DESC LIMIT 1)) WITH ORDINALITY u(t, n) ORDER BY n");
    Tuple types;
    for (const auto &row : rows) types.push_back(row.at(0));
    return types;
  }

  struct Counts {
    long hit = 0, rebuilt = 0, fallback = 0;
  };
  // This session's accelerated reads by how they were answered.
  Counts ReadCounts() {
    const auto text = Exec("SELECT accel_get_execute_counts()").at(0).at(0);
    Counts counts;
    std::sscanf(text.c_str(), "hit=%ld rebuilt_on_read=%ld fallback=%ld", &counts.hit, &counts.rebuilt, &counts.fallback);
    return counts;
  }

  // The states this database's shard workers have built.
  long StateBuilds() {
    const auto text = Exec("SELECT accel_shard_stats()").at(0).at(0);
    const auto at = text.find("builds=");
    return at == std::string::npos ? 0 : std::atol(text.c_str() + at + 7);
  }

private:
  PGconn *conn_;
};

inline std::string InstanceDatabase() {
  const auto name = Env("ACCEL_PG_DB");
  Require(!name.empty(), "ACCEL_PG_DB is not set; run through host.sh");
  return name;
}

// A private copy of the instance's database for a harness that writes; dropped with it.
class DatabaseCopy {
public:
  DatabaseCopy() {
    const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
    name_ = "accel_h" + std::to_string(::getpid()) + "_" + std::to_string(stamp % 100000);
    Connection admin("postgres");
    admin.Exec("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE backend_type = 'accel shard worker' "
               "AND datname = '" + InstanceDatabase() + "'");  // a worker of the template's own (restarted on demand) blocks the copy
    for (int attempt = 0;; ++attempt) {  // the template must be idle while it is copied
      try {
        admin.Exec("CREATE DATABASE " + name_ + " TEMPLATE " + InstanceDatabase() + " STRATEGY file_copy");
        return;
      } catch (const std::exception &error) {
        if (attempt >= 120 || std::string(error.what()).find("being accessed") == std::string::npos) throw;
        std::this_thread::sleep_for(std::chrono::milliseconds(500));
      }
    }
  }
  ~DatabaseCopy() {
    try {
      Connection run(name_);
      run.Exec("SELECT accel_stop_shard_workers()");  // the workers hold the database
    } catch (const std::exception &) {
    }
    try {
      Connection admin("postgres");
      admin.Exec("DROP DATABASE IF EXISTS " + name_ + " WITH (FORCE)");
    } catch (const std::exception &error) {
      std::cerr << "drop " << name_ << ": " << error.what() << '\n';
    }
  }
  DatabaseCopy(const DatabaseCopy &) = delete;
  DatabaseCopy &operator=(const DatabaseCopy &) = delete;
  const std::string &Name() const { return name_; }

private:
  std::string name_;
};

inline std::string ReadFile(const fs::path &path) {
  std::ifstream in(path);
  if (!in) throw std::runtime_error("cannot read " + path.string());
  std::ostringstream out;
  out << in.rdbuf();
  return out.str();
}

// A SQL expression list ("'BUILDING', DATE '1995-03-15'") split at its top-level commas.
inline Tuple SplitTuple(const std::string &line) {
  Tuple values;
  bool quoted = false;
  int depth = 0;
  std::size_t start = 0;
  for (std::size_t i = 0; i < line.size(); ++i) {
    const char ch = line[i];
    if (ch == '\'') {
      if (quoted && i + 1 < line.size() && line[i + 1] == '\'') ++i;
      else quoted = !quoted;
    } else if (!quoted && ch == '(') {
      ++depth;
    } else if (!quoted && ch == ')') {
      --depth;
    } else if (!quoted && depth == 0 && ch == ',') {
      values.push_back(line.substr(start, i - start));
      start = i + 1;
    }
  }
  values.push_back(line.substr(start));
  for (auto &value : values) {
    const auto first = value.find_first_not_of(" \t\r\n");
    const auto last = value.find_last_not_of(" \t\r\n");
    value = first == std::string::npos ? "" : value.substr(first, last - first + 1);
  }
  return values;
}

inline std::vector<Tuple> ReadTuples(const fs::path &file) {
  std::vector<Tuple> tuples;
  std::istringstream input(ReadFile(file));
  for (std::string line; std::getline(input, line);) {
    const auto first = line.find_first_not_of(" \t\r\n");
    if (first == std::string::npos || line.compare(first, 2, "--") == 0) continue;
    tuples.push_back(SplitTuple(line));
  }
  return tuples;
}

// `sql` with each $n replaced by the n-th value of `values`.
inline std::string BindSql(const std::string &sql, const Tuple &values) {
  std::string out;
  bool quoted = false;
  for (std::size_t i = 0; i < sql.size();) {
    if (sql[i] == '\'') {
      out.push_back(sql[i]);
      if (quoted && i + 1 < sql.size() && sql[i + 1] == '\'') out.push_back(sql[++i]);
      else quoted = !quoted;
      ++i;
    } else if (!quoted && sql[i] == '$' && i + 1 < sql.size() && std::isdigit(static_cast<unsigned char>(sql[i + 1]))) {
      std::size_t end = i + 1;
      while (end < sql.size() && std::isdigit(static_cast<unsigned char>(sql[end]))) ++end;
      const auto index = std::stoul(sql.substr(i + 1, end - i - 1));
      Require(index > 0 && index <= values.size(), "missing SQL argument $" + std::to_string(index));
      out += "(" + values[index - 1] + ")";
      i = end;
    } else {
      out.push_back(sql[i++]);
    }
  }
  return out;
}

// The accelerated entry point's name: "FROM f(a, b)" -> f.
inline std::string FunctionOf(const Entry &entry) {
  const std::string sql = entry.aux_sql ? entry.aux_sql : entry.accelerator_sql ? entry.accelerator_sql : "";
  const auto from = sql.find("FROM ");
  const auto open = sql.find('(', from);
  Require(from != std::string::npos && open != std::string::npos, "catalog accelerator SQL has no function call");
  return sql.substr(from + 5, open - from - 5);
}

// The reference SQL for one tuple of the query's parameters (none: the catalog's own).
inline std::string ReferenceSql(const Entry &entry, const Tuple &values = {}) {
  if (values.empty()) return entry.base_sql ? entry.base_sql : "";
  Require(entry.fallback_sql != nullptr, "the catalog entry has no parameterised SQL");
  return BindSql(entry.fallback_sql, values);
}

inline std::vector<Tuple> SuiteTuples(const Entry &entry);

// The reference SQL and the accelerated call for one tuple of the query's parameters. No tuple: the catalog's own
// pair, or, when the catalog has no default arguments ($n in its call), the suite's first tuple. The values are cast
// to the function's declared argument types: a tuple may hold an expression of another type (a date plus an interval).
inline std::pair<std::string, std::string> SqlPair(Connection &connection, const Entry &entry, Tuple values = {}) {
  const std::string call = entry.aux_sql ? entry.aux_sql : entry.accelerator_sql ? entry.accelerator_sql : "";
  if (values.empty() && call.find('$') == std::string::npos) return {ReferenceSql(entry), call};
  if (values.empty()) {
    const auto tuples = SuiteTuples(entry);
    Require(!tuples.empty(), "the catalog entry has no default arguments and the query has no suite tuple");
    values = tuples.front();
  }
  const auto function = FunctionOf(entry);
  const auto types = connection.ArgumentTypes(function);
  Require(values.size() >= types.size(), "parameter tuple has fewer values than the accelerated function's arguments");
  std::string accelerated = "SELECT * FROM " + function + "(";
  for (std::size_t i = 0; i < types.size(); ++i) accelerated += (i ? ", CAST(" : "CAST(") + values[i] + " AS " + types[i] + ")";
  return {ReferenceSql(entry, values), accelerated + ")"};
}

inline fs::path WorkloadSuite(const Entry &entry) {
  return fs::path(ACCEL_SOURCE_DIR) / "accelerators" / entry.workload_name / ("q" + std::to_string(entry.query_id)) /
         "tests" / "workload";
}

// The frozen suite: ACCEL_SUITE_DIR (the gate's, with this run's fresh draws), else the query's own tests/workload.
inline fs::path SuiteDirectory(const Entry &entry) {
  const auto dir = Env("ACCEL_SUITE_DIR");
  return dir.empty() ? WorkloadSuite(entry) : fs::path(dir);
}

inline std::vector<Tuple> SuiteTuples(const Entry &entry) {
  std::vector<Tuple> tuples;
  const auto params = SuiteDirectory(entry) / "params.sql";
  if (fs::exists(params)) tuples = ReadTuples(params);
  if (const auto extra = Env("ACCEL_SUITE_PARAMS_FILE"); !extra.empty() && !Env("ACCEL_SUITE_DIR").empty())
    for (auto &tuple : ReadTuples(extra)) tuples.push_back(std::move(tuple));
  return tuples;
}

inline std::vector<fs::path> SuiteTransactions(const Entry &entry) {
  const auto txns = SuiteDirectory(entry) / "txns";
  std::vector<fs::path> paths;
  if (!fs::exists(txns)) return paths;
  for (const auto &file : fs::directory_iterator(txns))
    if (file.is_regular_file() && file.path().extension() == ".sql") paths.push_back(file.path());
  std::sort(paths.begin(), paths.end());
  if (const auto selected = Env("ACCEL_SUITE_TXNS"); !selected.empty()) {
    std::vector<fs::path> filtered;
    std::istringstream names(selected);
    for (std::string name; std::getline(names, name, ',');)
      for (const auto &path : paths)
        if (path.filename() == name) filtered.push_back(path);
    return filtered;
  }
  return paths;
}

// The suite's data shaping, before anything writes: its transactions pick the rows it adds.
inline void ApplySuiteSetup(Connection &connection, const Entry &entry) {
  const auto setup = SuiteDirectory(entry) / "setup.sql";
  if (fs::exists(setup)) connection.Exec(ReadFile(setup));
}

inline bool IsRollbackTransaction(const std::string &sql) {
  const auto first = sql.find_first_not_of(" \t\r\n");
  return first != std::string::npos && sql.compare(first, 11, "-- rollback") == 0;
}

inline bool CellsEqual(const std::string &a, const std::string &b) {
  if (a == b) return true;
  char *end_a = nullptr, *end_b = nullptr;
  const double x = std::strtod(a.c_str(), &end_a), y = std::strtod(b.c_str(), &end_b);
  if (*end_a || *end_b || a.empty() || b.empty()) return false;
  return std::fabs(x - y) <= 1e-9 * std::max({1.0, std::fabs(x), std::fabs(y)});
}

inline void RequireEqual(const Rows &expected, const Rows &actual, const std::string &label) {
  Require(expected.size() == actual.size(),
          label + ": " + std::to_string(expected.size()) + " reference rows, " + std::to_string(actual.size()) + " accelerated");
  for (std::size_t i = 0; i < expected.size(); ++i) {
    Require(expected[i].size() == actual[i].size(), label + ": row " + std::to_string(i) + " has another width");
    for (std::size_t j = 0; j < expected[i].size(); ++j)
      Require(CellsEqual(expected[i][j], actual[i][j]), label + ": row " + std::to_string(i) + " column " + std::to_string(j) +
                                                           " differs: " + expected[i][j] + " vs " + actual[i][j]);
  }
}

// The reference answer and the accelerated one at one snapshot. The comparison follows the query's SQL: rows in any order
// when it has no ORDER BY, and, under an ORDER BY ... LIMIT, any of the rows that tie at the cut.
inline void Compare(Connection &connection, const Entry &entry, const Tuple &values = {},
                    const std::string &label = "differential") {
  const auto sql = SqlPair(connection, entry, values);
  Require(!sql.first.empty() && !sql.second.empty(), "catalog SQL is incomplete");
  connection.Exec("BEGIN ISOLATION LEVEL REPEATABLE READ");
  try {
    const auto expected = connection.Exec(sql.first);
    const auto actual = connection.Exec(sql.second);
    const auto ordering = suite::MakeOrdering(sql.first, [&] { return connection.ColumnNames(sql.first); });
    const int verdict = suite::CompareOrdered(ordering, actual, expected, [&] { return connection.Exec(ordering.unlimited_sql); });
    connection.Exec("COMMIT");
    if (verdict != 0) {
      RequireEqual(expected, actual, label);  // the exact report of the difference
      throw std::runtime_error(label + ": the answers differ");
    }
  } catch (...) {
    try { connection.Exec("ROLLBACK"); } catch (const std::exception &) {}
    throw;
  }
}

// fn(connection, i) for every i < count, on up to eight connections to `database` at a time; the first failure is thrown.
template <typename Fn>
inline void ForEachParallel(const std::string &database, std::size_t count, Fn fn) {
  std::atomic<std::size_t> next{0};
  std::mutex failure_mutex;
  std::string failure;
  std::vector<std::thread> workers;
  for (std::size_t w = 0; w < std::min<std::size_t>(8, count); ++w)
    workers.emplace_back([&] {
      try {
        Connection connection(database);
        for (std::size_t i; (i = next++) < count;) fn(connection, i);
      } catch (const std::exception &error) {
        std::lock_guard<std::mutex> lock(failure_mutex);
        failure = error.what();
        next = count;
      }
    });
  for (auto &worker : workers) worker.join();
  Require(failure.empty(), failure);
}

inline int QueryArgument(int argc, char **argv, const char *usage) {
  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    if (arg == "--help" || arg == "-h") {
      std::cout << "Usage: " << usage << '\n';
      return 0;
    }
    if (arg == "--query" && i + 1 < argc) return std::stoi(argv[i + 1]);
    if (!arg.empty() && std::isdigit(static_cast<unsigned char>(arg[0]))) return std::stoi(arg);
  }
  throw std::invalid_argument(std::string("Usage: ") + usage);
}

}  // namespace accelerator_codegen::postgres_harness
