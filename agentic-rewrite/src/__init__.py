"""Package root. The classifier is imported lazily so torch-free code paths
(the agent pipeline, style transfer, eval scripts, tests) do not need torch."""

__all__ = ["GuardrailClassifier", "classify"]


def __getattr__(name: str):
    if name in __all__:
        from src import classifier

        return getattr(classifier, name)
    raise AttributeError(f"module 'src' has no attribute {name!r}")
