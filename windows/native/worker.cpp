// Private stdio bridge to llama.cpp's native inference core. No HTTP listener,
// model downloads, subprocess tools or server command-line argument parsing.
#include "server-context.h"
#include <iostream>
#include <thread>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

int main(int argc, char ** argv) {
    if (argc != 5) return 2;
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    common_init();
    ggml_backend_load_all();
    llama_backend_init();
    common_params params;
    params.model.path = argv[1];
    params.n_ctx = std::stoi(argv[2]);
    params.n_gpu_layers = std::stoi(argv[3]);
    params.cpuparams.n_threads = std::stoi(argv[4]);
    if (params.cpuparams.n_threads == 0) params.cpuparams.n_threads = -1;
    postprocess_cpu_params(params.cpuparams, nullptr);
    postprocess_cpu_params(params.cpuparams_batch, &params.cpuparams);
    params.n_parallel = 1;
    params.cache_ram_mib = 0;
    params.cache_idle_slots = false;
    params.offline = true;
    params.use_jinja = true;
    server_context ctx;
    server_routes routes(params, ctx);
    if (!ctx.load_model(params)) return 3;
    routes.update_meta(ctx);
    std::thread loop([&] { ctx.start_loop(); });
    const auto meta = ctx.get_meta();
    const auto & caps = meta.chat_template_caps;
    bool tools = caps.value("supports_tools", false) && caps.value("supports_tool_calls", false);
    std::cout << "READY " << meta.slot_n_ctx << " " << (tools ? "tools" : "text") << std::endl;
    const std::function<bool()> stop = [] { return false; };
    std::string input;
    while (std::getline(std::cin, input)) {
        if (input.empty()) break;
        try {
            server_http_req req{{}, {}, {}, {}, input.substr(1), {}, stop};
            auto & handler = input.front() == 'G' ? routes.post_completions_oai : routes.post_chat_completions;
            auto res = handler(req);
            if (!res || res->status != 200) throw std::runtime_error("inference failed");
            std::cout << res->data << std::flush;
            if (res->is_stream()) {
                bool more;
                do {
                    std::string chunk;
                    more = res->next(chunk);
                    std::cout << chunk << std::flush;
                } while (more);
            }
            res->on_complete();
            std::cout << "\nEND" << std::endl;
        } catch (...) {
            std::cout << "\nERROR" << std::endl;
        }
    }
    ctx.terminate();
    loop.join();
}
