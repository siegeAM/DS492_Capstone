# Experiments

## labse-mbert-ams (smoke)

- Setup: shared mBERT dual encoder, CLS + L2 norm, bidirectional additive-margin softmax (scale 10, margin 0.3), talks en-de / en-es.
- `SMOKE_TEST=1` on CPU, batch 4, 1 step. Loss 2.54 (finite).
- VERDICT: MARGINAL | score=0.6562 | baseline=0.6562 | delta=+0.0000
- One step at the batch-scaled learning rate does not move retrieval. A real run needs a GPU and the full per-language cap.
