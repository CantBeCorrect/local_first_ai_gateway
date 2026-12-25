"""Write a tiny, untrained decoder for CPU cache tests. Requires gguf 0.19.0."""

import sys
from pathlib import Path

import numpy as np
from gguf import GGUFWriter


def main():
    tools = "--tools" in sys.argv
    path = Path("toy-tools.gguf" if tools else "toy.gguf")
    if path.exists():
        raise SystemExit(f"{path} already exists")
    writer = GGUFWriter(path, "llama")
    writer.add_name("Synthetic test weights")
    if tools:
        writer.add_chat_template("""{% for tool in tools %}Tool {{ tool.function.name }} {{ tool.function.parameters | tojson }}
{% endfor %}{% for m in messages %}{{ m.role }}: {{ m.content }}
{% if m.tool_calls %}{% for call in m.tool_calls %}<tool_call>{{ call.function | tojson }}</tool_call>
{% endfor %}{% endif %}{% endfor %}{% if add_generation_prompt %}assistant: {% endif %}""")
    else:
        writer.add_chat_template("{% for m in messages %}{{ m.role }}: {{ m.content }}\n{% endfor %}{% if add_generation_prompt %}assistant: {% endif %}")
    writer.add_context_length(4096)
    writer.add_embedding_length(64)
    writer.add_feed_forward_length(128)
    writer.add_block_count(2)
    writer.add_head_count(2)
    writer.add_head_count_kv(2)
    writer.add_layer_norm_rms_eps(1e-5)
    writer.add_tokenizer_model("llama")
    tokens = ["<unk>", "<s>", "</s>"] + [f"<0x{i:02X}>" for i in range(256)]
    tokens += [chr(i) for i in range(33, 127)] + ["▁"]
    writer.add_token_list(tokens)
    writer.add_token_scores([0.0] * len(tokens))
    writer.add_token_types([2, 3, 3] + [6] * 256 + [1] * (len(tokens) - 259))
    writer.add_bos_token_id(1)
    writer.add_eos_token_id(2)
    writer.add_unk_token_id(0)
    rng = np.random.default_rng(42)

    def matrix(name, rows, cols=64):
        weights = 0.02 * rng.standard_normal((rows, cols))
        writer.add_tensor(name + ".weight", weights.astype(np.float32))

    def norm(name):
        writer.add_tensor(name + ".weight", np.ones(64, dtype=np.float32))

    matrix("token_embd", len(tokens))
    norm("output_norm")
    matrix("output", len(tokens))
    for i in range(2):
        prefix = f"blk.{i}."
        for name in ("attn_norm", "ffn_norm"):
            norm(prefix + name)
        for name in ("attn_q", "attn_k", "attn_v", "attn_output"):
            matrix(prefix + name, 64)
        matrix(prefix + "ffn_gate", 128)
        matrix(prefix + "ffn_up", 128)
        matrix(prefix + "ffn_down", 64, 128)
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()


if __name__ == "__main__":
    main()
