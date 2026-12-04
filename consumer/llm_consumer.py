from .context import SYSTEM_PROMPT, evidence_message


class LLMConsumer:
    """Send prepared evidence and the original question to Anthropic."""

    def __init__(self, model: str = "claude-sonnet-4-20250514"):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model

    def answer(self, query: str, optimized_context: str, metadata: dict) -> str:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=1024,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": [
                {"type": "text", "text": evidence_message(optimized_context)},
                {"type": "text", "text": query},
            ]}],
        )
        return "".join(block.text for block in response.content if block.type == "text")
