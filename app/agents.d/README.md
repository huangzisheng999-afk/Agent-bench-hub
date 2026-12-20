# 自定义本地 Agent / CLI 声明目录 (`agents.d`)

在此目录（或 `%USERPROFILE%\.agent-bench\agents.d\`）放置任意 `.json` 配置文件，Bench 启动或点击刷新时会自动加载，无需修改代码。

## 示例配置 (`my-agent.json`)

```json
{
  "key": "my-agent",
  "label": "My Local Agent",
  "kind": "CLI",
  "command": "my-agent",
  "executable": "D:/tools/my-agent.exe",
  "process_names": ["my-agent.exe"],
  "data_root": "~/.my-agent",
  "sessions_subdir": "sessions",
  "session_glob": "",
  "version_args": ["--version"],
  "run_args": ["-p", "{prompt}"],
  "no_tools_args": [],
  "stdin_prompt": false,
  "output_format": "text",
  "env": {},
  "provider": "Custom",
  "protocol": "Generic CLI",
  "default_model": ""
}
```

- `output_format` 支持 `"text"`、`"json"`、`"stream-json"`。
- `run_args` 支持 `{prompt}`、`{prompt_file}`、`{session}` 占位符。
- 设置 `"enabled": false` 可临时禁用某个声明文件。
