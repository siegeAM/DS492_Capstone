import json
import re
import ollama

MODEL = 'llama3.2'
PROMPT_VERSION = 'v1'

PROMPT = """Break the answer below into short, independent factual claims.

Rules:
- Each claim states one fact that can be checked on its own.
- Each claim must make sense without the others: replace pronouns like "he" or "she" with the person's name.
- Use only information stated in the answer. Do not add facts.
- If the answer gives no claims (for example, "I don't know"), return an empty list.
- If other claims exist, make the first claim "The book in question is " followed by the title
- If a generated claim is similar to another, delete that claim. 
Return only a JSON list of strings.

Question: {question}
Answer: {answer}"""


def decompose(question, answer):
    response = ollama.chat(
        model=MODEL,
        messages=[{'role': 'user', 'content': PROMPT.format(question=question, answer=answer)}],
        options={'temperature': 0}
    )
    raw = response['message']['content']
    match = re.search(r'\[.*\]', raw, re.DOTALL)
    try:
        return json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        return None


rows = [json.loads(line) for line in open('dev_results_v2.jsonl', encoding='utf-8')]
fails = 0
with open('dev_claims.jsonl', 'w', encoding='utf-8') as out:
    for r in rows:
        claims = decompose(r['question'], r['model_answer'])
        if claims is None:
            fails += 1
        out.write(json.dumps({
            'id': r['id'],
            'question': r['question'],
            'model_answer': r['model_answer'],
            'claims': claims,
            'prompt_version': PROMPT_VERSION
        }) + '\n')

print(f"{len(rows)} answers processed, {fails} parse failures")