from datasets import load_dataset
import json

my_books = ['The Art of War', 'Persuasion (novel)']  # paste exact titles from Step 2
max_per_book = 10

ds = load_dataset('deepmind/narrativeqa', split='test')
counts = {b: 0 for b in my_books}
results = []

for row in ds:
    title = row['document']['summary']['title']
    if title in my_books and counts[title] < max_per_book and row['answers']:
        results.append({
            'book': title,
            'question': row['question']['text'],
            'gold_answer': row['answers'][0]['text']
        })
        counts[title] += 1

print(counts)

with open('questions.jsonl', 'w') as f:
    for i, r in enumerate(results):
        f.write(json.dumps({'id': f'q{i}', 'source': 'benchmark', **r}) + '\n')