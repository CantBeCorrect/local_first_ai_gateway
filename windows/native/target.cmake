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
