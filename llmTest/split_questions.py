import json
import random
from collections import defaultdict

random.seed(42)
DEV_PER_BOOK = 5  # about 8 dev questions across 4 books; adjust if you like

by_book = defaultdict(list)
with open('questions.jsonl') as f:
    for line in f:
        q = json.loads(line)
        by_book[q['book']].append(q)

dev, test = [], []
for book, qs in by_book.items():
    random.shuffle(qs)
    dev.extend(qs[:DEV_PER_BOOK])
    test.extend(qs[DEV_PER_BOOK:])

with open('dev.jsonl', 'w') as f:
    for q in dev:
        f.write(json.dumps(q) + '\n')

with open('test.jsonl', 'w') as f:
    for q in test:
        f.write(json.dumps(q) + '\n')

print(len(dev), 'dev questions,', len(test), 'test questions')