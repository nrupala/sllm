# Copyright (c) 2026 Nrupal Akolkar
# SPDX-License-Identifier: MIT
# See LICENSE for the full license text.
import json
import re
from pathlib import Path

from core.agent import VersionControl


class SelfModifier:
    def __init__(self, project_path: str = "D:/sl/projects/sllm", client=None):
        """Create a self-modification engine for the project at project_path, with its version-control helper, optional LLM client, and an empty modification log."""
        self.project_path = Path(project_path)
        self.vc = VersionControl(project_path)
        self.client = client
        self.modification_log: list = []

    def can_modify(self, path: str) -> bool:
        """Return True if the path lies under one of the project's modifiable directories (tools, core, eval, memory, sandbox)."""
        path_obj = Path(path)
        safe_paths = ["tools", "core", "eval", "memory", "sandbox"]
        for safe in safe_paths:
            if str(path_obj).replace("\\", "/").startswith(str(self.project_path / safe)):
                return True
        return False

    def create_checkpoint(self, label: str | None = None) -> str:
        """Create a version-control checkpoint snapshot and return its label."""
        return self.vc.create_snapshot(label)

    def restore_checkpoint(self, label: str) -> bool:
        """Restore the checkpoint with the given label, returning whether it succeeded."""
        return self.vc.restore_snapshot(label)

    def list_checkpoints(self) -> list:
        """Return the labels of all available checkpoints."""
        return self.vc.list_snapshots()

    def parse_modification_request(self, request: str) -> dict:
        """Parse a natural-language modification request into target file and change text using a keyword pattern; if nothing matches, the whole request is treated as the change."""
        pattern = r"(?:modify|update|change|edit)\s+(?:file\s+)?(.+?)\s+(?:to|with|as)?\s*(.+)"
        match = re.search(pattern, request.lower())
        if match:
            return {"file": match.group(1).strip(), "change": match.group(2).strip()}
        return {"file": None, "change": request}

    def apply_modification(self, file_path: str, modification: str, dry_run: bool = False) -> dict:
        """Apply a modification to a file: reject paths outside the modifiable set or missing files, support a dry run, otherwise checkpoint first, write the generated new content, and log the change."""
        if not self.can_modify(file_path):
            return {"success": False, "error": "Path not allowed for modification"}
        
        path = Path(file_path)
        if not path.exists():
            return {"success": False, "error": "File not found"}
        
        if dry_run:
            return {"success": True, "dry_run": True, "proposed_change": modification}
        
        try:
            original = path.read_text(encoding="utf-8")
            checkpoint = self.create_checkpoint(f"pre_mod_{path.name}")
            
            new_content = self._generate_modified_content(original, modification)
            path.write_text(new_content, encoding="utf-8")
            
            self.modification_log.append({
                "file": file_path,
                "checkpoint": checkpoint,
                "modification": modification
            })
            
            return {"success": True, "checkpoint": checkpoint, "file": file_path}
        except Exception as e:  # noqa: BLE001
            return {"success": False, "error": str(e)}

    def _generate_modified_content(self, original: str, modification: str) -> str:
        """Generate modified file content: ask the LLM client to apply the modification to the original (first 3000 chars) and return its response, or return the original unchanged when no client is configured."""
        if self.client:
            prompt = f"""Given this original code:
```
{original[:3000]}
```

And this modification request: {modification}

Apply the modification and return the complete modified code. If the modification is a simple text replacement, just return the modified code. If it's a more complex change, provide the full updated file."""
            
            response = self.client.generate(prompt)
            return response.get("response", original)
        
        return original

    def undo_last_modification(self) -> bool:
        """Undo the most recent modification by restoring its pre-modification checkpoint; return False when there is nothing to undo."""
        if not self.modification_log:
            return False
        
        last = self.modification_log.pop()
        return self.restore_checkpoint(last["checkpoint"])

    def get_modification_history(self) -> list:
        """Return the full modification log."""
        return self.modification_log


class ImprovementAnalyzer:
    def __init__(self, client):
        """Create an improvement analyzer that uses the given LLM client to judge execution results."""
        self.client = client

    def analyze_performance(self, task: str, output: str, execution_time: float) -> dict:
        """Ask the model to analyze an execution (correctness, efficiency, issues, suggestions) and return the parsed JSON, or an 'unknown' fallback when parsing fails."""
        prompt = f"""Analyze this code execution:
Task: {task}
Output: {output}
Execution Time: {execution_time}s

Assess:
1. Is the output correct?
2. Is the code efficient?
3. Any bugs or issues?
4. Suggestions for improvement?

Respond in JSON with keys: correctness, efficiency, issues[], suggestions[]"""

        response = self.client.generate(prompt)
        try:
            return json.loads(response.get("response", "{}"))
        except Exception:  # noqa: BLE001
            return {"correctness": "unknown", "efficiency": "unknown", "issues": [], "suggestions": []}

    def should_self_modify(self, analysis: dict) -> bool:
        """Decide whether self-modification is warranted: true when the correctness verdict mentions incorrect/bug, or when a numeric correctness score is below 7."""
        score = analysis.get("correctness", 5)
        if isinstance(score, str):
            return "incorrect" in score.lower() or "bug" in score.lower()
        return score < 7

    def generate_improvement_plan(self, analysis: dict) -> str:
        """Format an improvement plan as a numbered list from the analysis issues and suggestions, or return NO_IMPROVEMENT_NEEDED when there are none."""
        issues = analysis.get("issues", [])
        suggestions = analysis.get("suggestions", [])
        
        if not issues and not suggestions:
            return "NO_IMPROVEMENT_NEEDED"
        
        plan = "## Improvement Plan\n\n"
        for i, issue in enumerate(issues, 1):
            plan += f"{i}. {issue}\n"
        for i, suggestion in enumerate(suggestions, len(issues) + 1):
            plan += f"{i}. {suggestion}\n"
        
        return plan


class ReflectiveAgent:
    def __init__(self, client, modifier: SelfModifier, evaluator):
        """Create the self-improvement engine wiring together the LLM client, self-modifier, evaluator, and a new improvement analyzer."""
        self.client = client
        self.modifier = modifier
        self.evaluator = evaluator
        self.improvement_analyzer = ImprovementAnalyzer(client)

    def reflect_on_task(self, task: str, output: str, execution_time: float) -> dict:
        """Reflect on one task execution: analyze its performance and return the analysis, whether to self-modify, and the improvement plan when modification is warranted."""
        analysis = self.improvement_analyzer.analyze_performance(task, output, execution_time)
        
        should_modify = self.improvement_analyzer.should_self_modify(analysis)
        
        return {
            "analysis": analysis,
            "should_modify": should_modify,
            "improvement_plan": self.improvement_analyzer.generate_improvement_plan(analysis) if should_modify else None
        }

    def execute_with_reflection(self, task: str, code: str, max_iterations: int = 3) -> dict:
        """Execute code with reflection: run it, reflect, and apply improvements for up to max_iterations rounds, returning success with the output or a non-convergence report with full history."""
        history = []
        
        for i in range(max_iterations):
            import time
            start = time.time()
            
            from tools.builtin import execute_tool
            result = execute_tool("execute_code", {"code": code, "timeout": 60})
            exec_time = time.time() - start
            
            reflection = self.reflect_on_task(task, result, exec_time)
            history.append({
                "iteration": i + 1,
                "code": code,
                "output": result,
                "execution_time": exec_time,
                "reflection": reflection
            })
            
            if not reflection["should_modify"]:
                return {
                    "success": True,
                    "output": result,
                    "iterations": i + 1,
                    "history": history
                }
            
            if reflection["improvement_plan"] != "NO_IMPROVEMENT_NEEDED":
                code = self._apply_improvement(code, reflection["improvement_plan"])
        
        return {
            "success": False,
            "output": result,
            "iterations": max_iterations,
            "history": history,
            "message": "Max iterations reached without convergence"
        }

    def _apply_improvement(self, original_code: str, improvement_plan: str) -> str:
        """Apply an improvement plan to code by asking the LLM client for the improved full code; return the original code when no client is configured."""
        if self.client:
            prompt = f"""Original code:
```
{original_code}
```

Improvement plan:
{improvement_plan}

Apply these improvements and return the complete improved code:"""
            
            response = self.client.generate(prompt)
            return response.get("response", original_code)
        return original_code