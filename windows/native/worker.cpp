// Private stdio bridge to llama.cpp's native inference core. No HTTP listener,
// model downloads, subprocess tools or server command-line argument parsing.
#include "server-context.h"
#include "common/chat.h"
#include "gguf.h"
#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <limits>
#include <memory>
#include <string>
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

static bool read_gguf_u32(struct gguf_context * ctx, const std::string & key, uint32_t & out) {
    int64_t id = gguf_find_key(ctx, key.c_str());
    if (id < 0) return false;
    constexpr uint64_t u32_max = std::numeric_limits<uint32_t>::max();
    switch (gguf_get_kv_type(ctx, id)) {
        case GGUF_TYPE_UINT32: out = gguf_get_val_u32(ctx, id); return true;
        case GGUF_TYPE_INT32:  { auto v = gguf_get_val_i32(ctx, id); if (v < 0) return false; out = (uint32_t)v; return true; }
        case GGUF_TYPE_UINT64: { auto v = gguf_get_val_u64(ctx, id); if (v > u32_max) return false; out = (uint32_t)v; return true; }
        case GGUF_TYPE_INT64:  { auto v = gguf_get_val_i64(ctx, id); if (v < 0 || (uint64_t)v > u32_max) return false; out = (uint32_t)v; return true; }
        default: return false;
    }
}

// Header-only check for embedded NextN/MTP draft weights and MoE architecture metadata.
// Verifies both the metadata layer count and the first NextN projection tensor so
// trunk-only GGUFs that retain nextn_predict_layers metadata are not misidentified.
struct gguf_probe_info {
    bool has_embedded_mtp = false;
    uint32_t expert_count = 0;
    uint32_t expert_used_count = 0;
};

static gguf_probe_info probe_gguf(const char * path) {
    gguf_probe_info info;
    struct gguf_init_params gp = { /*.no_alloc =*/ true, /*.ctx =*/ nullptr };
    struct gguf_context * ctx = gguf_init_from_file(path, gp);
    if (!ctx) return info;
    int64_t arch_id = gguf_find_key(ctx, "general.architecture");
    if (arch_id >= 0 && gguf_get_kv_type(ctx, arch_id) == GGUF_TYPE_STRING) {
        std::string arch = gguf_get_val_str(ctx, arch_id);
        uint32_t n_layer_all = 0, n_layer_nextn = 0;
        if (read_gguf_u32(ctx, arch + ".block_count", n_layer_all) &&
            read_gguf_u32(ctx, arch + ".nextn_predict_layers", n_layer_nextn) &&
            n_layer_nextn > 0 && n_layer_nextn < n_layer_all) {
            uint32_t first_mtp = n_layer_all - n_layer_nextn;
            std::string probe = "blk." + std::to_string(first_mtp) + ".nextn.eh_proj.weight";
            info.has_embedded_mtp = gguf_find_tensor(ctx, probe.c_str()) >= 0;
        }
        read_gguf_u32(ctx, arch + ".expert_count", info.expert_count);
        read_gguf_u32(ctx, arch + ".expert_used_count", info.expert_used_count);
    }
    gguf_free(ctx);
    return info;
}

static int env_int(const char * name, int fallback, int min_v, int max_v) {
    const char * raw = std::getenv(name);
    if (!raw || raw[0] == '\0') return fallback;
    char * end = nullptr;
    long v = std::strtol(raw, &end, 10);
    if (end == raw || (end && *end != '\0') || v < min_v || v > max_v) return fallback;
    return (int) v;
}

static std::string env_str(const char * name, const char * fallback) {
    const char * raw = std::getenv(name);
    return (raw && raw[0] != '\0') ? std::string(raw) : std::string(fallback);
}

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
    bool cuda_active = false;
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
                    cuda_active = true;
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
            {"expert_count", numeric(".expert_count")}, {"expert_used_count", numeric(".expert_used_count")},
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
    const int requested_threads = std::stoi(argv[4]);
    params.cpuparams.n_threads = requested_threads == 0 ? -1 : requested_threads;
    postprocess_cpu_params(params.cpuparams, nullptr);
    postprocess_cpu_params(params.cpuparams_batch, &params.cpuparams);
    const gguf_probe_info probed = params.embedding ? gguf_probe_info{} : probe_gguf(argv[1]);
    bool auto_embedded_mtp = false;
    std::string mtp_mode = "none";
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
                mtp_mode = "external";
            }
        } else if (probed.has_embedded_mtp) {
            params.speculative.types = { COMMON_SPECULATIVE_TYPE_DRAFT_MTP };
            params.speculative.draft.n_max = 4;
            params.speculative.draft.backend_sampling = true;
            params.speculative.draft.n_gpu_layers = params.n_gpu_layers;
            params.speculative.draft.cpuparams = params.cpuparams;
            params.speculative.draft.cpuparams_batch = params.cpuparams_batch;
            auto_embedded_mtp = true;
            mtp_mode = "embedded";
        }
    }
    const size_t ntbo = llama_max_tensor_buft_overrides();
    bool moe_cache_attempted = false;
    if (!params.embedding) {
        const int reserve_mib = env_int("LFAG_MOE_VRAM_RESERVE_MIB", 0, 0, 131072);
        if (reserve_mib > 0) {
            params.fit_params_target.assign(llama_max_devices(), (size_t) reserve_mib * 1024ULL * 1024ULL);
        }
        // Keep our bounded 1024 batch/ubatch ceiling for cooperative voice prefill yields.
        params.moe_cache_fit_keep.n_batch = true;
        params.moe_cache_fit_keep.threads = requested_threads > 0;
        params.moe_cache_fit_keep.threads_batch = requested_threads > 0;
        params.moe_cache_fit_keep.load_mode = false;
        const std::string moe_mode = env_str("LFAG_MOE_CACHE_MODE", "off");
        const int moe_cache_mib = env_int("LFAG_MOE_CACHE_MIB", 0, 0, 131072);
        const int moe_cpu_layers = env_int("LFAG_MOE_CPU_LAYERS", -1, -1, 1024);
        const int moe_cpu_share_pct = env_int("LFAG_MOE_CPU_SHARE_PCT", 0, 0, 100);
        const bool mode_allowed = moe_mode == "auto" || moe_mode == "manual" || (moe_mode == "cuda_only" && cuda_active);
        if (mode_allowed && params.n_gpu_layers != 0 && probed.expert_count > 0 && moe_cpu_layers != 0) {
            if (moe_cpu_layers > 0 && ntbo > 1) {
                const int capped_layers = std::min<int>(moe_cpu_layers, (int) (ntbo - 1));
                llm_add_n_cpu_ffn_overrides(capped_layers, LLM_FFN_EXPS_REGEX, params.tensor_buft_overrides);
            }
            if (moe_cpu_share_pct > 0) {
                params.moe_cache_cpu_share = (float) moe_cpu_share_pct / 100.0f;
                params.moe_cache_fit_keep.cpu_share = true;
            }
            if (moe_mode == "manual") {
                if (moe_cache_mib > 0) {
                    if (moe_cpu_layers < 0) {
                        params.tensor_buft_overrides.push_back(llm_ffn_exps_cpu_override());
                    }
                    params.moe_cache_size = (size_t) moe_cache_mib * 1024ULL * 1024ULL;
                    moe_cache_attempted = true;
                } else if (moe_cpu_layers > 0) {
                    moe_cache_attempted = true;
                }
            } else {
                if (moe_cache_mib > 0) {
                    params.moe_cache_size = (size_t) moe_cache_mib * 1024ULL * 1024ULL;
                }
                params.moe_cache_fit = true;
                moe_cache_attempted = true;
            }
        }
    }
    // Pre-allocate tensor_buft_overrides for common_fit_params (matching common/arg.cpp).
    // Without this buffer, common_fit_params aborts on models larger than free VRAM (e.g. MoE
    // models), leaving all layers on GPU and causing slow Windows WDDM shared-memory paging.
    auto pad_tbo = [&]() {
        while (params.tensor_buft_overrides.size() < ntbo) {
            params.tensor_buft_overrides.push_back({nullptr, nullptr});
        }
        if (params.tensor_buft_overrides.empty() || params.tensor_buft_overrides.back().pattern != nullptr) {
            params.tensor_buft_overrides.push_back({nullptr, nullptr});
        }
    };
    pad_tbo();
    params.n_parallel = 1;
    // Retain bounded host-RAM prompt checkpoints for chat workers so SWA models
    // (e.g. Gemma) can reuse static system/tool prefixes across conversations.
    params.cache_ram_mib = params.embedding ? 0 : env_int("LFAG_CACHE_RAM_MIB", 1024, 0, 16384);
    params.cache_idle_slots = false;
    params.offline = true;
    params.use_jinja = true;
    if (params.moe_cache_fit) {
        // Resolve MoE cache size once up front so READY reports the actual allocated MiB.
        common_moe_cache_fit(params);
        pad_tbo();
    }
    auto ctx = std::make_unique<server_context>();
    auto routes = std::make_unique<server_routes>(params, *ctx);
    bool loaded = ctx->load_model(params);
    if (!loaded && moe_cache_attempted) {
        // Fallback: retry with standard static offload if the backend/driver rejects dynamic MoE caching.
        routes.reset();
        ctx.reset();
        params.moe_cache_fit = false;
        params.moe_cache_size = 0;
        params.moe_cache_cpu_share = 0.0f;
#ifdef _WIN32
        params.load_mode = LLAMA_LOAD_MODE_NONE;
#endif
        params.tensor_buft_overrides.assign(ntbo, {nullptr, nullptr});
        moe_cache_attempted = false;
        ctx = std::make_unique<server_context>();
        routes = std::make_unique<server_routes>(params, *ctx);
        loaded = ctx->load_model(params);
    }
    if (!loaded && auto_embedded_mtp) {
        // Fallback: retry without embedded MTP if an architecture has NextN weights but cannot open an MTP context.
        routes.reset();
        ctx.reset();
        params.speculative.types.clear();
        params.tensor_buft_overrides.assign(ntbo, {nullptr, nullptr});
        mtp_mode = "none";
        ctx = std::make_unique<server_context>();
        routes = std::make_unique<server_routes>(params, *ctx);
        loaded = ctx->load_model(params);
    }
    if (!loaded) return 3;
    routes->update_meta(*ctx);
    std::thread loop([&] { ctx->start_loop(); });
    const auto meta = ctx->get_meta();
    const auto & caps = meta.chat_template_caps;
    bool tools = caps.value("supports_tools", false) && caps.value("supports_tool_calls", false);
    const size_t active_moe_cache_mib = params.moe_cache_size / (1024ULL * 1024ULL);
    std::cout << "READY " << meta.slot_n_ctx << " " << (tools ? "tools" : "text") << " " << mtp_mode << " " << active_moe_cache_mib << std::endl;
    const std::function<bool()> stop = [] { return false; };
    std::string input;
    while (std::getline(std::cin, input)) {
        if (input.empty()) break;
        try {
            if (input.front() == 'P') {
                prefill(*routes, json::parse(input.substr(1)), meta.slot_n_ctx);
                continue;
            }
            server_http_req req{{}, {}, {}, {}, input.substr(1), {}, stop};
            auto & handler = input.front() == 'E' ? routes->post_embeddings_oai : input.front() == 'G' ? routes->post_completions_oai : routes->post_chat_completions;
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
    ctx->terminate();
    loop.join();
}
