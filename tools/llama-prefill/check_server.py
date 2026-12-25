"""Measure prompt reuse on an isolated local llama-server with one slot."""

import http.client
import json


def evaluate(prompt, limit=1):
    body = json.dumps({
        "prompt": prompt,
        "id_slot": 0,
        "cache_prompt": True,
        "n_predict": limit,
        "temperature": 0,
        "stream": False,
    })
    conn = http.client.HTTPConnection("127.0.0.1", 18763, timeout=30)
    try:
        conn.request("POST", "/completion", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"llama-server returned HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def main():
    prefix = "You are a home assistant. " * 8
    probe = evaluate(prefix, limit=0)
    result = evaluate(prefix + "Turn the lights on.")
    print("n_predict=0 returned", probe["tokens_predicted"], "token(s).",
          "Next call reused", result["timings"]["cache_n"], "tokens.")

    # Use equal-length histories to isolate timestamp movement. A generated
    # answer would depend on the weights, so supply a fixed synthetic one.
    system = "Tools: [get_states,find_entities]\nSystem: Check current states before answering.\nUser: "
    stamp = "[Current time is 17:59:12. Today's date is 2026-12-18.]\n"
    first = "check office window\nAssistant: "
    answer = "The office window is closed.\nUser: "
    follow = "and the kitchen window?\nAssistant:"
    for label, old, new in (("moving", "", stamp), ("stable", stamp, "")):
        evaluate("reset the active slot using unrelated text")
        evaluate(system + stamp + first)
        timing = evaluate(system + old + first + answer + new + follow)["timings"]
        print(label, "reused", timing["cache_n"], "evaluated", timing["prompt_n"])


if __name__ == "__main__":
    main()
