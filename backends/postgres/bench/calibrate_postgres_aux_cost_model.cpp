#include "backends/postgres/tests/harness/common.hpp"

#include "eval/bench/driver/bench_cli.hpp"
#include "substrate/aux/core/aux_calibration.hpp"

#include <atomic>

namespace h = accelerator_codegen::postgres_harness;
namespace driver = accelerator_codegen::benchmarks::driver;

namespace {
double TimedUs(h::Connection &connection, const std::string &sql) {
  const auto start = driver::Clock::now();
  connection.Exec(sql);
  return driver::ElapsedUs(start, driver::Clock::now());
}

double MedianReadUs(h::Connection &connection, const std::string &sql, int samples) {
  std::vector<double> times;
  for (int i = 0; i < samples; ++i) times.push_back(TimedUs(connection, sql));
  return driver::Median(times);
}
}  // namespace

int main(int argc, char **argv) {
  try {
    if (argc > 1 && (std::string(argv[1]) == "--help" || std::string(argv[1]) == "-h")) {
      std::cout << "Usage: calibrate_postgres_<benchmark>_aux_cost_model --query <N> <cost_model.json>\n";
      return 0;
    }
    driver::Args args(argc, argv);
    h::Require(!args.positional.empty(), "usage: --query <N> <cost_model.json>");
    const auto &entry = h::Lookup(args.query);
    const int samples = std::max(1, driver::EnvInt("ACCEL_INTERFERENCE_ISOLATED_SAMPLES", 5));
    h::DatabaseCopy copy;
    h::Connection connection(copy.Name());
    h::ApplySuiteSetup(connection, entry);
    const auto query_sql = h::SqlPair(connection, entry).second;
    connection.Exec(query_sql);  // builds the state
    const double isolated_us = MedianReadUs(connection, query_sql, samples);

    const int readers = std::max(1, driver::EnvInt("ACCEL_MULTI_CONN_TARGET_READERS", 3));
    std::atomic<bool> stop{false};
    std::vector<std::thread> workers;
    for (int i = 0; i < readers; ++i)
      workers.emplace_back([&] {
        try {
          h::Connection worker(copy.Name());
          while (!stop.load(std::memory_order_relaxed)) worker.Exec(query_sql);
        } catch (const std::exception &) {
        }
      });
    std::this_thread::sleep_for(std::chrono::milliseconds(200));
    const double concurrent_us = MedianReadUs(connection, query_sql, samples);

    std::vector<double> rebuild_reads;  // the first read after a write the suite makes, beside the readers
    h::Connection writer(copy.Name());
    for (const auto &txn : h::SuiteTransactions(entry)) {
      const auto sql = h::ReadFile(txn);
      if (h::IsRollbackTransaction(sql)) continue;
      writer.Exec("BEGIN;\n" + sql + "\nCOMMIT;");
      rebuild_reads.push_back(TimedUs(connection, query_sql));
      if (rebuild_reads.size() >= 2) break;
    }
    std::this_thread::sleep_for(std::chrono::seconds(std::max(1, driver::EnvInt("ACCEL_INTERFERENCE_CALIB_SEC", 2))));
    stop = true;
    for (auto &worker : workers) worker.join();

    accelerator_codegen::aux_state::core::AuxCalibrationResult result;
    result.params.interference_delta_per_query_us = std::max(1e-3, concurrent_us - isolated_us);
    result.params.interference_rebuild_per_query_us =
        std::max(1e-3, rebuild_reads.empty() ? 0.0 : driver::Median(rebuild_reads) - isolated_us);
    result.params.interference_query_slowdown_factor = isolated_us > 0 ? concurrent_us / isolated_us : 0;
    accelerator_codegen::aux_state::core::WriteAuxCostModelJson(args.positional.front(), result, "postgres",
                                                                entry.accelerator_id ? entry.accelerator_id : "");
    std::cout << "calibration written to " << args.positional.front() << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << "calibration failed: " << error.what() << '\n';
    return 1;
  }
}
