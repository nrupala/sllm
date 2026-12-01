# API Reference

## Python Usage

### Initialize Agent
```python
from run import SelfLearningLLM

sllm = SelfLearningLLM()
```

### Execute Task
```python
result = sllm.execute_task("Write a fibonacci function")

print(result['output'])     # The response
print(result['success'])   # True/False
print(result['elapsed'])   # Time in seconds
print(result['knowledge_used'])  # Insights retrieved from KG
print(result['classification'])  # Task classification
```

### Return Format
```python
{
    "success": True,
    "output": "Python code...",
    "elapsed": 1.23,
    "knowledge_used": 2,        # Number of KG insights used
    "classification": "general", # Task category
    "actions": [...]            # Tool calls made
}
```

### Self-Learning Cycle
```python
result = sllm.run_self_learning_cycle("Write a sorting function")
# Full cycle: generate -> execute -> reflect -> fix -> verify -> learn
```

## Knowledge Graph API

### Classification
```python
from knowledge_graph_manager import KnowledgeClassifier

result = KnowledgeClassifier.classify("Fix the divide by zero bug")
# Returns: {
#   "primary_category": "bug_fix",
#   "all_categories": {"bug_fix": 3},
#   "contexts": ["programming_language"],
#   "confidence": 0.43
# }
```

### Enhanced Context Retrieval
```python
from knowledge_graph_manager import get_enhanced_context

context, metadata = get_enhanced_context("fix division error in python")
# Returns enriched context with:
# - Emotional understanding header
# - Relevant prior knowledge with relevance scores
# - Task classification and context
```

### Fluid Knowledge Graph
```python
from knowledge_graph_manager import FluidKnowledgeGraph

fkg = FluidKnowledgeGraph()
result = fkg.process("optimize sorting algorithm")
# Full pipeline: classify -> empathize -> contextualize -> retrieve -> format
```

## Sentient Intelligence API

### Sentient Thinking
```python
from core.sentient_thinking import get_sentient_thinking, ThoughtType

sentient = get_sentient_thinking()
sentient.think("User wants to fix a bug", ThoughtType.PERCEPTION)
status = sentient.get_status()
# Returns: emotional_state, confidence, total_thoughts, guidance
```

### Personality System
```python
from core.personality import get_personality

personality = get_personality()
status = personality.get_status()
# Returns: identity, traits, values, emotional_memory, behavioral_adaptation
```

### Agency with Reasoning
```python
from core.agency import get_agency, DecisionType

agency = get_agency()
decision = agency.make_decision(
    context="Fix production bug",
    options=[
        {"name": "quick_fix", "score": 0.6, "pros": ["fast"], "cons": ["risky"]},
        {"name": "proper_fix", "score": 0.8, "pros": ["thorough"], "cons": ["slower"]},
    ],
    decision_type=DecisionType.DELIBERATE
)
print(decision.chosen_option)  # Best option with full reasoning chain
```

## PDCA + Reward System

### Dual-Loop PDCA
```python
from core.dual_loop_pdca import get_dual_loop_system

system = get_dual_loop_system()
result = system.run_task(
    task="Write a prime number function",
    retrieve_fn=lambda t: kg.retrieve(t),
    generate_fn=lambda t, k, p: llm.generate(t, k, p),
    execute_fn=lambda o: execute(o),
    validate_fn=lambda o, e, k: validate(o, e, k),
    store_fn=lambda o, r, b, i: kg.store(o, r, b, i),
)
# Returns: rag_phase, gan_phase, best_output, combined_reward, saturation status
```

### PDCA Engine
```python
from core.pdca_reward import get_pdca_system

pdca = get_pdca_system()
result = pdca.run_cycle(task, execute_fn)
# Full PDCA: Plan -> Do -> Check -> Act with reward maximization
```

### Reward Memory
```python
from core.pdca_reward import RewardMemory

memory = RewardMemory()
memory.record(task, reward=0.85, breakdown={"correctness": 0.9, "efficiency": 0.8})
print(memory.get_trend())      # "improving", "stable", or "declining"
print(memory.get_weakest_dimension())  # Dimension needing improvement
```

## Hallucination Prevention

### Factual Grounding
```python
from core.dual_loop_pdca import FactualGroundingEngine

guard = FactualGroundingEngine()
result = guard.ground_output(output, knowledge, task)
# Returns: grounded (bool), confidence, grounded_claims, ungrounded_claims, hallucination_risk
```

### Adversarial Validation
```python
from core.dual_loop_pdca import HallucinationGuard

validation = HallucinationGuard.adversarial_validate(output, task)
# Returns: valid (bool), strength, flaws found
```

## CLI Commands

```bash
python run.py              # Interactive mode
python run.py --test       # Test mode
python run.py --verbose    # Verbose output
python gui.py              # Web GUI
```

## Configuration

| Environment | Default | Description |
|-------------|---------|-------------|
| SLLLM_MODEL | qwen2.5-coder | Model name |
| SLLLM_BACKEND | auto | lmstudio/ollama/mock |
| SLLM_API_KEY | (unset) | API key for the HTTP execution endpoints (see Authentication) |

## HTTP Surface

### Authentication

All execution endpoints share one API-key check (`auth.py`). The operator
configures the key with the `SLLM_API_KEY` environment variable (the daemon
also accepts `--api-key`, which overrides the environment). Clients send it
as an `X-API-Key: <key>` header or an `Authorization: Bearer <key>` header;
the comparison is constant-time. The repo's GUI pages ask for the key in the
browser when an action needs it and send the header automatically.

- Key configured, missing/wrong key presented: **401**, nothing executes.
- No key configured: execution endpoints answer **503** ("authentication
  not configured") and never execute — the check fails closed, it cannot
  silently be off. Read-only informational endpoints may still run keyless,
  so a server can be inspected locally without enabling execution.
- Do not expose any of these servers beyond localhost without a key set:
  with a key set they still only authenticate the caller; they add no TLS.

### Daemon (`daemon.py`, FastAPI app; default port 8080)

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/` | GET | Open | Service index |
| `/health` | GET | Open | Health check |
| `/models` | GET | API key required when one is configured | List available models |
| `/v1/chat/completions` | POST | API key required (503 when none configured) | OpenAI-style chat completions |
| `/v1/completions` | POST | API key required (503 when none configured) | OpenAI-style completions |
| `/execute` | POST | API key required (503 when none configured) | Execute a task |
| `/mcp/tools/list` | GET | API key required when one is configured | List MCP tools exposed by the daemon |
| `/mcp/tools/call` | POST | API key required (503 when none configured) | Call an MCP tool |

If FastAPI is unavailable, a fallback HTTP server serves only `/health` (GET) and `/execute` (POST, basic-mode stub response); its `/execute` passes the same API-key check first.

### Production GUI (`gui_prod.py`, Flask)

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/` | GET | Open | GUI home page |
| `/api/models` | GET | Open | List models |
| `/api/system` | GET | API key required (503 when none configured) | System information (platform, CPU cores, RAM, provider, model) |
| `/api/set_engine` | GET | API key required (503 when none configured) | Switch the active engine |
| `/api/chat` | POST | API key required (503 when none configured) | Chat with the LLM |
| `/api/code` | POST | API key required (503 when none configured) | Generate code |

`/api/system` requires the key because it exposes system details, not just liveness.

### Flask GUI (`gui_flask.py`)

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/` | GET | Open | GUI home page |
| `/status` | GET | Open | Runner provider and model status |
| `/execute` | GET | API key required (503 when none configured) | Run the task given in the `task` query argument |

### Simple GUI (`gui.py`)

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/` | GET | Open | GUI home page |
| `/execute` | GET | API key required (503 when none configured) | Echo the submitted task with CLI guidance |
| `/files` | GET | API key required (503 when none configured) | List the files of a folder under the project directory |

`/files` requires the key because it discloses project directory listings.

## MCP Gateway Tools (`mcp_gateway.py`)

The MCP gateway registers these tools: `slll_generate`, `slll_chat`, `slll_code`, `design_agent_architecture`, `design_tool_schema`, `analyze_pr`, `check_code_quality`, `create_feature`, `security_review`, `deep_research`, `plan_launch`, `babysit_pr`, `create_skill`. The MCP server (`mcp_server.py`, stdio or HTTP) exposes the built-in tool set (file, code, search, git, system-info, web-search, and knowledge-graph tools) under their built-in names.
