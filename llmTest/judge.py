import json
import re
import ollama
from retrieve import retrieve, format_hits
JUDGE_MODEL = "llama3.2"
VALID_VERDICTS = ("Supported", "Contradicted", "Inconclusive")
TOP_K=3

SYSTEM_PROMPT = (
    "You are a strict factual grounding judge. "
    "Decide whether the given Claim is Supported, Contradicted, or "
    "Inconclusive based ONLY on the provided Passage(s).\n"
    "- Supported: Explicitly stated in or reinforced by the passage(s).\n"
    "- Contradicted: Directly conflicts with or is refuted by the passage(s).\n"
    "- Inconclusive: The passage(s) neither confirm nor refute the claim.\n\n"
    "Reply ONLY with valid JSON:\n"
    '{"verdict": "Supported" | "Contradicted" | "Inconclusive", "reason": "short explanation"}'
)

USER_TEMPLATE = (
    "Question:\n{question}\n\n"
    "Passage(s):\n{context}\n\n"
    "Claim:\n{claim}"
)


def _parse_verdict(raw: str) -> tuple[str, str]:
    match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if match:
        try:
            obj = json.loads(match.group(0))
            v_raw = str(obj.get("verdict", "")).strip().lower()
            reason = str(obj.get("reason", "")).strip()
            for label in VALID_VERDICTS:
                if v_raw == label.lower() or re.search(rf"\b{label.lower()}\b", v_raw):
                    return label, reason
        except json.JSONDecodeError:
            pass

    lower = raw.lower()
    for label in VALID_VERDICTS:
        if re.search(rf"\b{label.lower()}\b", lower):
            return label, raw.strip()
    return "Inconclusive", raw.strip()


def judge_single_claim(question: str, context: str, claim: str, model: str = JUDGE_MODEL) -> dict:
    resp = ollama.chat(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": USER_TEMPLATE.format(question=question, context=context, claim=claim),
            },
        ],
        options={"temperature": 0},
    )
    content = resp["message"]["content"].strip()
    verdict, reason = _parse_verdict(content)
    return {"claim": claim, "verdict": verdict, "reason": reason}


def run_judge(claims_path: str, contexts_by_id: dict[str, str], out_path: str, model: str = JUDGE_MODEL):
    rows = [json.loads(line) for line in open(claims_path, encoding="utf-8") if line.strip()]

    with open(out_path, "w", encoding="utf-8") as out:
        for i, row in enumerate(rows):
            qid = row["id"]
            question = row["question"]
            claims = row.get("claims") or []
            context = contexts_by_id.get(qid, "")

            judged_claims = [
                judge_single_claim(question=question, context=context, claim=c, model=model)
                for c in claims
            ]

            counts = {k: 0 for k in VALID_VERDICTS}
            for jc in judged_claims:
                counts[jc["verdict"]] += 1

            result = {
                "id": qid,
                "question": question,
                "model_answer": row.get("model_answer", ""),
                "num_claims": len(judged_claims),
                "counts": counts,
                "judged_claims": judged_claims,
                "judge_model": model,
            }
            out.write(json.dumps(result) + "\n")
            out.flush()
            print(f"{i + 1}/{len(rows)} ({qid}): {counts}")
def build_contexts_by_id(claims_rows: list[dict], rag_results_path: str) -> dict[str, str]:
    contexts_by_id: dict[str, str] = {}
    books_by_id: dict[str, str] = {}

    try:
        with open(rag_results_path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                r = json.loads(line)
                qid = r["id"]
                if r.get("book"):
                    books_by_id[qid] = r["book"]
                if r.get("context"):
                    contexts_by_id[qid] = r["context"]
                elif r.get("hits"):
                    contexts_by_id[qid] = format_hits(r.get("book", ""), r["hits"])
    except FileNotFoundError:
        pass

    for row in claims_rows:
        qid = row["id"]
        if qid in contexts_by_id:
            continue
        if row.get("context"):
            contexts_by_id[qid] = row["context"]
        elif row.get("hits"):
            contexts_by_id[qid] = format_hits(row.get("book", books_by_id.get(qid, "")), row["hits"])
        else:
            book = row.get("book") or books_by_id.get(qid, "")
            if book:
                hits = retrieve(book, row["question"], k=TOP_K)
                contexts_by_id[qid] = format_hits(book, hits)
            else:
                contexts_by_id[qid] = ""

    return contexts_by_id

def main():
    with open("dev_claims.jsonl", encoding="utf-8") as f:
        claims_rows = [json.loads(line) for line in f if line.strip()]
    contexts_by_id = build_contexts_by_id(claims_rows, "test_results_baseline.jsonl")
    run_judge("dev_claims.jsonl", contexts_by_id, "judged_results.jsonl", model=JUDGE_MODEL)

if __name__ == "__main__":
    main()