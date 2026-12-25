# LFAG zero generation for the pinned b13368 server. It documents n_predict=0
# but only checks the budget *after* sampling. Stop at the completed prompt,
# retaining the ordinary slot KV and token-prefix comparison on the next task.
file(READ "${CMAKE_CURRENT_SOURCE_DIR}/server-context.cpp" lfag_context)
set(lfag_marker "GGML_ASSERT(slot.task->need_sampling());")
string(FIND "${lfag_context}" "${lfag_marker}" lfag_pos)
if(lfag_pos EQUAL -1)
    message(FATAL_ERROR "Review llama.cpp prefill support before updating the pinned version")
endif()
string(REPLACE "${lfag_marker}" "
                if (slot.n_predict_max == 0 && slot.task->params.res_type == TASK_RESPONSE_TYPE_NONE) {
                    llama_synchronize(ctx_tgt);
                    send_final_response(slot);
                    slot.release();
                    slot.i_batch = -1;
                    return;
                }
                ${lfag_marker}" lfag_context "${lfag_context}")
file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/lfag-context.cpp" "${lfag_context}")
get_target_property(lfag_sources server-context SOURCES)
list(REMOVE_ITEM lfag_sources server-context.cpp)
set_property(TARGET server-context PROPERTY SOURCES ${lfag_sources} "${CMAKE_CURRENT_BINARY_DIR}/lfag-context.cpp")

add_executable(lfag-native "${CMAKE_CURRENT_SOURCE_DIR}/worker.cpp")
target_include_directories(lfag-native PRIVATE ../mtmd ${PROJECT_SOURCE_DIR})
target_link_libraries(lfag-native PRIVATE server-context cpp-httplib)
target_compile_features(lfag-native PRIVATE cxx_std_17)
if(MSVC)
    target_compile_options(lfag-native PRIVATE /bigobj /utf-8)
    # App-local runtime for desktops without a developer toolchain.
    set(CMAKE_INSTALL_SYSTEM_RUNTIME_LIBS_SKIP TRUE)
    include(InstallRequiredSystemLibraries)
    if(CMAKE_INSTALL_SYSTEM_RUNTIME_LIBS)
        add_custom_command(TARGET lfag-native POST_BUILD
            COMMAND ${CMAKE_COMMAND} -E copy_if_different
                ${CMAKE_INSTALL_SYSTEM_RUNTIME_LIBS} $<TARGET_FILE_DIR:lfag-native>
            VERBATIM)
    endif()
endif()
