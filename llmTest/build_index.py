import json
import numpy as np
from sentence_transformers import SentenceTransformer

chunks = [json.loads(line) for line in open('chunks.jsonl', encoding='utf-8')]
model = SentenceTransformer('all-MiniLM-L6-v2')
emb = model.encode([c['text'] for c in chunks], batch_size=64,
                   show_progress_bar=True, normalize_embeddings=True)
np.save('chunk_embeddings.npy', emb)
print(emb.shape)