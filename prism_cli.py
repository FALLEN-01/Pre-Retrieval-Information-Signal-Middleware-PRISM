"""Command-line entry point for the PRISM index."""

import argparse
import os
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Index documents and query them with PRISM.")
    parser.add_argument(
        "--offline", action="store_true", help="Use lexical embeddings and a dedicated local collection"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="Add documents to the configured index")
    ingest.add_argument("--text", type=Path, action="append", default=[], help="UTF-8 text file (repeatable)")
    ingest.add_argument("--pdf", type=Path, action="append", default=[], help="PDF file (repeatable)")
    ingest.add_argument("--url", action="append", default=[], help="Web page URL (repeatable)")
    ingest.add_argument("--crawl", help="Crawl links on the same origin starting at this URL")
    ingest.add_argument("--max-pages", type=int, default=10, help="Maximum pages per crawl")
    ingest.add_argument("--max-depth", type=int, default=1, help="Maximum link depth per crawl")

    query = commands.add_parser("query", help="Retrieve and optimize context for a question")
    query.add_argument("question", help="Question to ask the index")
    query.add_argument("--api-base-url", help="Chat Completions API base URL ending in /v1")
    query.add_argument("--api-model", help="Model on that endpoint (key from PRISM_API_KEY)")

    args = parser.parse_args()
    if args.command == "ingest":
        if not (args.text or args.pdf or args.url or args.crawl):
            ingest.error("supply at least one --text, --pdf, --url, or --crawl")
        if args.max_pages < 1 or args.max_depth < 0:
            ingest.error("--max-pages must be positive and --max-depth cannot be negative")
        for path in [*args.text, *args.pdf]:
            if not path.is_file():
                ingest.error(f"file not found: {path}")
    elif not args.question.strip():
        query.error("the question must contain text")

    consumer = None
    if args.command == "query":
        if bool(args.api_base_url) != bool(args.api_model):
            query.error("--api-base-url and --api-model must be supplied together")
        if args.api_model:
            from consumer.chat_api import ChatAPIConsumer

            try:
                consumer = ChatAPIConsumer(args.api_base_url, args.api_model, os.getenv("PRISM_API_KEY"))
            except ValueError as exc:
                query.error(str(exc))

    from pipeline import IOLPipeline

    if args.offline:
        from config import PipelineConfig
        from prism.lexical_embeddings import LexicalEmbeddings

        config = PipelineConfig(chroma_collection="prism-lexical")
        config.chroma_mode = "local"
        config.chroma_tenant = config.chroma_database = config.chroma_api_key = None
        pipeline = IOLPipeline(
            config, embedding_model=LexicalEmbeddings(), use_consumer=False, consumer=consumer
        )
    else:
        pipeline = IOLPipeline(consumer=consumer)
    if args.command == "query":
        from consumer.chat_api import ChatAPIError

        try:
            print(pipeline.query(args.question, verbose=False))
        except ChatAPIError as exc:
            query.exit(1, f"{exc}\n")
        return

    if args.text:
        pipeline.ingest_text_files(args.text)
    if args.pdf:
        pipeline.ingest_pdfs([str(path) for path in args.pdf])
    if args.url:
        pipeline.ingest_web(args.url)
    if args.crawl:
        pipeline.ingest_crawl(args.crawl, max_pages=args.max_pages, max_depth=args.max_depth)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
