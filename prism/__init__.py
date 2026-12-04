"""Local document ingestion and evidence retrieval."""

from .local import add_file, prepare

__all__ = ["InformationOptimizationLayer", "add_file", "prepare"]


def __getattr__(name):
    if name == "InformationOptimizationLayer":
        from .optimizer import InformationOptimizationLayer

        globals()[name] = InformationOptimizationLayer
        return InformationOptimizationLayer
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
