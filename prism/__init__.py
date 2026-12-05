"""Local document ingestion and evidence retrieval."""

from .local import add_file, get_table, prepare, prepare_context, prepare_table

__all__ = ["InformationOptimizationLayer", "add_file", "get_table", "prepare", "prepare_context", "prepare_table"]


def __getattr__(name):
    if name == "InformationOptimizationLayer":
        from .optimizer import InformationOptimizationLayer

        globals()[name] = InformationOptimizationLayer
        return InformationOptimizationLayer
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
