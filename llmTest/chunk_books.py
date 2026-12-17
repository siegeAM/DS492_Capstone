import json
from pathlib import Path

CHUNK_WORDS = 150
OVERLAP_WORDS = 30

chunks = []
for path in sorted(Path('books').glob('*.txt')):
    book = path.stem
    words = path.read_text(encoding='utf-8').split()
    step = CHUNK_WORDS - OVERLAP_WORDS
    for i, start in enumerate(range(0, len(words), step)):
        piece = words[start:start + CHUNK_WORDS]
        if len(piece) < 50:
            break
        chunks.append({'chunk_id': f'{book}_{i}', 'book': book, 'text': ' '.join(piece)})

with open('chunks.jsonl', 'w', encoding='utf-8') as f:
    for c in chunks:
        f.write(json.dumps(c) + '\n')

print(len(chunks), 'chunks')