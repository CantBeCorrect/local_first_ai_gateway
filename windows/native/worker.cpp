// Private stdio bridge to llama.cpp's native inference core. No HTTP listener,
// model downloads, subprocess tools or server command-line argument parsing.
#include "server-context.h"
#include "common/chat.h"
#include <iostream>
#include <thread>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

int main(int argc, char ** argv) {
    const bool inspect = argc == 3 && std::string(argv[1]) == "--inspect";
    if (!inspect && argc != 5 && argc != 6) return 2;
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    common_init();
    ggml_backend_load_all();
    llama_backend_init();
    // Read tokenizer + metadata without loading weights or disturbing the resident worker.
    if (inspect) {
        auto cfg = llama_model_default_params();
        cfg.vocab_only = true;
        cfg.n_gpu_layers = 0;
        auto model = llama_model_load_from_file(argv[2], cfg);
        if (!model) return 3;
        char arch[128] = {}, pool[32] = {}, size[64] = {};
        llama_model_meta_val_str(model, "general.architecture", arch, sizeof(arch));
        llama_model_meta_val_str(model, "general.size_label", size, sizeof(size));
        bool pooled = llama_model_meta_val_str(model, (std::string(arch)+".pooling_type").c_str(),pool,sizeof(pool)) > 0;
        auto numeric = [&](const char * key) {
            char value[64] = {};
            llama_model_meta_val_str(model, (std::string(arch)+key).c_str(), value, sizeof(value));
            return std::strtoll(value, nullptr, 10);
        };
        const char * tmpl = llama_model_chat_template(model, nullptr);
        bool tools = false;
        if (tmpl) {
            try {
                auto templates = common_chat_templates_init(model, "");
                auto caps = common_chat_templates_get_caps(templates.get());
                tools = caps.value("supports_tools", false) && caps.value("supports_tool_calls", false);
            } catch (...) {}
        }
        json info = {{"architecture", arch}, {"context", numeric(".context_length")},
            {"dimension", numeric(".embedding_length")}, {"parameters",size},
            {"template",tmpl ? tmpl : ""}, {"tools", tools}, {"pooled",pooled},
            {"completion",llama_model_has_decoder(model) && (!pooled || tmpl != nullptr)}};
        std::cout << info.dump() << std::endl;
        llama_model_free(model);
        return 0;
    }
    common_params params;
    if (argc == 6) {
        params.embedding = true;
        if (std::string(argv[5]) == "embed") params.pooling_type = LLAMA_POOLING_TYPE_LAST;
        params.n_ubatch = params.n_batch;
    }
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
            auto & handler = input.front() == 'E' ? routes.post_embeddings_oai : input.front() == 'G' ? routes.post_completions_oai : routes.post_chat_completions;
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
