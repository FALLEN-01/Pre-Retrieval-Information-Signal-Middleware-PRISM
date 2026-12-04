from __future__ import annotations

from itertools import islice
from pathlib import Path
from typing import Iterable, List, Dict, Any, Optional, TYPE_CHECKING

import chromadb

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer


class VectorStore:
    """ChromaDB-backed vector store with sliding-window chunking.
    """

    def __init__(
        self,
        collection_name: str,
        embedding_model: SentenceTransformer,
        persist_directory: Optional[str] = None,
        chroma_mode: str = "local",
        chroma_tenant: Optional[str] = None,
        chroma_database: Optional[str] = None,
        chroma_api_key: Optional[str] = None,
        chroma_host: str = "localhost",
        chroma_port: int = 8000,
        chroma_ssl: bool = False,
    ):
        if chroma_mode == "cloud" or (chroma_tenant and chroma_database and chroma_api_key):
            self.client = chromadb.CloudClient(
                api_key=chroma_api_key,
                tenant=chroma_tenant,
                database=chroma_database,
                cloud_host=chroma_host,
                cloud_port=chroma_port,
                enable_ssl=chroma_ssl,
            )
        elif chroma_mode == "http":
            self.client = chromadb.HttpClient(
                host=chroma_host,
                port=chroma_port,
                ssl=chroma_ssl,
            )
        elif persist_directory:
            Path(persist_directory).mkdir(parents=True, exist_ok=True)
            self.client = chromadb.PersistentClient(path=persist_directory)
        else:
            self.client = chromadb.Client()
        self.collection = self.client.get_or_create_collection(collection_name)
        self.model = embedding_model

    # Ingestion helpers for indexing documents

    def add_documents(self, documents: Iterable[Dict[str, Any]], *, batch_size: int = 32) -> int:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        chunks = self._iter_chunks(documents)
        count = 0
        while batch := list(islice(chunks, batch_size)):
            texts, ids, metadata = zip(*batch)
            embedding_texts = [
                f"{meta['title']}\n{text}" if "title" in meta else text
                for text, meta in zip(texts, metadata)
            ]
            embeddings = self.model.encode(embedding_texts, convert_to_numpy=True, show_progress_bar=False)
            self.collection.add(
                documents=list(texts), embeddings=embeddings.tolist(), ids=list(ids), metadatas=list(metadata)
            )
            count += len(batch)
        if count:
            print(f"[VectorStore] Indexed {count} chunks.")
        return count

    def _iter_chunks(self, documents):
        for doc in documents:
            source = doc["source"]
            provenance = {
                "source": source,
                "source_type": doc["source_type"],
                "source_doc_id": doc.get("source_doc_id", source),
            }
            if doc.get("title"):
                provenance["title"] = doc["title"]
            for i, chunk in enumerate(self._chunk(doc["content"])):
                yield chunk, f"{source}__chunk_{i}", {**provenance, "chunk_index": i}

    # Retrieval helpers for querying the vector index

    def retrieve(self, query: str, top_k: int = 10) -> List[Dict[str, Any]]:
        count = self.collection.count()
        if count == 0 or top_k <= 0:
            return []

        query_emb = self.model.encode([query], convert_to_numpy=True)
        results = self.collection.query(
            query_embeddings=query_emb.tolist(),
            n_results=min(top_k, count),
        )

        docs = []
        for i, text in enumerate(results["documents"][0]):
            meta = results["metadatas"][0][i]
            docs.append({
                "source": meta["source"],
                "source_type": meta["source_type"],
                "content": text,
            })
        return docs

    # Helper utilities

    def _chunk(self, text: str, chunk_size: int = 300, overlap: int = 50):
        """Yield chunks in the same order as existing indexes."""
        words = text.split()
        for i in range(0, len(words), chunk_size - overlap):
            yield " ".join(words[i : i + chunk_size])
