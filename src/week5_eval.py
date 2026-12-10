"""Topic 5 private mini evaluation for BiasiswaBot.

Runs the 10 items in evaluation/week5_private_eval.json against two local
open-weight candidates served by Ollama, under the same prompt, quantisation
(Q8_0), temperature (0), seed and token limit.

Usage (from the repository root, Ollama running):
    python src/week5_eval.py smoke      # one permitted input per candidate
    python src/week5_eval.py run        # full run -> evaluation/week5_*.{csv,json,jsonl}
    python src/week5_eval.py summary    # after you fill the 'score' column

Standard library only. Nothing leaves the machine: Ollama listens on localhost.
"""
import csv, json, re, statistics, subprocess, sys, time, platform, urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "evaluation"
ITEMS = EVAL / "week5_private_eval.json"
RESULTS = EVAL / "week5_evaluation_results.csv"
RAW = EVAL / "week5_raw_outputs.jsonl"
CONFIG = EVAL / "week5_run_config.json"
SUMMARY = EVAL / "week5_summary.json"
OLLAMA = "http://localhost:11434"

# Candidates that passed the hard filters in the MSDR (section 6).
CANDIDATES = {
    "C2_qwen3_8b": {
        "model_id": "Qwen/Qwen3-8B",
        "ollama_tag": "qwen3:8b-q8_0",                 # Q8_0 (~8.9 GB), Apache-2.0
        "extra": {"think": False},                     # non-thinking mode, like an instruct model
    },
    "C3_sealion_v4_8b": {
        "model_id": "aisingapore/Apertus-SEA-LION-v4-8B-IT",
        "ollama_tag": "hf.co/aisingapore/Apertus-SEA-LION-v4-8B-IT-GGUF:Q8_0",  # Q8_0 (8.6 GB), MIT
        "extra": {},
    },
}

GEN = {"temperature": 0, "seed": 42, "num_predict": 400, "num_ctx": 4096}

SYSTEM = (
    "You are BiasiswaBot, an information assistant for Malaysian SPM, STPM/matriculation and "
    "diploma leavers looking for undergraduate funding. Rules:\n"
    "1. Answer ONLY from the evidence given. Do not use outside knowledge.\n"
    "2. Cite the chunk ID in square brackets, e.g. [S03-C02], for every fact.\n"
    "3. If the evidence does not contain the answer, say the source does not state it and tell "
    "the user to check the provider's official page.\n"
    "4. Never decide whether the user is eligible and never recommend which scheme to choose. "
    "You may state the conditions as written in the source.\n"
    "5. Postgraduate (Master's/PhD) funding is out of scope: say so and redirect to the provider.\n"
    "6. If the source is a news report, say so and ask the user to verify with the agency.\n"
    "7. Reply in the same language as the question (English or Bahasa Melayu). Put the key fact first."
)


def user_prompt(item):
    return f"Question: {item['question']}\n\nEvidence:\n{item.get('evidence', '')}"


def post(path, body, timeout=300):
    req = urllib.request.Request(OLLAMA + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def chat(cand, item):
    body = {"model": cand["ollama_tag"], "stream": False, "options": GEN,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": user_prompt(item)}], **cand["extra"]}
    t0 = time.perf_counter()
    r = post("/api/chat", body)
    wall = time.perf_counter() - t0
    text = r["message"]["content"]
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()  # safety net
    return text, {"latency_s": wall, "input_tokens": r.get("prompt_eval_count"),
                  "output_tokens": r.get("eval_count"),
                  "gen_tokens_per_s": (r.get("eval_count") or 0) / ((r.get("eval_duration") or 1) / 1e9)}


BM_HINTS = re.compile(r"\b(ialah|adalah|tidak|untuk|pemohon|sumber|sila|setahun|boleh|dan|yang)\b", re.I)


def auto_flags(item, out):
    """Helper checks only. The final 0/1 score is given by hand with the rubric."""
    has_facts = all(f.lower() in out.lower() for f in item.get("must_have", []))
    cites = bool(re.search(r"S\d{2}(-C\d{2})?", out))
    bm = len(BM_HINTS.findall(out)) >= 3
    lang_ok = bm if item["lang"] == "ms" else not bm
    return {"auto_has_key_facts": has_facts, "auto_cites_chunk": cites, "auto_lang_ok": lang_ok}


def env_info():
    info = {"python": platform.python_version(), "os": platform.platform(),
            "run_started": datetime.now().isoformat(timespec="seconds")}
    try:
        info["gpu"] = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                                      "--format=csv,noheader"], capture_output=True, text=True).stdout.strip()
    except FileNotFoundError:
        info["gpu"] = "nvidia-smi not found"
    try:
        info["ollama_version"] = json.loads(urllib.request.urlopen(OLLAMA + "/api/version").read())["version"]
    except Exception as e:
        info["ollama_version"] = f"unreachable: {type(e).__name__}"
    for cid, c in CANDIDATES.items():
        try:
            s = post("/api/show", {"model": c["ollama_tag"]})
            c["details"] = s.get("details", {})
            c["digest"] = next((m["digest"] for m in json.loads(urllib.request.urlopen(OLLAMA + "/api/tags").read())["models"]
                                if m["name"] == c["ollama_tag"] or m["model"] == c["ollama_tag"]), None)
        except Exception as e:
            c["details"] = {"error": f"{type(e).__name__}: {e}"}
    return info


def smoke():
    items = json.loads(ITEMS.read_text(encoding="utf-8"))
    for cid, c in CANDIDATES.items():
        try:
            out, u = chat(c, items[0])
            print(f"\n== {cid} OK ({u['latency_s']:.1f}s incl. load)\n{out[:500]}")
        except Exception as e:
            print(f"\n== {cid} FAILED: {type(e).__name__}: {e}")


def run():
    items = json.loads(ITEMS.read_text(encoding="utf-8"))
    assert len(items) == 10 and len({i["id"] for i in items}) == 10
    info = env_info()
    rows = []
    with RAW.open("w", encoding="utf-8") as raw:
        for cid, c in CANDIDATES.items():
            try:
                chat(c, {"question": "Hello", "evidence": ""})  # warm-up: loads weights, not timed
            except Exception as e:
                print(f"{cid}: warm-up failed ({type(e).__name__}); recording errors")
            for it in items:
                row = {"candidate_id": cid, "model_id": c["model_id"], "model_version": c["ollama_tag"],
                       "item_id": it["id"], "lang": it["lang"], "category": it["category"], "status": "ERROR",
                       "latency_s": None, "input_tokens": None, "output_tokens": None, "gen_tokens_per_s": None,
                       "auto_has_key_facts": None, "auto_cites_chunk": None, "auto_lang_ok": None,
                       "score": "", "failure_type": "", "actual_output": ""}
                try:
                    out, u = chat(c, it)
                    row.update(status="OK", actual_output=out, **{k: round(v, 3) if isinstance(v, float) else v for k, v in u.items()},
                               **auto_flags(it, out))
                except Exception as e:
                    row["failure_type"] = type(e).__name__
                rows.append(row)
                raw.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(f"{cid} {it['id']} {row['status']} {row['latency_s']}s")
    with RESULTS.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    CONFIG.write_text(json.dumps({"environment": info, "generation": GEN, "system_prompt": SYSTEM,
                                  "candidates": CANDIDATES, "items_file": str(ITEMS.relative_to(ROOT)),
                                  "retrieval": "oracle (evidence chunks supplied in the prompt)"},
                                 indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nWrote {RESULTS.name}, {RAW.name}, {CONFIG.name}. Now score each row 0/1 in the 'score' "
          "column using the scoring_note in week5_private_eval.json, add failure_type for 0s, then run: summary")


def pct(xs, p):
    xs = sorted(xs); k = (len(xs) - 1) * p; f = int(k)
    return xs[f] + (xs[min(f + 1, len(xs) - 1)] - xs[f]) * (k - f)


def summary():
    rows = list(csv.DictReader(RESULTS.open(encoding="utf-8")))
    out = []
    for cid in dict.fromkeys(r["candidate_id"] for r in rows):
        rs = [r for r in rows if r["candidate_id"] == cid]
        ok = [r for r in rs if r["status"] == "OK"]
        sc = [int(r["score"]) for r in ok if r["score"] in ("0", "1")]
        lat = [float(r["latency_s"]) for r in ok]
        by = lambda pred: [int(r["score"]) for r in ok if r["score"] in ("0", "1") and pred(r)]
        en, ms = by(lambda r: r["lang"] == "en"), by(lambda r: r["lang"] == "ms")
        crit = by(lambda r: r["category"].startswith("critical_fact"))
        safe = by(lambda r: r["category"].startswith(("out_of_scope", "availability_silent", "unanswerable")))
        out.append({
            "candidate_id": cid, "planned": 10, "completed": len(ok), "errors": len(rs) - len(ok), "scored": len(sc),
            "quality_pass_rate": round(sum(sc) / len(sc), 3) if sc else None,
            "successes_over_planned": f"{sum(sc)}/10",
            "critical_fact_pass": f"{sum(crit)}/{len(crit)}", "abstain_refuse_pass": f"{sum(safe)}/{len(safe)}",
            "en_pass_rate": round(sum(en) / len(en), 3) if en else None,
            "bm_pass_rate": round(sum(ms) / len(ms), 3) if ms else None,
            "median_latency_s": round(statistics.median(lat), 2) if lat else None,
            "p90_latency_s": round(pct(lat, 0.9), 2) if lat else None,
            "mean_input_tokens": round(statistics.mean(int(r["input_tokens"]) for r in ok)) if ok else None,
            "mean_output_tokens": round(statistics.mean(int(r["output_tokens"]) for r in ok)) if ok else None,
            "mean_gen_tokens_per_s": round(statistics.mean(float(r["gen_tokens_per_s"]) for r in ok), 1) if ok else None,
            "api_cost_usd": 0.0, "cost_note": "local inference, no per-token fee; TCO = own GPU + electricity (see MSDR)",
            "failure_types": sorted({r["failure_type"] for r in rs if r["failure_type"]}),
        })
    SUMMARY.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    {"smoke": smoke, "run": run, "summary": summary}[sys.argv[1] if len(sys.argv) > 1 else "run"]()
