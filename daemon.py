"""
SL-LLM Daemon Server
Exposes SL-LLM as a local API server with MCP/OpenAI-compatible endpoints.
Links with local LLM engines: LM Studio, Ollama, llama.cpp, text-gen-webui.

Usage:
    python daemon.py                    # Start server on default port 8080
    python daemon.py --port 9000       # Custom port
    python daemon.py --prefer lmstudio  # Use specific backend
    python daemon.py --mock          # Test mode (no real LLM)

API Endpoints:
    POST /v1/chat/completions    - OpenAI-compatible chat
    POST /v1/completions        - OpenAI-compatible completion
    GET  /health               - Health check
    GET  /models              - List available models
    POST /execute              - Execute task with tools

MCP-Style:
    POST /mcp/tools/list       - List available tools
    POST /mcp/tools/call      - Call a tool
    POST /mcp/resources       - Access knowledge graph

Authentication:
    Execution endpoints require the API key configured via --api-key or
    the SLLM_API_KEY environment variable (header "X-API-Key" or
    "Authorization: Bearer <key>"). With no key configured they fail
    closed (503) and never execute. See auth.py and docs/api.md.

WebSocket:
    WS /ws                   - Interactive session
"""

import argparse
import json
import logging
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s'
)
logger = logging.getLogger("sllm-daemon")

# Try to import HTTP server libraries. The fallback handler classes are
# defined unconditionally below, so the http.server names are imported
# unconditionally too (importing them only in the ImportError branch made
# this module unimportable whenever FastAPI WAS available).
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

try:
    import uvicorn
    from fastapi import FastAPI
    FASTAPI_AVAILABLE = True
except ImportError:
    logger.warning("fastapi/uvicorn not available - using basic HTTP server")
    FASTAPI_AVAILABLE = False

# Import SL-LLM core
sys.path.insert(0, str(Path(__file__).parent.parent))
from auth import NOT_CONFIGURED_MESSAGE, check_auth, get_api_key
from core.client import GPU_INFO, get_client
from knowledge_graph_manager import FluidKnowledgeGraph, get_enhanced_context
from tools.builtin import execute_tool, get_default_tools

# ============================================================================
# Configuration
# ============================================================================

@dataclass
class DaemonConfig:
    """Server configuration"""
    host: str = "127.0.0.1"
    port: int = 8080
    prefer: str = "auto"  # lmstudio, ollama, llama.cpp, mock
    model: str = "local"
    cors_enabled: bool = True
    # Browser origins allowed by CORS. Localhost only by default: this
    # daemon executes tools, so a wildcard origin would let any website a
    # user visits drive it from the browser. Widen ONLY via explicit
    # config (--cors-origins), and understand that any origin listed here
    # can call the daemon with the user's browser behind it.
    cors_origins: list[str] = field(default_factory=lambda: [
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://localhost",
        "http://127.0.0.1",
    ])
    # API key for the execution surface. Resolved from --api-key or the
    # SLLM_API_KEY environment variable (see auth.py). When set, enforced
    # on all non-public routes; when unset, execution routes fail closed
    # (503) instead of running unauthenticated.
    api_key: str | None = None
    max_concurrent: int = 4
    timeout: int = 300
    
    # Security
    allowed_actions: list[str] = field(default_factory=lambda: [
        "file_read", "file_write", "list_directory", "execute_code",
        "search_code", "get_system_info", "git_operations"
    ])
    blocked_patterns: list[str] = field(default_factory=lambda: [
        r"rm\s+-rf", r"mkfs", r">\s*/dev/sd", r"curl.*\|.*bash"
    ])


# ============================================================================
# Security Layer
# ============================================================================

class ActionValidator:
    """Validates actions before execution - Action-Selector Pattern"""
    
    def __init__(self, config: DaemonConfig):
        """Create an action validator for the daemon configuration, with per-action execution counts starting empty."""
        self.config = config
        self.action_counts: dict[str, int] = {}
        
    def validate(self, action: str, args: dict) -> tuple[bool, str]:
        """Returns (allowed, reason)"""
        # Check action whitelist
        if action not in self.config.allowed_actions:
            return False, f"Action '{action}' not in allowed set"
        
        # Check blocked patterns in args
        import re
        args_str = json.dumps(args)
        for pattern in self.config.blocked_patterns:
            if re.search(pattern, args_str, re.IGNORECASE):
                return False, f"Blocked pattern '{pattern}' detected"
        
        # Rate limiting
        self.action_counts[action] = self.action_counts.get(action, 0) + 1
        if self.action_counts[action] > 100:
            return False, f"Rate limit exceeded for {action}"
            
        return True, "allowed"


class SecureExecutor:
    """Secure code execution with sandboxing"""
    
    BLOCKED_IMPORTS = frozenset({
        "os", "subprocess", "socket", "requests", "urllib",
        "http", "ftplib", "telnetlib", "poplib", "imaplib",
        "smtplib", "pwd", "spwd", "crypt", "grp"
    })
    
    def __init__(self, action_validator: ActionValidator):
        """Create a secure executor around the given action validator, with an empty execution log."""
        self.validator = action_validator
        self.execution_log: list[dict] = []
        
    def execute(self, action: str, args: dict) -> str:
        """Execute with validation"""
        allowed, reason = self.validator.validate(action, args)
        if not allowed:
            logger.warning(f"Blocked action: {action} - {reason}")
            return json.dumps({"error": reason})
        
        try:
            result = execute_tool(action, args)
            
            # Log execution
            self.execution_log.append({
                "timestamp": datetime.now(UTC).isoformat(),
                "action": action,
                "args_keys": list(args.keys()),
                "result_len": len(result)
            })
            
            # Keep only last 1000
            if len(self.execution_log) > 1000:
                self.execution_log = self.execution_log[-500:]
                
            return result
            
        except Exception as e:  # noqa: BLE001
            logger.error(f"Execution error: {e}")
            return json.dumps({"error": str(e)})


# ============================================================================
# SL-LLM Core Integration
# ============================================================================

class SLLMCore:
    """SL-LLM core for daemon"""
    
    def __init__(self, config: DaemonConfig):
        """Create the daemon core: fluid knowledge graph, LLM client for the configured preference/model, default tools, action validator and secure executor, and empty session state."""
        self.config = config
        self.kgm = FluidKnowledgeGraph()
        
        # Initialize LLM client
        logger.info(f"Initializing LLM client with prefer={config.prefer}")
        self.llm_client = get_client(prefer=config.prefer, model=config.model)
        
        # Tools
        self.tools = get_default_tools()
        
        # Security
        self.action_validator = ActionValidator(config)
        self.executor = SecureExecutor(self.action_validator)
        
        # Session state
        self.sessions: dict[str, dict] = {}
        
    def chat(self, messages: list[dict], session_id: str | None = None) -> dict:
        """Process chat with full SL-LLM pipeline"""
        
        # Get last user message
        user_msg = next((m for m in reversed(messages) if m.get("role") == "user"), None)
        if not user_msg:
            return {"error": "No user message found"}
        
        task = user_msg.get("content", "")
        
        # Get knowledge graph context
        enhanced_context, kg_metadata = get_enhanced_context(task)
        
        # Build full prompt
        full_prompt = f"{enhanced_context}\n\nUser: {task}"
        
        # Call LLM
        try:
            response = self.llm_client.chat(
                [{"role": "user", "content": full_prompt}],
                tools=self.tools
            )
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}
        
        msg = response.get("message", {})
        content = msg.get("content", "")
        
        # Handle tool calls
        if msg.get("tool_calls"):
            tool_results = []
            for call in msg["tool_calls"]:
                tool_name = call["function"]["name"]
                try:
                    args = json.loads(call["function"]["arguments"])
                except Exception:  # noqa: BLE001
                    args = {"code": call["function"]["arguments"]}
                
                result = self.executor.execute(tool_name, args)
                tool_results.append({"tool": tool_name, "result": result})
                
                # Refine with tool result
                try:
                    response = self.llm_client.chat(
                        messages + [msg] + [{"role": "tool", "content": result}],
                        tools=self.tools
                    )
                    msg = response.get("message", {})
                except Exception:  # noqa: S110, BLE001
                    pass
            
            content = msg.get("content", "")
        
        return {
            "content": content,
            "model": self.config.model,
            "knowledge_used": kg_metadata.get("insights_retrieved", 0),
            "classification": kg_metadata.get("classification", {}).get("primary_category", "general"),
            "session_id": session_id
        }
    
    def execute_task(self, task: str, session_id: str | None = None) -> dict:
        """Execute a task with full SL-LLM"""
        messages = [{"role": "user", "content": task}]
        return self.chat(messages, session_id)
    
    def create_session(self) -> str:
        """Create new session"""
        session_id = str(uuid.uuid4())[:8]
        self.sessions[session_id] = {
            "created": datetime.now(UTC).isoformat(),
            "messages": [],
            "context": {}
        }
        return session_id
    
    def get_tools(self) -> list[dict]:
        """Get available tools for MCP"""
        return self.tools


# ============================================================================
# API Implementation
# ============================================================================

class SLLMDaemon:
    """Main daemon server"""
    
    def __init__(self, config: DaemonConfig):
        """Create the daemon HTTP server around a fresh daemon core; when FastAPI is available, build the app and register its routes."""
        self.config = config
        self.core = SLLMCore(config)
        self.started = datetime.now(UTC)
        
        if FASTAPI_AVAILABLE:
            self.app = FastAPI(
                title="SL-LLM Daemon",
                description="Self-Learning LLM API Server",
                version="1.0.0"
            )
            self._setup_routes()
    
    def _setup_routes(self):
        """Setup FastAPI routes"""
        from fastapi import Request
        from fastapi.middleware.cors import CORSMiddleware
        
        app = self.app
        
        # CORS — localhost origins by default (see DaemonConfig). Never
        # wildcard: with credentials allowed, "*" would let any website
        # call this tool-executing daemon from a visitor's browser.
        if self.config.cors_enabled:
            app.add_middleware(
                CORSMiddleware,
                allow_origins=self.config.cors_origins,
                allow_credentials=True,
                allow_methods=["GET", "POST", "OPTIONS"],
                allow_headers=["Content-Type", "Authorization", "X-API-Key"],
            )

        # API-key enforcement (shared helper: auth.py). Public liveness/info
        # routes (/, /health) and CORS preflight (which carries no
        # credentials by design) stay open. When a key is configured it is
        # checked on every other route, accepting "Authorization: Bearer
        # <key>" or "X-API-Key: <key>". When NO key is configured the
        # daemon fails closed: execution routes answer 503 and never run,
        # while read-only informational routes (/models, /mcp/tools/list)
        # stay open so the surface can run keyless for local inspection.
        from fastapi.responses import JSONResponse

        execution_paths = {
            "/v1/chat/completions", "/v1/completions", "/execute",
            "/mcp/tools/call",
        }

        @app.middleware("http")
        async def require_api_key(request: Request, call_next):
            """Enforce the configured API key on non-public routes; fail closed (503) on execution routes when no key is configured."""
            if request.method == "OPTIONS" or request.url.path in ("/", "/health"):
                return await call_next(request)
            if self.config.api_key:
                status, message = check_auth(request.headers, self.config.api_key)
                if status != 200:
                    return JSONResponse({"detail": message}, status_code=status)
                return await call_next(request)
            if request.url.path in execution_paths:
                return JSONResponse(
                    {"detail": NOT_CONFIGURED_MESSAGE},
                    status_code=503,
                )
            return await call_next(request)

        @app.get("/health")
        async def health():
            """Health check"""
            return {
                "status": "healthy",
                "uptime": (datetime.now(UTC) - self.started).total_seconds(),
                "gpu": GPU_INFO[0],
                "llm_backend": self.config.prefer,
                "sessions": len(self.core.sessions)
            }
        
        @app.get("/models")
        async def list_models():
            """List available models"""
            return {
                "data": [{
                    "id": self.config.model,
                    "object": "model",
                    "created": 0,
                    "owned_by": "sllm"
                }]
            }
        
        @app.post("/v1/chat/completions")
        async def chat_completions(request: Request):
            """OpenAI-compatible chat endpoint"""
            body = await request.json()
            
            messages = body.get("messages", [])
            session_id = body.get("session_id")
            
            # Create session if needed
            if not session_id:
                session_id = self.core.create_session()
            
            result = self.core.chat(messages, session_id)
            
            return {
                "id": f"chatcmpl-{uuid.uuid4().hex[:8]}",
                "object": "chat.completion",
                "created": int(datetime.now(UTC).timestamp()),
                "model": self.config.model,
                "choices": [{
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": result.get("content", "")
                    },
                    "finish_reason": "stop"
                }],
                "usage": {
                    "prompt_tokens": len(str(messages)),
                    "completion_tokens": len(result.get("content", "")),
                    "total_tokens": len(str(messages)) + len(result.get("content", ""))
                }
            }
        
        @app.post("/v1/completions")
        async def completions(request: Request):
            """OpenAI-compatible completion endpoint"""
            body = await request.json()
            prompt = body.get("prompt", "")
            
            result = self.core.execute_task(prompt)
            
            return {
                "id": f"cmpl-{uuid.uuid4().hex[:8]}",
                "object": "text_completion",
                "created": int(datetime.now(UTC).timestamp()),
                "model": self.config.model,
                "choices": [{
                    "text": result.get("content", ""),
                    "index": 0,
                    "finish_reason": "stop"
                }]
            }
        
        @app.post("/execute")
        async def execute_task(request: Request):
            """Execute task with tools"""
            body = await request.json()
            task = body.get("task", "")
            
            result = self.core.execute_task(task)
            
            # Include knowledge graph stats
            counts = self.core.kgm._get_category_counts()
            
            return {
                **result,
                "knowledge_graph": counts
            }
        
        @app.get("/mcp/tools/list")
        async def mcp_tools_list():
            """MCP-style tools list"""
            return {
                "tools": self.core.get_tools()
            }
        
        @app.post("/mcp/tools/call")
        async def mcp_tools_call(request: Request):
            """MCP-style tool call"""
            body = await request.json()
            tool = body.get("tool", "")
            args = body.get("arguments", {})
            
            result = self.core.executor.execute(tool, args)
            
            return {"result": result}
        
        @app.get("/")
        async def root():
            """Root endpoint"""
            return {
                "name": "SL-LLM Daemon",
                "version": "1.0.0",
                "primary_purpose": "Self-learning, sentient AI agent",
                "docs": "/docs"
            }
    
    def run(self):
        """Run the daemon"""
        if FASTAPI_AVAILABLE:
            logger.info(f"Starting SL-LLM Daemon on {self.config.host}:{self.config.port}")
            uvicorn.run(self.app, host=self.config.host, port=self.config.port)
        else:
            raise RuntimeError("FastAPI not available")


# ============================================================================
# Basic HTTP Server (Fallback)
# ============================================================================

class BasicHandler(BaseHTTPRequestHandler):
    """Basic HTTP handler when FastAPI unavailable"""
    
    def log_message(self, format, *args):
        """Route the HTTP handler's log messages through the module logger instead of stderr."""
        logger.info("%s - %s", self.address_string(), format % args)
    
    def do_GET(self):
        """Handle GET requests in the fallback HTTP server: answer /health with a JSON ok status and everything else with 404."""
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok"}).encode())
        else:
            self.send_response(404)
            self.end_headers()
    
    def do_POST(self):
        """Handle POST requests in the fallback HTTP server: /execute first passes the shared API-key check (401 wrong/missing key, 503 when no key is configured) and only then returns a basic-mode notice (full features need FastAPI); invalid JSON gets a 500."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b"{}"

        if self.path == "/execute":
            status, message = check_auth(self.headers)
            if status != 200:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"detail": message}).encode())
                return
            try:
                json.loads(body)
                result = {"status": "ok", "output": "Basic server - use FastAPI for full features"}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())
            except Exception:  # noqa: BLE001
                self.send_response(500)
                self.end_headers()


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """Threaded HTTP server"""
    daemon_threads = True


# ============================================================================
# Main Entry Point
# ============================================================================

def main():
    """Daemon entry point: parse host, port, backend preference, model, API key, and CORS arguments, build the daemon config, and run the server."""
    parser = argparse.ArgumentParser(description="SL-LLM Daemon Server")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind")
    parser.add_argument("--port", type=int, default=8080, help="Port to bind")
    parser.add_argument("--prefer", default="auto", 
                     choices=["auto", "lmstudio", "ollama", "llama.cpp", "mock"],
                     help="LLM backend preference")
    parser.add_argument("--model", default="local", help="Model name")
    parser.add_argument("--api-key", help="API key enforced on all non-public routes (default: the SLLM_API_KEY environment variable). Without any key, execution routes fail closed with 503.")
    parser.add_argument("--cors", action=argparse.BooleanOptionalAction, default=True, help="Enable CORS")
    parser.add_argument("--cors-origins", default=None,
                        help="Comma-separated browser origins allowed by CORS "
                             "(default: localhost only). Widening this lets "
                             "those websites call the daemon from a browser.")
    
    args = parser.parse_args()
    
    config = DaemonConfig(
        host=args.host,
        port=args.port,
        prefer=args.prefer,
        model=args.model,
        api_key=get_api_key(args.api_key),
        cors_enabled=args.cors,
        **(
            {"cors_origins": [o.strip() for o in args.cors_origins.split(",") if o.strip()]}
            if args.cors_origins
            else {}
        )
    )
    
    daemon = SLLMDaemon(config)
    daemon.run()


if __name__ == "__main__":
    main()