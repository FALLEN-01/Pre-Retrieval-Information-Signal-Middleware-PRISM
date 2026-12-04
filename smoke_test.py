"""Run PRISM optimizer smoke tests without a model download or API key."""

import unittest

import numpy as np

from config import IOLConfig
from prism import InformationOptimizationLayer
from prism.compressor import MMRCompressor


class FakeModel:
    def __init__(self):
        self.batches = []

    def encode(self, sentences, **kwargs):
        self.batches.append(sentences)
        return np.array([
            [1.0, 0.0] if "retrieval" in sentence.lower() else [0.0, 1.0]
            for sentence in sentences
        ])


class OptimizerSmokeTest(unittest.TestCase):
    fact = "Retrieval finds relevant documents before optimization."
    boilerplate = "Subscribe to our newsletter for updates."

    def optimize(self, content, **options):
        model = FakeModel()
        optimizer = InformationOptimizationLayer(IOLConfig(**options), model)
        return optimizer.optimize([{"content": content}], "How does retrieval work?"), model

    def test_default_filters_and_reports_exact_duplicates(self):
        result, _ = self.optimize(f"{self.fact} {self.fact} {self.boilerplate}")
        self.assertEqual(result["optimized_context"], self.fact)
        self.assertEqual(result["metadata"]["duplicates_removed"], 1)
        self.assertEqual(result["metadata"]["noise_removed"], 1)

    def test_filters_can_be_configured(self):
        result, model = self.optimize(
            f"{self.fact} {self.fact} {self.boilerplate}",
            exact_dedup=False,
            remove_boilerplate=False,
        )
        self.assertEqual(model.batches[0], [self.fact, self.fact, self.boilerplate])
        self.assertIn(self.boilerplate, result["optimized_context"])

    def test_empty_context_reports_filtered_sentences(self):
        result, model = self.optimize(self.boilerplate)
        self.assertEqual(result["optimized_context"], "")
        self.assertEqual(result["metadata"]["sentences_in"], 1)
        self.assertEqual(result["metadata"]["noise_removed"], 1)
        self.assertEqual(model.batches, [])

    def test_zero_budget(self):
        result, _ = self.optimize(self.fact, target_token_budget=0)
        self.assertEqual(result["optimized_context"], "")
        self.assertEqual(result["metadata"]["output_tokens"], 0)

    def test_compression_skips_oversize_sentences_and_counts_newlines(self):
        selected = MMRCompressor().compress(
            ["A lengthy sentence.", "Small sentence.", "One more small."],
            np.array([[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]]),
            np.array([1.0, 0.0]),
            token_budget=3,
        )
        self.assertEqual(selected, ["Small sentence."])
        self.assertEqual(
            MMRCompressor().compress(
                ["ABC", "DEF", "GHI"], np.eye(3), np.array([1.0, 0.0, 0.0]), token_budget=1
            ),
            ["ABC", "DEF"],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
