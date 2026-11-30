#include "backends/postgres/tests/harness/common.hpp"

#include <atomic>

namespace h = accelerator_codegen::postgres_harness;

int main(int argc, char **argv) {
  try {
    const int query = h::QueryArgument(argc, argv, "test_postgres_aux_multi_connection_stress <query>");
    if (query == 0) return 0;
    const auto &entry = h::Lookup(query);
    const int readers = std::max(1, h::EnvInt("ACCEL_MULTI_CONN_TARGET_READERS", 3));
    const int seconds = std::max(1, h::EnvInt("ACCEL_MULTI_CONN_STRESS_SEC", 3));
    std::vector<std::string> writes;
    for (const auto &txn : h::SuiteTransactions(entry)) {
      auto sql = h::ReadFile(txn);
      if (!h::IsRollbackTransaction(sql)) writes.push_back(std::move(sql));
    }
    h::DatabaseCopy copy;
    {
      h::Connection setup(copy.Name());
      h::ApplySuiteSetup(setup, entry);
    }
    std::atomic<bool> stop{false};
    std::atomic<unsigned long long> completed{0};
    std::mutex failure_mutex;
    std::string failure;
    auto fail = [&](const std::exception &error) {
      std::lock_guard<std::mutex> lock(failure_mutex);
      if (failure.empty()) failure = error.what();
      stop = true;
    };
    std::vector<std::thread> workers;
    for (int i = 0; i < readers; ++i) {
      workers.emplace_back([&] {
        try {
          h::Connection connection(copy.Name());
          while (!stop.load(std::memory_order_relaxed)) {
            h::Compare(connection, entry, {}, "concurrent reader");  // one snapshot for both answers, beside the writer
            completed.fetch_add(1, std::memory_order_relaxed);
          }
        } catch (const std::exception &error) {
          fail(error);
        }
      });
    }
    std::thread writer([&] {
      try {
        h::Connection connection(copy.Name());
        for (std::size_t i = 0; !stop.load(std::memory_order_relaxed) && i < writes.size(); ++i) {  // each once, in order
          connection.Exec("BEGIN");
          connection.Exec(writes[i]);
          connection.Exec("COMMIT");
          std::this_thread::sleep_for(std::chrono::milliseconds(50));
        }
      } catch (const std::exception &error) {
        fail(error);
      }
    });
    std::this_thread::sleep_for(std::chrono::seconds(seconds));
    stop = true;
    writer.join();
    for (auto &worker : workers) worker.join();
    h::Require(failure.empty(), "concurrent reader failed: " + failure);
    h::Require(completed.load() > 0, "no concurrent read completed");
    std::cout << "multi-connection stress passed: " << completed.load() << " reads, " << readers << " readers, "
              << seconds << " seconds\n";
    return 0;
  } catch (const std::exception &error) {
    std::cerr << "multi-connection stress failed: " << error.what() << '\n';
    return 1;
  }
}
