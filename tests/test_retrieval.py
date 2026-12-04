from types import SimpleNamespace

from prism.lexical_embeddings import LexicalEmbeddings
from retrieval import VectorStore


def test_vector_index_stages_only_one_embedding_batch_at_a_time():
    store = object.__new__(VectorStore)
    store.model = LexicalEmbeddings()
    batches = []
    store.collection = SimpleNamespace(add=lambda **batch: batches.append(batch))

    def documents():
        for i in range(3):
            if i == 2:
                assert len(batches) == 1
            yield {"content": "Audit data.", "source": str(i), "source_type": "text"}

    assert store.add_documents(documents(), batch_size=2) == 3
    assert [len(batch["ids"]) for batch in batches] == [2, 1]


def test_exact_reference_in_title_improves_retrieval_without_changing_evidence(tmp_path):
    store = VectorStore("test-retrieval", LexicalEmbeddings(), persist_directory=str(tmp_path / "index"))
    evidence = "The launch temperature was eight degrees Celsius."
    store.add_documents([
        {"source": "target", "source_type": "web", "title": "Mission ZX941: launch", "content": evidence},
        {"source": "unrelated", "source_type": "web", "title": "Mission ZX301", "content": "Fuel systems checked."},
    ])
    assert store.retrieve("ZX941", top_k=1) == [
        {"source": "target", "source_type": "web", "content": evidence}
    ]
