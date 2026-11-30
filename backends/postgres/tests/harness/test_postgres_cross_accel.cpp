#include "backends/postgres/tests/harness/common.hpp"

namespace h = accelerator_codegen::postgres_harness;
namespace postgres = accelerator_codegen::aux_state::engine::postgres;

int main(int argc, char **argv) {
  try {
    const int query = h::QueryArgument(argc, argv, "test_postgres_cross_accel <query>");
    if (query == 0) return 0;
    const auto &target = h::Lookup(query);
    h::DatabaseCopy copy;
    h::Connection connection(copy.Name());
    h::Compare(connection, target, {}, "target accelerator");
    std::size_t registered = 0;
    for (const int peer : postgres::PostgresQueriesForWorkload(h::Benchmark())) {
      const auto &candidate = postgres::LookupPostgresQuery(h::Benchmark(), peer);
      try {
        h::Compare(connection, candidate, {}, "peer accelerator");
        ++registered;
      } catch (const std::exception &) {  // a failing peer must leave the target intact
        h::Compare(connection, target, {}, "target survives another accelerator failure");
      }
      h::Compare(connection, target, {}, "target beside a peer");
    }
    std::cout << "cross-accelerator isolation passed: " << registered << " registered accelerators checked\n";
    return 0;
  } catch (const std::exception &error) {
    std::cerr << "cross-accelerator test failed: " << error.what() << '\n';
    return 1;
  }
}
