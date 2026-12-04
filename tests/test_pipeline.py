import json
import sys

from prism_cli import main
from test_chat_api import Response


def test_cli_indexes_file_and_sends_prepared_context(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CHROMA_DB_DIR", str(tmp_path / "index"))
    question = "  What did PRISM retrieve?\n"
    evidence = "PRISM retrieved an audit report with the original figures."
    path = tmp_path / "audit.txt"
    path.write_text(evidence, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["prism_cli.py", "--offline", "ingest", "--text", str(path)])
    main()
    capsys.readouterr()

    def post(endpoint, **options):
        messages = options["json"]["messages"]
        assert json.loads(messages[1]["content"]) == {"evidence": evidence}
        assert messages[2]["content"] == question
        return Response({"choices": [{"message": {"content": "An audit report."}}]})

    monkeypatch.setattr("consumer.chat_api.requests.post", post)
    monkeypatch.setattr(sys, "argv", [
        "prism_cli.py", "--offline", "query", question,
        "--api-base-url", "http://127.0.0.1:11434/v1", "--api-model", "test",
    ])
    main()
    assert capsys.readouterr().out.strip() == "An audit report."
