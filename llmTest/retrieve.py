import json
import numpy as np
from sentence_transformers import SentenceTransformer

_chunks = [json.loads(line) for line in open('chunks.jsonl', encoding='utf-8')]
_emb = np.load('chunk_embeddings.npy')
_model = SentenceTransformer('all-MiniLM-L6-v2')

def retrieve(book, question, k=3):
    idx = [i for i, c in enumerate(_chunks) if c['book'] == book]
    q = _model.encode([question], normalize_embeddings=True)[0]
    scores = _emb[idx] @ q
    top = np.argsort(-scores)[:k]
    return [{'chunk_id': _chunks[idx[t]]['chunk_id'],
             'score': float(scores[t]),
             'text': _chunks[idx[t]]['text']} for t in top]