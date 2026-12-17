import json
import ollama

questions = []
with open('questions.jsonl') as f:
    for line in f:
        questions.append(json.loads(line))

for q in questions[:3]:
    response = ollama.chat(
        model='llama3.2',
        messages=[{'role': 'user', 'content': q['question']}],
        options={'temperature': 0}
    )
    print(f"Book: {q['book']}")
    print(f"Question: {q['question']}")
    print(f"Model answer: {response['message']['content']}")
    print(f"Gold answer: {q['gold_answer']}")
    print('---')