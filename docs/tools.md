# Tools Reference

## Available Tools

The LLM has access to these tools for task execution:

### file_read
Read file contents.
```json
{"path": "D:/sl/projects/sllm/run.py"}
```

### file_write
Create or modify files.
```json
{"path": "test.py", "content": "print('hello')"}
```

### list_directory
List folder contents.
```json
{"path": "D:/sl/projects/sllm"}
```

### execute_code
Run Python code as a subprocess with a timeout. There is no sandbox isolation: the code runs with the user's own permissions.
```json
{"code": "print(1+1)", "timeout": 30}
```

### search_code
Search patterns in code files.
```json
{"pattern": "def fibonacci", "path": ".", "file_type": ".py"}
```

### get_system_info
Query system information.
```json
{}```

## Extended Tools

Registered in addition to the base set above (via `TOOLS.extend` in `tools/builtin.py`):

### git_operations
Run a git command in a repository: one of status, log, diff, branch, remote, commit, push, pull.
```json
{"command": "status", "path": "."}
```

### web_search
Search the web for a query (DuckDuckGo HTML endpoint). This tool makes an outbound network request.
```json
{"query": "python recursion"}
```

### database_ops
Run a SQLite operation: one of create, insert, query, update, delete.
```json
{"operation": "query", "db_path": "data.db", "query": "SELECT * FROM t"}
```

### http_request
Make an HTTP request (GET, POST, PUT, or DELETE) to an arbitrary URL, with optional headers and body. This tool makes an outbound network request.
```json
{"method": "GET", "url": "https://example.com"}
```