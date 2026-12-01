#include "backends/postgres/tests/harness/common.hpp"

#include "eval/bench/driver/bench_cli.hpp"
#include "eval/bench/driver/measured_cpus.hpp"
#include "eval/bench/driver/profile_window.hpp"

#include <iomanip>

namespace h = accelerator_codegen::postgres_harness;
namespace driver = accelerator_codegen::benchmarks::driver;

namespace {
std::vector<int> Frequencies(int fallback, bool explicit_frequency) {
  const auto list = h::Env("ACCEL_AUX_WRITE_FREQUENCIES");
  if (explicit_frequency || list.empty()) return {fallback};
  std::vector<int> points;
  std::istringstream input(list);
  for (std::string point; std::getline(input, point, ',');) points.push_back(std::stoi(point));
  return points;
}

double TimedUs(h::Connection &connection, const std::string &sql) {
  const auto start = driver::Clock::now();
  connection.Exec(sql);
  return driver::ElapsedUs(start, driver::Clock::now());
}
}  // namespace

int main(int argc, char **argv) {
  try {
    if (argc > 1 && (std::string(argv[1]) == "--help" || std::string(argv[1]) == "-h")) {
      std::cout << "Usage: benchmark_postgres_<benchmark>_aux --query <N> <write_pct>\n";
      return 0;
    }
    driver::Args args(argc, argv);
    const auto &entry = h::Lookup(args.query);
    const bool explicit_frequency = !args.positional.empty();
    const int fallback_pct = explicit_frequency ? std::stoi(args.positional.front()) : 0;
    const int warmup = std::max(0, driver::EnvInt("ACCEL_BENCH_WARMUP", 2));
    const int count = std::max(1, driver::EnvInt("ACCEL_BENCH_QUERIES", 5));
    std::vector<std::string> pool;  // the suite's committed transactions are the write pool
    for (const auto &txn : h::SuiteTransactions(entry)) {
      auto text = h::ReadFile(txn);
      if (!h::IsRollbackTransaction(text)) pool.push_back("BEGIN;\n" + text + "\nCOMMIT;");
    }
    if (pool.empty()) {  // no suite transactions (a registration without probes): one value of one table, written back
      h::Connection probe(h::InstanceDatabase());
      const auto cell = probe.Exec(
          "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public' "
          "ORDER BY (SELECT reltuples FROM pg_class WHERE relname = table_name) DESC, ordinal_position LIMIT 1");
      h::Require(!cell.empty(), "no table to write to");
      const auto &table = cell[0][0], &column = cell[0][1];
      pool.push_back("UPDATE " + table + " SET " + column + " = " + column + " WHERE ctid = (SELECT ctid FROM " + table +
                       " LIMIT 1)");
    }
    std::cout << "suite,write_frequency_pct,workload_speedup,cold_start_workload_speedup,query_only_speedup,"
                 "blended_query_speedup,cold_start_accel_workload_us,setup_full_build_ms,accel_hit_rate,writes_executed,"
                 "duckdb_workload_us,accel_workload_us,num_queries,accel_fallback_reads,state_builds,"
                 "engine_ref_query_median_us,accel_hit_median_us\n";
    // The reference's read timings do not depend on the write frequency: the first point measures them, the others reuse
    // them. The writes cost the reference's workload what they cost as plain SQL (no accelerator's triggers), measured once.
    std::vector<double> ref_samples;
    double ref_reads_us = 0, plain_write_us = 0;
    for (const int frequency : Frequencies(fallback_pct, explicit_frequency)) {
      const bool measure_reference = ref_samples.empty();
      if (measure_reference && !pool.empty()) {
        h::DatabaseCopy plain;
        h::Connection connection(plain.Name());
        h::ApplySuiteSetup(connection, entry);
        connection.Exec("SET session_replication_role = replica");
        const std::size_t sample = std::min<std::size_t>(pool.size(), 8);
        for (std::size_t i = 0; i < sample; ++i) plain_write_us += TimedUs(connection, pool[i]) / sample;
      }
      h::DatabaseCopy copy;
      h::Connection accelerated(copy.Name()), reference(copy.Name()), writer(copy.Name());
      h::ApplySuiteSetup(writer, entry);
      const auto sql = h::SqlPair(accelerated, entry);
      const auto build_start = driver::Clock::now();
      accelerated.Exec(sql.second);
      const double build_ms = driver::ElapsedUs(build_start, driver::Clock::now()) / 1000.0;
      driver::PinToMeasuredCpus(1);
      for (int i = 0; i < warmup; ++i) {
        if (measure_reference) reference.Exec(sql.first);
        accelerated.Exec(sql.second);
      }
      std::vector<double> accel_samples;
      for (int i = 0; i < count; ++i) {  // interleaved pairs, alternating which goes first
        if (!measure_reference) {
          accel_samples.push_back(TimedUs(accelerated, sql.second));
        } else if (i % 2 == 0) {
          ref_samples.push_back(TimedUs(reference, sql.first));
          accel_samples.push_back(TimedUs(accelerated, sql.second));
        } else {
          accel_samples.push_back(TimedUs(accelerated, sql.second));
          ref_samples.push_back(TimedUs(reference, sql.first));
        }
      }
      const auto before = accelerated.ReadCounts();
      if (measure_reference) {
        const auto ref_start = driver::Clock::now();
        for (int i = 0; i < count; ++i) reference.Exec(sql.first);
        ref_reads_us = driver::ElapsedUs(ref_start, driver::Clock::now());
      }
      unsigned long long writes = 0;
      double accel_workload_us = 0;
      {
        driver::ProfileWindow profile_window;
        const int interval = frequency <= 0 ? count + 1 : std::max(1, static_cast<int>(std::lround(100.0 / frequency)));
        const auto accel_start = driver::Clock::now();
        for (int i = 0; i < count; ++i) {
          if (frequency > 0 && !pool.empty() && (i + 1) % interval == 0) {
            writer.Exec(pool[writes % pool.size()]);
            ++writes;
          }
          accelerated.Exec(sql.second);
        }
        accel_workload_us = driver::ElapsedUs(accel_start, driver::Clock::now());
      }
      const auto after = accelerated.ReadCounts();
      const double measured = static_cast<double>(after.hit + after.rebuilt + after.fallback - before.hit - before.rebuilt - before.fallback);
      const double hits = static_cast<double>(after.hit - before.hit);
      const double ref_us = driver::Median(ref_samples), accel_us = driver::Median(accel_samples);
      const double ref_workload_us = ref_reads_us + static_cast<double>(writes) * plain_write_us;
      const double speedup = accel_workload_us > 0 ? ref_workload_us / accel_workload_us : 0;
      const double cold_speedup = ref_workload_us / (build_ms * 1000.0 + accel_workload_us);
      const std::string suite = h::Env(("ACCEL_Q" + std::to_string(args.query) + "_BENCH_SUITE").c_str(), "default");
      std::cout << std::setprecision(12) << suite << ',' << frequency << ',' << speedup << ',' << cold_speedup << ','
                << (accel_us > 0 ? ref_us / accel_us : 0) << ',' << speedup << ',' << build_ms * 1000.0 + accel_workload_us << ','
                << build_ms << ',' << (measured > 0 ? hits / measured : 0.0) << ',' << writes << ',' << ref_workload_us << ','
                << accel_workload_us << ',' << measured << ',' << (after.fallback - before.fallback) << ',' << accelerated.StateBuilds() << ','
                << ref_us << ',' << accel_us << '\n';
    }
    return 0;
  } catch (const std::exception &error) {
    std::cerr << "benchmark failed: " << error.what() << '\n';
    return 1;
  }
}
