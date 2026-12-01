#include "backends/postgres/tests/harness/common.hpp"

#include <functional>


namespace {
namespace h = accelerator_codegen::postgres_harness;
using h::Connection;
using h::Rows;
using h::Tuple;

struct Answer {
  std::string fingerprint;
  std::size_t rows = 0;
};

// The reference answers of all `references` (the data does not change meanwhile).
std::vector<Answer> Answers(const std::string &database, const std::vector<std::string> &references) {
  std::vector<Answer> answers(references.size());
  h::ForEachParallel(database, references.size(), [&](Connection &connection, std::size_t i) {
    const auto rows = connection.Exec(references[i]);
    for (const auto &row : rows) {
      for (const auto &cell : row) answers[i].fingerprint += cell + '\x1f';
      answers[i].fingerprint += '\x1e';
    }
    answers[i].rows = rows.size();
  });
  return answers;
}

// What the quick tier projects the write cost from: the state's build, and per transaction its commit and the first
// accelerated read after it.
struct Costs {
  double build_seconds = 0;
  struct Write {
    std::string txn;
    double write_ms, read_ms;
    std::string action;
  };
  std::vector<Write> writes;
};

double MillisecondsOf(const std::function<void()> &run) {
  const auto start = std::chrono::steady_clock::now();
  run();
  return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - start).count();
}

void WriteSuiteReport(bool ok, std::size_t checks, const std::vector<std::size_t> &tuple_rows,
                      const std::vector<std::pair<std::string, std::size_t>> &txn_effects, const Costs &costs,
                      const std::string &error) {
  const auto path = h::Env("ACCEL_SUITE_REPORT");
  if (path.empty()) return;
  std::ofstream report(path);
  h::Require(report.good(), "cannot write the suite report " + path);
  report << "{\"ok\":" << (ok ? "true" : "false") << ",\"seed\":" << h::Env("ACCEL_SUITE_SEED", "0") << ",\"tuple_rows\":[";
  for (std::size_t i = 0; i < tuple_rows.size(); ++i) report << (i ? "," : "") << tuple_rows[i];
  report << "],\"txn_effects\":[";
  for (std::size_t i = 0; i < txn_effects.size(); ++i)
    report << (i ? "," : "") << "{\"txn\":\"" << txn_effects[i].first << "\",\"changes_answers_of\":" << txn_effects[i].second << '}';
  report << "],\"build_seconds\":" << costs.build_seconds << ",\"write_costs\":[";
  for (std::size_t i = 0; i < costs.writes.size(); ++i) {
    report << (i ? "," : "") << "{\"txn\":\"" << costs.writes[i].txn << "\",\"write_ms\":" << costs.writes[i].write_ms
           << ",\"read_ms\":" << costs.writes[i].read_ms << ",\"maint_ms\":" << costs.writes[i].read_ms;
    if (!costs.writes[i].action.empty()) report << ",\"action\":\"" << costs.writes[i].action << '"';
    report << '}';
  }
  report << "],\"checks\":" << checks << ",\"mismatches\":[],\"write_errors\":[],\"executes\":" << checks
         << ",\"examples\":[],\"errors\":[";
  if (!error.empty()) {
    report << '"';
    for (char ch : error) {
      if (ch == '"' || ch == '\\') report << '\\';
      if (ch == '\n' || ch == '\r') continue;
      report << ch;
    }
    report << '"';
  }
  report << "],\"phases\":{}}\n";
}

// One suite transaction on `writer`, committed or (a `-- rollback` file) aborted.
void ApplyTransaction(Connection &writer, const std::string &sql) {
  writer.Exec("BEGIN");
  try {
    writer.Exec(sql);
  } catch (...) {
    try { writer.Exec("ROLLBACK"); } catch (const std::exception &) {}
    throw;
  }
  writer.Exec(h::IsRollbackTransaction(sql) ? "ROLLBACK" : "COMMIT");
}
}  // namespace

int main(int argc, char **argv) {
  std::size_t checks = 0;
  std::vector<std::size_t> tuple_rows;
  std::vector<std::pair<std::string, std::size_t>> txn_effects;
  Costs costs;
  try {
    const int query = h::QueryArgument(argc, argv, "test_postgres_<benchmark>_differential <query>");
    if (query == 0) return 0;
    const auto &entry = h::Lookup(query);
    const auto tuples = h::SuiteTuples(entry);
    std::vector<std::string> references;
    if (tuples.empty()) references.push_back(h::ReferenceSql(entry));
    for (const auto &tuple : tuples) references.push_back(h::ReferenceSql(entry, tuple));
    try {
      h::DatabaseCopy copy;
      Connection reader(copy.Name()), writer(copy.Name());
      h::ApplySuiteSetup(writer, entry);
      const bool validate = h::Env("ACCEL_SUITE_MODE") == "validate";
      const auto accelerated = [&] { return h::SqlPair(reader, entry, tuples.empty() ? Tuple{} : tuples.front()).second; };
      if (!validate) {
        costs.build_seconds = MillisecondsOf([&] { reader.Exec(accelerated()); }) / 1000.0;
        h::Compare(reader, entry);
        ++checks;
        h::ForEachParallel(copy.Name(), tuples.size(), [&](Connection &connection, std::size_t i) {
          h::Compare(connection, entry, tuples[i], "suite tuple " + std::to_string(i + 1));
        });
        checks += tuples.size();
      }
      auto before = Answers(copy.Name(), references);
      for (const auto &answer : before) {
        tuple_rows.push_back(answer.rows);
        if (validate) ++checks;
      }
      for (const auto &txn : h::SuiteTransactions(entry)) {
        const auto sql = h::ReadFile(txn);
        if (validate) {  // applies, rolls back, applies again
          writer.Exec("BEGIN");
          writer.Exec(sql);
          writer.Exec("ROLLBACK");
        }
        const double write_ms = MillisecondsOf([&] { ApplyTransaction(writer, sql); });
        if (!validate) {  // the first read after the commit waits for the accelerator to have caught up: its maintenance
          const double read_ms = MillisecondsOf([&] { reader.Exec(accelerated()); });
          auto action = reader.Exec("SELECT accel_get_last_maintenance_action()").at(0).at(0);
          costs.writes.push_back({txn.filename().string(), write_ms, read_ms, action == "None" ? "" : action});
        }
        if (!validate)
          h::ForEachParallel(copy.Name(), references.size(), [&](Connection &connection, std::size_t i) {
            h::Compare(connection, entry, tuples.empty() ? Tuple{} : tuples[i], "after " + txn.filename().string());
          });
        const auto after = Answers(copy.Name(), references);
        std::size_t changed = 0;
        for (std::size_t i = 0; i < references.size(); ++i) changed += before[i].fingerprint != after[i].fingerprint;
        txn_effects.emplace_back(txn.filename().string(), changed);
        before = after;
        checks += validate ? 1 : references.size();
      }
      WriteSuiteReport(true, checks, tuple_rows, txn_effects, costs, "");
    } catch (const std::exception &error) {
      WriteSuiteReport(false, checks, tuple_rows, txn_effects, costs, error.what());
      throw;
    }
    std::cout << "differential passed for " << entry.workload_name << " query " << query << " (" << checks << " checks)\n";
    return 0;
  } catch (const std::exception &error) {
    std::cerr << "differential failed: " << error.what() << '\n';
    return 1;
  }
}
