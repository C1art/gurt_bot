import logging
from pathlib import Path
from typing import Protocol

import anthropic

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
INSTRUCTIONS = (Path(__file__).parent / "instructions.txt").read_text(encoding="utf-8").strip()
# Far more than a reply needs, because thinking counts towards this too.
MAX_TOKENS = 4096
TIMEOUT_SECONDS = 20


class Ai(Protocol):
    async def ask(self, prompt: str) -> str | None:
        """Return the reply, or None if there is none because of a problem."""
        ...


class Haiku:
    def __init__(self, client: anthropic.AsyncAnthropic) -> None:
        self._client = client

    async def close(self) -> None:
        await self._client.close()

    async def ask(self, prompt: str) -> str | None:
        try:
            response = await self._client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=INSTRUCTIONS,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": "low"},
            )
        except anthropic.APIStatusError as error:
            logger.error("Anthropic returned an error (%s): %s", error.status_code, error.message)
            return None
        except anthropic.APIConnectionError as error:
            logger.error("Could not reach Anthropic: %r", error)
            return None
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        # Sometimes it copies how the chat shows who said what.
        text = text.removeprefix("Gurt:").strip()
        if response.stop_reason != "end_turn" or not text:
            logger.error("Haiku gave no usable reply: %s", response.stop_reason)
            return None
        return text


def create_haiku(api_key: str) -> Haiku:
    return Haiku(anthropic.AsyncAnthropic(api_key=api_key, timeout=TIMEOUT_SECONDS, max_retries=1))
