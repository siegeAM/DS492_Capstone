import csv
import json
import re
import string
from collections import Counter

IN_FILE = 'test_results_baseline.jsonl'
OUT_FILE = 'scoring_sheet.csv'

HEDGES = ["i don't have", "i do not have", "i'm not aware", "i am not aware",
          "i couldn't find", "i could not find", "i don't know", "i do not know",
          "no information", "not able to"]


def normalize(text):
    text = text.lower()
    text = ''.join(ch for ch in text if ch not in string.punctuation)
    text = re.sub(r'\b(a|an|the)\b', ' ', text)
    return text.split()


def f1_recall(pred, gold):
    p, g = normalize(pred), normalize(gold)
    same = sum((Counter(p) & Counter(g)).values())
    if same == 0:
        return 0.0, 0.0
    precision, recall = same / len(p), same / len(g)
    return 2 * precision * recall / (precision + recall), recall


rows = [json.loads(line) for line in open(IN_FILE, encoding='utf-8')]
with open(OUT_FILE, 'w', newline='', encoding='utf-8-sig') as f:
    w = csv.writer(f)
    w.writerow(['id', 'book', 'question', 'gold_answer', 'model_answer',
                'f1', 'recall', 'hedge_flag', 'label'])
    for r in rows:
        golds = r['gold_answer'] if isinstance(r['gold_answer'], list) else [r['gold_answer']]
        f1, rec = max((f1_recall(r['model_answer'], g) for g in golds), key=lambda x: x[0])
        hedge = any(h in r['model_answer'].lower() for h in HEDGES)
        w.writerow([r['id'], r['book'], r['question'], ' | '.join(golds),
                    r['model_answer'], round(f1, 2), round(rec, 2), hedge, ''])

print(len(rows), 'rows written to', OUT_FILE)