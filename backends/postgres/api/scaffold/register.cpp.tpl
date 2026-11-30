// SCAFFOLD (pipeline): {{benchmark_name}} Q{{query_number}} on {{engine_name}}, registered with no accelerator behind it.
// Every call to {{table_function}} is answered by the fallback SQL. The implementation deletes this file and registers
// the query's real catalog entry and SQL functions (backends/{{engine_name}}/api/README.md, registration role).
#include "backends/postgres/api/declining_query.hpp"

namespace accelerator_codegen::aux_state::engine::postgres {
namespace {

const DecliningQueryRegistrar kScaffold{DecliningQuery{
    {{query_number}},
    "{{benchmark_name}}",
    "{{accelerator_id}}",
    "{{table_function}}",
    {{argument_types}},
    R"SQL({{base_sql}})SQL",
    R"SQL({{fallback_sql}})SQL",
    {{tables}},
    {{binding}}}};

} // namespace
} // namespace accelerator_codegen::aux_state::engine::postgres
