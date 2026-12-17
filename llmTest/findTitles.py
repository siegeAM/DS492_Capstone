from datasets import load_dataset

ds = load_dataset('deepmind/narrativeqa', split='test')
titles = set(row['document']['summary']['title'] for row in ds if row['document']['kind'] == 'gutenberg')
for t in sorted(titles):
    print(t)