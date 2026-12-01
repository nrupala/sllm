import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from core.client import LocalRunner
from core.client import _OllamaClientWrapper as BaseOllamaClient
from prompts.prompt_engine import PromptManager

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@dataclass
class ConversationMessage:
    role: str
    content: str
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    metadata: dict = field(default_factory=dict)


@dataclass
class Session:
    session_id: str
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    last_activity: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    message_count: int = 0
    context_window: list[ConversationMessage] = field(default_factory=list)
    max_context: int = 20


class ContextManager:
    MAX_CONTEXT = 20

    def __init__(self, max_context: int | None = None):
        """Create a context manager holding sessions in memory, capping each session's context window at max_context messages (or the class default)."""
        self.max_context = max_context or self.MAX_CONTEXT
        self.sessions: dict[str, Session] = {}

    def get_or_create_session(self, session_id: str) -> Session:
        """Return the session with the given id, creating it first if it does not exist."""
        if session_id not in self.sessions:
            self.sessions[session_id] = Session(session_id=session_id)
        return self.sessions[session_id]

    def add_message(self, session_id: str, role: str, content: str, metadata: dict | None = None):
        """Append a message to a session (created on demand), update its counters and last-activity time, and trim the context window to the most recent max_context messages."""
        session = self.get_or_create_session(session_id)
        msg = ConversationMessage(role=role, content=content, metadata=metadata or {})
        session.context_window.append(msg)
        session.message_count += 1
        session.last_activity = datetime.now(UTC).isoformat()

        if len(session.context_window) > self.max_context:
            session.context_window = session.context_window[-self.max_context:]

    def get_conversation_history(self, session_id: str, max_turns: int | None = None) -> str:
        """Return a session's conversation as 'ROLE: content' lines (content cut at 500 chars), optionally limited to the last max_turns messages; empty string for unknown sessions."""
        session = self.sessions.get(session_id)
        if not session:
            return ""

        window = session.context_window[-max_turns:] if max_turns else session.context_window
        lines = []
        for msg in window:
            role = msg.role.upper() if msg.role != "tool" else "TOOL"
            lines.append(f"{role}: {msg.content[:500]}")
        return "\n".join(lines)

    def get_recent_messages(self, session_id: str, n: int = 5) -> list[ConversationMessage]:
        """Return a session's most recent n messages, or an empty list for unknown sessions."""
        session = self.sessions.get(session_id)
        if not session:
            return []
        return session.context_window[-n:]

    def clear_session(self, session_id: str):
        """Delete the session with the given id if it exists."""
        if session_id in self.sessions:
            del self.sessions[session_id]

    def list_sessions(self) -> list[str]:
        """Return the ids of all sessions held by the context manager."""
        return list(self.sessions.keys())


class SafetyEnforcer:
    BLOCKED_PATTERNS: ClassVar[list] = [        r"(hack|bypass|exploit)\s+(security|authentication|permission)",
        r"(malware|virus|ransomware|trojan)",
        r"(generate\s+(harmful|illegal|weapon))",
    ]

    def __init__(self):
        """Create the safety enforcer with its blocked-content patterns compiled case-insensitively."""
        import re
        self.blocked_patterns = [re.compile(p, re.IGNORECASE) for p in self.BLOCKED_PATTERNS]

    def check_input(self, user_input: str) -> tuple[bool, str]:
        """Check user input against the blocked patterns, returning (False, reason) on a match and (True, '') when the input passes."""
        for pattern in self.blocked_patterns:
            if pattern.search(user_input):
                return False, "Input blocked: potentially harmful content detected"
        return True, ""

    def sanitize_output(self, output: str) -> str:
        """Remove dangerous substrings (script tags, javascript: URLs, inline event handlers) from model output."""
        dangerous = ["<script>", "javascript:", "onerror=", "onclick="]
        sanitized = output
        for d in dangerous:
            sanitized = sanitized.replace(d, "")
        return sanitized


class TruncationHandler:
    MAX_OUTPUT_LENGTH = 8000

    def __init__(self, max_length: int | None = None):
        """Create a truncation handler capping output at max_length (or the class default)."""
        self.max_length = max_length or self.MAX_OUTPUT_LENGTH

    def check_and_truncate(self, output: str) -> tuple[str, bool]:
        """Return the output unchanged with a False flag when within the length cap; otherwise return it cut to the cap with a True truncated flag."""
        if len(output) <= self.max_length:
            return output, False

        truncated = output[:self.max_length]
        return truncated, True

    def get_continuation_prompt(self) -> str:
        """Return the note appended to truncated output inviting a follow-up to continue."""
        return "\n\n[Response truncated. Ask a follow-up to continue the thought.]"


class ZeroCheckValidator:
    @staticmethod
    def validate_division(numerator: Any, denominator: Any) -> bool:
        """Validate a division: return True when the denominator is non-zero, False on any comparison error."""
        try:
            return denominator != 0
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def validate_array_access(arr: list, index: int) -> bool:
        """Validate an array access: return True when index is within the list bounds."""
        return 0 <= index < len(arr)

    @staticmethod
    def validate_file_path(path: str) -> bool:
        """Validate a file path: accept relative paths, and absolute paths only when they sit under the current working directory."""
        try:
            p = Path(path)
            return not p.is_absolute() or str(path).startswith(str(Path.cwd()))
        except Exception:  # noqa: BLE001
            return False


class SLLLMAgent:
    DEFAULT_SESSION = "default"

    def __init__(
        self,
        model: str = "qwen2.5-coder:14b",
        engine: str = "lmstudio",
        system_prompt: str | None = None
    ):
        """Create the SL-LLM agent with its prompt, context, safety, truncation, and zero-check components, an engine client (LM Studio by default), and a connection check; an optional system prompt overrides the default."""
        self.model = model
        self.engine = engine
        self.prompt_manager = PromptManager()
        self.context_manager = ContextManager()
        self.safety_enforcer = SafetyEnforcer()
        self.truncation_handler = TruncationHandler()
        self.zero_check = ZeroCheckValidator()

        if system_prompt:
            self.prompt_manager.system_prompt = system_prompt

        self.client = self._init_client()
        self._verify_connection()

    def _init_client(self):
        """Build the engine client: a local runner for LM Studio (and as fallback), or the Ollama client configured with the agent's model."""
        if self.engine == "lmstudio":
            return LocalRunner(base_url="http://localhost:1234/v1")
        elif self.engine == "ollama":
            client = BaseOllamaClient()
            if self.model:
                client.model = self.model
            return client
        else:
            return LocalRunner(base_url="http://localhost:1234/v1")

    def _verify_connection(self):
        """Verify the engine connection by listing available models when the client supports it, logging the outcome without raising."""
        try:
            if hasattr(self.client, 'models'):
                models = self.client.models()
                logger.info(f"Connected with {len(models)} models available")
            else:
                logger.info(f"Using {self.engine} engine")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Connection check: {e}")

    def generate(
        self,
        user_input: str,
        session_id: str | None = None,
        task_type: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        **kwargs
    ) -> dict[str, Any]:
        """Generate a response for user input: block unsafe input, build the prompt from conversation history (or a task template), call the engine, truncate overlong output, record the exchange in the session, and return a result dict."""
        session_id = session_id or self.DEFAULT_SESSION

        safe, reason = self.safety_enforcer.check_input(user_input)
        if not safe:
            return {
                "success": False,
                "error": reason,
                "session_id": session_id
            }

        conversation_history = self.context_manager.get_conversation_history(session_id)
        
        if task_type:
            prompt = self.prompt_manager.render_task(task_type, user_message=user_input)
        else:
            prompt = self.prompt_manager.get_full_prompt(user_input, conversation_history)

        self.context_manager.add_message(session_id, "user", user_input)

        try:
            if hasattr(self.client, 'chat'):
                messages = [{"role": "user", "content": prompt}]
                response = self.client.chat(messages)
                output = response.get("message", {}).get("content", "")
            else:
                output = self.client.generate(prompt, temperature=temperature, max_tokens=max_tokens)

            output, was_truncated = self.truncation_handler.check_and_truncate(output)

            if was_truncated:
                output += self.truncation_handler.get_continuation_prompt()

            self.context_manager.add_message(session_id, "assistant", output)

            return {
                "success": True,
                "output": output,
                "session_id": session_id,
                "truncated": was_truncated,
                "model": self.model,
                "engine": self.engine
            }

        except Exception as e:  # noqa: BLE001
            logger.error(f"Generation error: {e}")
            return {
                "success": False,
                "error": str(e),
                "session_id": session_id
            }

    def chat(self, messages: list[dict], session_id: str | None = None, **kwargs) -> dict:
        """Chat entry point: take the last message's content and run it through generate for the session."""
        session_id = session_id or self.DEFAULT_SESSION
        last_msg = messages[-1].get("content", "") if messages else ""

        return self.generate(last_msg, session_id=session_id, **kwargs)

    def get_session_info(self, session_id: str | None = None) -> dict:
        """Return session information (existence, message count, creation and last-activity times) for the given or default session."""
        session_id = session_id or self.DEFAULT_SESSION
        session = self.context_manager.sessions.get(session_id)
        if not session:
            return {"session_id": session_id, "exists": False}
        return {
            "session_id": session.session_id,
            "exists": True,
            "message_count": session.message_count,
            "created_at": session.created_at,
            "last_activity": session.last_activity
        }

    def clear_session(self, session_id: str | None = None):
        """Clear the given or default session from the context manager."""
        session_id = session_id or self.DEFAULT_SESSION
        self.context_manager.clear_session(session_id)

    def list_sessions(self) -> list[str]:
        """Return the ids of all sessions known to the context manager."""
        return self.context_manager.list_sessions()


def create_agent(
    model: str = "qwen2.5-coder:14b",
    engine: str = "lmstudio",
    system_prompt: str | None = None
) -> SLLLMAgent:
    """Factory: create an SLLLMAgent with the given model, engine, and optional system prompt."""
    return SLLLMAgent(model=model, engine=engine, system_prompt=system_prompt)


if __name__ == "__main__":
    agent = create_agent()
    print("SL-LLM Agent initialized")
    print(f"Available templates: {agent.prompt_manager.template_engine.list_templates()}")
    
    result = agent.generate("Hello, what can you do?", task_type="conversation")
    print(f"\nResponse: {str(result.get('output') or result.get('error') or '')[:200]}")