#include "backends/postgres/tests/harness/common.hpp"

#ifndef ACCEL_QUERY_NUMBER
#define ACCEL_QUERY_NUMBER 0
#endif

namespace h = accelerator_codegen::postgres_harness;

int main(int argc, char **argv) {
  try {
    if (argc > 1 && (std::string(argv[1]) == "--help" || std::string(argv[1]) == "-h")) {
      std::cout << "Usage: test_<benchmark>_q<query>_aux\n";
      return 0;
    }
    const auto &entry = h::Lookup(ACCEL_QUERY_NUMBER);
    auto tuples = h::SuiteTuples(entry);
    if (tuples.empty()) tuples.emplace_back();
    h::DatabaseCopy copy;
    h::Connection connection(copy.Name());
    for (const auto &tuple : tuples) {
      h::Compare(connection, entry, tuple, "module build answer");
      h::Compare(connection, entry, tuple, "module repeated answer");
    }
    std::cout << "module smoke test passed for " << entry.workload_name << " query " << entry.query_id << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << "module smoke test failed: " << error.what() << '\n';
    return 1;
  }
}
