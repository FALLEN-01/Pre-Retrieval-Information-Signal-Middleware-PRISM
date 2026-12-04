"""Fixed-size lexical embeddings for offline indexing and retrieval."""

import numpy as np
from sklearn.feature_extraction.text import HashingVectorizer


class LexicalEmbeddings:
    def __init__(self):
        self.vectorizer = HashingVectorizer(
            n_features=4096, ngram_range=(1, 2), alternate_sign=False, dtype=np.float32
        )

    def encode(self, texts, *, convert_to_numpy=True, show_progress_bar=False):
        return self.vectorizer.transform(texts).toarray()
