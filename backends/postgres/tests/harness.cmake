# PostgreSQL eval harnesses, included by accel_include_backends after backend.cmake .

set(_sec_edgar_present FALSE)
if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/accelerators/sec_edgar")
    set(_sec_edgar_present TRUE)
endif()
set(_tpch_harness_present FALSE)
if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/eval/harness/tpch_test_recipes.hpp")
    set(_tpch_harness_present TRUE)
endif()

# SEC-EDGAR Q4 differential: psql client (no server SDK to build, a server with
# the extension installed to run).
if(_sec_edgar_present)
    add_executable(test_postgres_sec_edgar_q4_differential
        accelerators/sec_edgar/q4/tests/test_postgres_sec_edgar_q4_differential.cpp
        eval/harness/param_source.cpp)
    target_include_directories(test_postgres_sec_edgar_q4_differential PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR} ${CMAKE_CURRENT_SOURCE_DIR}/accelerators)
endif()

if(NOT TARGET accel_backend_postgres)
    return()
endif()

find_package(Threads REQUIRED)

# libpq clients of a running server with the extension installed.
if(_sec_edgar_present)
include(accelerators/sec_edgar/q2/tests/PostgresSecEdgarQ2Tests.cmake)
accel_add_backend_exe(postgres test_sec_edgar_q6_postgres_differential CLIENT
    accelerators/sec_edgar/q6/tests/test_sec_edgar_q6_postgres_differential.cpp
    eval/harness/param_source.cpp)
accel_add_backend_exe(postgres test_postgres_sec_edgar_q1_differential CLIENT
    accelerators/sec_edgar/q1/tests/test_postgres_sec_edgar_q1_differential.cpp
    eval/harness/param_source.cpp)
accel_add_backend_exe(postgres benchmark_postgres_sec_edgar_q1 CLIENT
    accelerators/sec_edgar/q1/bench/benchmark_postgres_sec_edgar_q1.cpp
    eval/harness/param_source.cpp)
target_link_libraries(test_postgres_sec_edgar_q1_differential PRIVATE Threads::Threads)
target_link_libraries(benchmark_postgres_sec_edgar_q1 PRIVATE Threads::Threads)
endif()

if(_tpch_harness_present)
# TPC-H differential, parameter generality, and the shard workers' shared state
# (hits across connections and under writes, read-after-commit, older snapshots,
# aborts, TRUNCATE, concurrency, killed backends, worker restarts).
accel_add_backend_exe(postgres test_postgres_tpch_fuzz backends/postgres/tests/harness/test_postgres_tpch_fuzz.cpp)
accel_add_backend_exe(postgres test_postgres_tpch_params backends/postgres/tests/harness/test_postgres_tpch_params.cpp)
accel_add_backend_exe(postgres test_postgres_shared_state backends/postgres/tests/harness/test_postgres_shared_state.cpp)
target_link_libraries(test_postgres_shared_state PRIVATE Threads::Threads)

# Verus kits: validate / differential / snapshots over libpq (suite.hpp's types; no accelerator linked).
accel_add_backend_exe(postgres test_postgres_verus_kit CLIENT backends/postgres/tests/harness/test_postgres_verus_kit.cpp
    substrate/aux/core/aux_maintenance_decision_log.cpp substrate/aux/maintenance/maintenance_action.cpp)
target_link_libraries(test_postgres_verus_kit PRIVATE Threads::Threads)

# These link libaccelerator_codegen for the query catalog.  Its per-query code registers kernels and calls
# the extension's pg_base entry points, which the module defines; a client gets the shared ones and stubs.
foreach(_t test_postgres_shared_state test_postgres_tpch_fuzz test_postgres_tpch_params)
    if(TARGET ${_t})
        target_sources(${_t} PRIVATE backends/postgres/api/base/runtime_common.cpp
            backends/postgres/tests/harness/pg_base_client_stubs.cpp)
    endif()
endforeach()

endif()

# Workload-generic harnesses: one source per kind, a target per benchmark of workloads/ (the pipeline's targets).

# The harnesses link libaccelerator_codegen for the query catalog; its per-query code calls the extension's
# pg_base entry points, which the module defines: a client gets the shared ones and stubs.
function(_postgres_harness NAME)
    accel_add_backend_exe(postgres ${NAME} ${ARGN}
        backends/postgres/api/base/runtime_common.cpp backends/postgres/tests/harness/pg_base_client_stubs.cpp)
    target_link_libraries(${NAME} PRIVATE Threads::Threads)
    target_compile_definitions(${NAME} PRIVATE ACCEL_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}")
endfunction()

file(GLOB _postgres_workload_queries CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/workloads/*/q*.sql")
set(_postgres_benchmarks "")
foreach(_query_file IN LISTS _postgres_workload_queries)
    get_filename_component(_workload_dir "${_query_file}" DIRECTORY)
    get_filename_component(_benchmark "${_workload_dir}" NAME)
    list(APPEND _postgres_benchmarks "${_benchmark}")
endforeach()
list(REMOVE_DUPLICATES _postgres_benchmarks)
list(SORT _postgres_benchmarks)

foreach(_benchmark IN LISTS _postgres_benchmarks)
    _postgres_harness(test_postgres_${_benchmark}_differential backends/postgres/tests/harness/test_postgres_differential.cpp)
    target_compile_definitions(test_postgres_${_benchmark}_differential PRIVATE ACCEL_BENCHMARK_NAME="${_benchmark}")
    _postgres_harness(benchmark_postgres_${_benchmark}_aux backends/postgres/bench/benchmark_postgres_aux.cpp)
    target_compile_definitions(benchmark_postgres_${_benchmark}_aux PRIVATE ACCEL_BENCHMARK_NAME="${_benchmark}")
    _postgres_harness(calibrate_postgres_${_benchmark}_aux_cost_model backends/postgres/bench/calibrate_postgres_aux_cost_model.cpp)
    target_compile_definitions(calibrate_postgres_${_benchmark}_aux_cost_model PRIVATE ACCEL_BENCHMARK_NAME="${_benchmark}")
endforeach()

_postgres_harness(test_postgres_aux_multi_connection_stress
    backends/postgres/tests/harness/test_postgres_aux_multi_connection_stress.cpp)
_postgres_harness(test_postgres_cross_accel backends/postgres/tests/harness/test_postgres_cross_accel.cpp)

file(GLOB_RECURSE _postgres_aux_sources CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/accelerators/*/q*/postgres/aux/finalize.cpp")
set(_postgres_aux_queries "")
foreach(_aux_source IN LISTS _postgres_aux_sources)
    if(_aux_source MATCHES "/accelerators/([^/]+)/q([0-9]+)/postgres/aux/finalize\\.cpp$")
        list(APPEND _postgres_aux_queries "${CMAKE_MATCH_1}|${CMAKE_MATCH_2}")
    endif()
endforeach()
list(REMOVE_DUPLICATES _postgres_aux_queries)
foreach(_aux_query IN LISTS _postgres_aux_queries)
    if(_aux_query MATCHES "^([^|]+)\\|([0-9]+)$")
        set(_benchmark "${CMAKE_MATCH_1}")
        set(_query "${CMAKE_MATCH_2}")
        set(_target "test_${_benchmark}_q${_query}_aux")
        if(NOT TARGET ${_target})
            _postgres_harness(${_target} backends/postgres/tests/harness/test_postgres_aux_module.cpp)
            target_compile_definitions(${_target} PRIVATE ACCEL_BENCHMARK_NAME="${_benchmark}" ACCEL_QUERY_NUMBER=${_query})
        endif()
        if(BUILD_TESTING AND NOT TEST "${_benchmark}_q${_query}_aux_smoke_test")
            add_test(NAME ${_benchmark}_q${_query}_aux_smoke_test COMMAND ${_target})
        endif()
    endif()
endforeach()
