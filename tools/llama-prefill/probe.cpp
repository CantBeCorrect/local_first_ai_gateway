// Standalone llama.cpp b13368 experiment. No gateway, network or sampler.
// Compare the final logits from one full prompt with a split prefill in the
// same context. The fixture mimics rendered text, not a model's chat template.
#include <llama.h>
#include <algorithm>
#include <cmath>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

using Tokens = std::vector<llama_token>;
using Logits = std::vector<float>;

static Tokens tokenize(const llama_vocab * vocab, const std::string & text) {
    Tokens tokens(text.size() + 16);
    const int n = llama_tokenize(vocab, text.data(), text.size(), tokens.data(), tokens.size(), true, false);
    if (n <= 0) throw std::runtime_error("tokenization failed");
    tokens.resize(n);
    return tokens;
}

// Prefix batches request no output. Only the last token of the complete
// prompt needs logits. The caller retains the context between both phases.
static void evaluate(llama_context * ctx, const Tokens & tokens, size_t start, bool final) {
    std::unique_ptr<llama_batch_ext, decltype(&llama_batch_ext_free)> batch(
        llama_batch_ext_init(ctx), llama_batch_ext_free);
    if (!batch || start >= tokens.size() || tokens.size() > llama_n_ctx(ctx))
        throw std::runtime_error("invalid batch or prompt length");
    while (start < tokens.size()) {
        llama_batch_ext_clear(batch.get());
        const size_t end = std::min(tokens.size(), start + llama_n_batch(ctx));
        for (; start < end; ++start) {
            const llama_pos pos = static_cast<llama_pos>(start);
            const int i = llama_batch_ext_add_token(batch.get(), 0, tokens[start]);
            if (i < 0 || !llama_batch_ext_set_pos(batch.get(), i, &pos) ||
                !llama_batch_ext_set_output_logits(batch.get(), i, final && start + 1 == tokens.size()))
                throw std::runtime_error("failed to populate batch");
        }
        if (llama_process(ctx, LLAMA_PROCESS_TYPE_DECODE, batch.get()) != 0)
            throw std::runtime_error("prompt evaluation failed");
    }
    llama_synchronize(ctx);
}

static Logits scores(llama_context * ctx, int size) {
    const auto * values = llama_get_logits_ith(ctx, -1);
    if (!values || !std::all_of(values, values + size, [](float x) { return std::isfinite(x); }))
        throw std::runtime_error("missing or nonfinite logits");
    return {values, values + size};
}

static bool compare(llama_context * ctx, const llama_vocab * vocab,
                    const std::string & prefix, const std::string & full) {
    auto memory = llama_get_memory(ctx);
    const int size = llama_vocab_n_tokens(vocab);
    const auto complete = tokenize(vocab, full);
    llama_memory_clear(memory, true);
    evaluate(ctx, complete, 0, true);
    const auto reference = scores(ctx, size);

    llama_memory_clear(memory, true);
    const auto early = tokenize(vocab, prefix);
    evaluate(ctx, early, 0, false);
    if (llama_memory_seq_pos_max(memory, 0) + 1 != static_cast<llama_pos>(early.size()))
        throw std::runtime_error("prefix was not retained");

    // Re-tokenize the final prompt as a whole. A merge at the boundary can
    // change the last prefix token even when the text starts identically.
    const auto actual = tokenize(vocab, full);
    const bool reuse = early.size() < actual.size() && std::equal(early.begin(), early.end(), actual.begin());
    if (!reuse) llama_memory_clear(memory, true);
    const size_t kept = reuse ? early.size() : 0;
    evaluate(ctx, actual, kept, true);
    const auto split = scores(ctx, size);
    float max_delta = 0;
    for (int i = 0; i < size; ++i) max_delta = std::max(max_delta, std::abs(split[i] - reference[i]));
    const auto best = [](const Logits & v) { return std::max_element(v.begin(), v.end()) - v.begin(); };
    const bool same = best(reference) == best(split);
    std::cout << "prefilled=" << early.size() << " reused=" << kept << " evaluated_after="
              << actual.size() - kept << " max_logit_delta=" << max_delta << " same_top=" << same << '\n';
    if (!same) throw std::runtime_error("different highest-scoring token");
    return reuse;
}

int main(int argc, char ** argv) try {
    if (argc != 2) throw std::runtime_error("usage: llama-prefill-probe MODEL.gguf");
    ggml_backend_load_all();
    llama_backend_init();
    auto mp = llama_model_default_params();
    mp.n_gpu_layers = 0;
    std::unique_ptr<llama_model, decltype(&llama_model_free)> model(
        llama_model_load_from_file(argv[1], mp), llama_model_free);
    if (!model) throw std::runtime_error("could not load model");
    auto cp = llama_context_default_params();
    cp.n_ctx = 2048;
    cp.n_batch = 128;
    cp.n_threads = cp.n_threads_batch = 1;
    std::unique_ptr<llama_context, decltype(&llama_free)> ctx(llama_init_from_model(model.get(), cp), llama_free);
    if (!ctx || !llama_get_memory(ctx.get())) throw std::runtime_error("no decoder memory");
    const auto * vocab = llama_model_get_vocab(model.get());
    const std::string prefix =
        "Tools: [{\"name\":\"get_states\",\"parameters\":{\"type\":\"object\",\"properties\":"
        "{\"entity_id\":{\"type\":\"string\"}}}}]\nSystem: Check current states before answering.\nUser:";
    const std::string suffix = " Is the kitchen light on?\nAssistant:";
    if (!compare(ctx.get(), vocab, prefix, prefix + suffix))
        throw std::runtime_error("no exact token prefix on this tokenizer");
    if (compare(ctx.get(), vocab, prefix, "System: No tools available.\nUser:" + suffix))
        throw std::runtime_error("reused a mismatched prefix");
    ctx.reset();
    model.reset();
    llama_backend_free();
    return 0;
} catch (const std::exception & e) {
    std::cerr << e.what() << '\n';
    return 1;
}
