import json
import sys
import ollama

MODEL = 'llama3.1:8b'
TEMPLATE_VERSION = 'v4'
TEMPLATE = "In the novel {title}: {question} Answer in one sentence."

in_file, out_file = sys.argv[1], sys.argv[2]

with open(in_file) as f:
    questions = [json.loads(line) for line in f]

with open(out_file, 'w') as out:
    for i, q in enumerate(questions):
        title = q['book'].replace(' (novel)', '')
        prompt = TEMPLATE.format(title=title, question=q['question'])
        response = ollama.chat(
            model=MODEL,
            messages=[{'role': 'user', 'content': prompt}],
            options={'temperature': 0}
        )
        row = {
            'id': q['id'],
            'book': q['book'],
            'question': q['question'],
            'model': MODEL,
            'template_version': TEMPLATE_VERSION,
            'prompt': prompt,
            'model_answer': response['message']['content'],
            'gold_answer': q['gold_answer']
        }
        out.write(json.dumps(row) + '\n')
        out.flush()
        print(f"{i + 1}/{len(questions)} done")