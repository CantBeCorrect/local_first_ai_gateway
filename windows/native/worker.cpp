// Private stdio bridge to llama.cpp's native inference core. No HTTP listener,
// model downloads, subprocess tools or server command-line argument parsing.
#include "server-context.h"
#include "common/chat.h"
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <thread>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

// Use the same template and tokenizer as the authoritative chat. Comparing
// two different first user tokens excludes the generation marker and any
// template suffix. llama.cpp rechecks actual token IDs on every continuation.
static void prefill(server_routes & routes, json body, int context) {
    const std::function<bool()> stop = [] { return false; };
    auto call = [&](auto & route, const json & payload) {
        const auto text = payload.dump();
        server_http_req req{{}, {}, {}, {}, text, {}, stop};
        auto res = route(req);
        if (!res || res->status != 200 || res->is_stream()) throw std::runtime_error("prefill failed");
        res->on_complete();
        return json::parse(res->data);
    };
    int limit = body.at("limit").get<int>(), batch = body.at("batch").get<int>();
    if (limit < 64 || limit > 65536 || batch < 32 || batch > 2048) throw std::runtime_error("bounds");
    auto & chat = body.at("chat");
    chat["stream"] = false;
    auto tokens = [&](const char * sentinel) {
        chat.at("messages").back()["content"] = sentinel;
        auto rendered = call(routes.post_apply_template, chat).at("prompt");
        return call(routes.post_tokenize, {{"content",rendered},{"add_special",true},{"parse_special",true}})
            .at("tokens").get<std::vector<int>>();
    };
    auto ids = tokens("A");
    auto other = tokens("7");
    size_t count = 0;
    while (count < ids.size() && count < other.size() && ids[count] == other[count]) ++count;
    if (count == ids.size() || count == other.size() || count >= (size_t)context) count = 0;
    count = std::min(count, (size_t)limit);
    size_t done = 0;
    while (done < count) {
        // Cooperative yield before each bounded decode, including after rendering.
        std::cout << "STEP" << std::endl;
        std::string command;
        // stdin is binary on Windows. The agent's WriteLineAsync sends CRLF.
        if (!std::getline(std::cin, command) || (command != "+" && command != "+\r")) break;
        size_t end = std::min(count, done + batch);
        auto result = call(routes.post_completions, {{"prompt",std::vector<int>(ids.begin(),ids.begin()+end)},
            {"n_predict",0},{"cache_prompt",true},{"stream",false}});
        if (result.at("tokens_predicted") != 0 || result.at("tokens_evaluated") != end) throw std::runtime_error("prefill incomplete");
        done = end;
    }
    std::cout << "PREFILLED " << done << std::endl;
}

int main(int argc, char ** argv) {
    const bool inspect = argc == 3 && std::string(argv[1]) == "--inspect";
    if (!inspect && argc != 5 && argc != 6) return 2;
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    common_init();
    ggml_backend_load_all();
#ifdef _WIN32
    if (!inspect) {
        if (const char * cuda_dir = std::getenv("LFAG_CUDA_DIR"); cuda_dir && cuda_dir[0] != '\0') {
            std::error_code ec;
            std::filesystem::path dir(cuda_dir);
            auto plugin = dir / "ggml-cuda.dll";
            if (std::filesystem::is_regular_file(plugin, ec)) {
                auto wdir = dir.wstring();
                SetDllDirectoryW(wdir.c_str());
                auto * cuda_reg = ggml_backend_load(plugin.string().c_str());
                if (cuda_reg && ggml_backend_reg_dev_count(cuda_reg) > 0) {
                    if (auto * vk = ggml_backend_reg_by_name("Vulkan")) {
                        ggml_backend_unload(vk);
                    }
                } else {
                    if (cuda_reg) {
                        ggml_backend_unload(cuda_reg);
                    }
                    SetDllDirectoryW(nullptr);
                }
            }
        }
    }
#endif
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
    } else {
        params.n_batch = 1024;
        params.n_ubatch = 1024;
        params.flash_attn_type = LLAMA_FLASH_ATTN_TYPE_AUTO;
    }
#ifdef _WIN32
    // Match Ollama's Windows loader: sequential buffered reads avoid slow Windows mmap page-faults on GPU upload.
    params.load_mode = LLAMA_LOAD_MODE_NONE;
#endif
    params.model.path = argv[1];
    params.n_ctx = std::stoi(argv[2]);
    params.n_gpu_layers = std::stoi(argv[3]);
    params.cpuparams.n_threads = std::stoi(argv[4]);
    if (params.cpuparams.n_threads == 0) params.cpuparams.n_threads = -1;
    postprocess_cpu_params(params.cpuparams, nullptr);
    postprocess_cpu_params(params.cpuparams_batch, &params.cpuparams);
    if (!params.embedding) {
        if (const char * draft_model = std::getenv("LFAG_DRAFT_MODEL"); draft_model && draft_model[0] != '\0') {
            std::error_code ec;
            if (std::filesystem::is_regular_file(draft_model, ec)) {
                params.speculative.types = { COMMON_SPECULATIVE_TYPE_DRAFT_MTP };
                params.speculative.draft.mparams.path = draft_model;
                params.speculative.draft.n_max = 3;
                params.speculative.draft.backend_sampling = true;
                params.speculative.draft.n_gpu_layers = params.n_gpu_layers;
                params.speculative.draft.cpuparams = params.cpuparams;
                params.speculative.draft.cpuparams_batch = params.cpuparams_batch;
            }
        }
    }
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
            if (input.front() == 'P') {
                prefill(routes, json::parse(input.substr(1)), meta.slot_n_ctx);
                continue;
            }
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
